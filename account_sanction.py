"""Permanent manual SCM sanctions. Keep financial/guest audit evidence."""
from datetime import datetime
import json
import logging
from sqlalchemy import func, inspect
from models import (Participant, ParticipantRole, Settings, CollectionSlot,
                    CollectionEntry, CollectionEntryArchive, CollectionTopup,
                    PlusPoint, UserRatingStats, UserCollectionParticipant,
                    UserCollectionVote, GiveawayParticipant)


def lock_collections(db):
    # Global lock order: slot 1 -> slot 2 -> real Telegram wallet.
    db._lock_primary_collection_capacity()
    db.db.query(CollectionSlot).filter_by(slot_number=2).with_for_update().first()


def stage_sanction(db, uid, actor):
    """Caller holds both collection locks and the wallet lock; no commit here."""
    ids = (uid, -uid)
    session = db.db
    for p in session.query(Participant).filter(Participant.user_id.in_(ids)).all():
        if p.role != ParticipantRole.PENDING or p.pending_role or p.is_guest or p.receipt_file_id or p.guest_via_plus:
            role = p.role if p.role != ParticipantRole.PENDING else p.pending_role or ParticipantRole.GUEST
            session.add(CollectionEntryArchive(collection_id=0, user_id=p.user_id,
                display_name=p.name or "", username=p.username or "",
                game_nickname=p.game_nickname or "", game_tag=p.game_tag or "",
                role=role.value, tickets=p.tickets or p.pending_tickets or 0,
                ruby_amount=p.ruby_amount or p.pending_ruby_amount or 0,
                total_price=p.total_price or p.pending_total_price or 0,
                receipt_file_id=p.receipt_file_id, receipt_status=p.receipt_status or "none",
                is_guest=bool(p.is_guest or p.role == ParticipantRole.GUEST),
                approved_at=p.approved_at, outcome="admin_blocked"))
        p.role=ParticipantRole.PENDING
        p.tickets=p.ruby_amount=p.total_price=0
        p.paid=p.is_guest=p.guest_via_plus=p.invite_sent=p.meeting_confirmed=False
        p.approved_at=p.pending_role=p.receipt_file_id=p.receipt_admin_messages=None
        p.pending_tickets=p.pending_ruby_amount=p.pending_total_price=0
        p.receipt_status="none"
    for e in session.query(CollectionEntry).filter(CollectionEntry.user_id.in_(ids)).all():
        fields=("collection_id","user_id","display_name","username","game_nickname","game_tag",
                "role","tickets","ruby_amount","total_price","receipt_file_id","receipt_status",
                "is_guest","joined_at","approved_at")
        session.add(CollectionEntryArchive(**{k:getattr(e,k) for k in fields},outcome="admin_blocked"))
        session.delete(e)
    for e in session.query(CollectionTopup).filter(CollectionTopup.user_id.in_(ids)).all():
        if e.status in ("awaiting_receipt","pending_review","rejected"):
            e.status="cancelled"
    for model in (UserRatingStats, UserCollectionParticipant, UserCollectionVote, GiveawayParticipant):
        session.query(model).filter(model.user_id.in_(ids)).delete(synchronize_session=False)
    keys=[f"{prefix}:{profile}" for profile in ids for prefix in
          ("guest_e_payment:1","guest_e_payment:2","primary_payment_started",
           "primary_receipt_token","scm_transfer_pending_receipt:1","scm_transfer_pending_receipt:2")]
    session.query(Settings).filter(Settings.key.in_(keys)).delete(synchronize_session=False)
    # Confiscation, not a refund. Keep every original transaction for the audit.
    totals=session.query(PlusPoint.chat_id,PlusPoint.receiver_id,func.sum(PlusPoint.amount)).filter(
        PlusPoint.receiver_id.in_(ids)).group_by(PlusPoint.chat_id,PlusPoint.receiver_id).all()
    for chat, receiver, total in totals:
        delta=-int(total or 0)
        while delta:
            chunk=max(-2_000_000_000,min(delta,2_000_000_000))
            session.add(PlusPoint(chat_id=chat,giver_id=actor,receiver_id=receiver,
                                  amount=chunk,reason="admin_reset"))
            delta-=chunk
    # Optional games have separate declarative metadata on the same BOT DB.
    from sqlalchemy import MetaData, Table
    bind=session.connection()
    existing=set(inspect(bind).get_table_names())
    for table_name, column in (
        ("scm_city_players","user_id"), ("scm_city_vehicles","owner_id"),
        ("scm_city_parking","owner_id"), ("scm_city_car_condition","owner_id"),
        ("scm_city_gang_members","user_id"), ("scm_roulette_allowances","user_id"),
        ("scm_poker_presence","user_id")):
        if table_name in existing:
            table=Table(table_name,MetaData(),autoload_with=bind)
            if column in table.c:
                session.execute(table.delete().where(table.c[column].in_(ids)))
    if "scm_roulette_inventory" in existing:
        table=Table("scm_roulette_inventory",MetaData(),autoload_with=bind)
        session.execute(table.update().where(table.c.user_id==uid,
            table.c.status.in_(("active","activated","pending"))).values(status="revoked",expires_at=None))
    import time
    generation=str(time.time())
    stamp=session.query(Settings).filter_by(key=f"manual_sanction_at:{uid}").first()
    if stamp is None:
        session.add(Settings(key=f"manual_sanction_at:{uid}",value=generation))
    else:
        stamp.value=generation
    key=f"manual_sanction_pending:{uid}"
    row=session.query(Settings).filter_by(key=key).first()
    if row is None:
        session.add(Settings(key=key,value="reset:"+str(time.time_ns())))
    else:
        row.value="reset:"+str(time.time_ns())


def mark_release(session, uid):
    """Persist release reconciliation, retaining any unfinished confiscation.

    Caller holds the BOT wallet lock. A changed token prevents an older
    worker from acknowledging a newer ban or release.
    """
    import time
    key = f"manual_sanction_pending:{uid}"
    row = session.query(Settings).filter_by(key=key).first()
    reset = row is not None and not row.value.startswith("release:")
    token = ("reset:" if reset else "release:") + str(time.time_ns())
    if row is None:
        session.add(Settings(key=key,value=token))
    else:
        row.value = token


def sync_clicker(uid, blocked=None):
    """Idempotent cross-database cleanup. BOT state, not the caller, is authoritative."""
    from clicker_api import (SessionLocal, ClickerAccount, ClickerUpgrade,
        ClickerDailyClaim, ClickerAchievement, ClickerTaskClaim, ClickerTourParticipant,
        ClickerTapOutbox, ClickerTap, ClickerGiftFavorite)
    from database import Database
    from models import BotUserBlock
    from sqlalchemy import text
    with SessionLocal() as session:
        # Serialize reconciliation in the Clicker database before reading BOT.
        # A stale callback must not undo a newer administrator decision.
        if session.get_bind().dialect.name == "sqlite":
            session.execute(text("BEGIN IMMEDIATE"))
        elif session.get_bind().dialect.name == "postgresql":
            session.execute(text("SELECT pg_advisory_xact_lock(:uid)"), {"uid":uid})
        with Database() as db:
            pending=db.db.query(Settings).filter_by(key=f"manual_sanction_pending:{uid}").first()
            reset_token=pending.value if pending is not None else None
            reset=reset_token is not None and not reset_token.startswith("release:")
            blocked=db.db.query(BotUserBlock.user_id).filter_by(user_id=uid).first() is not None
        # No BOT decision to reconcile: an obsolete release callback must not
        # remove an independent Clicker-only ban or restart its income clock.
        if reset_token is None and not blocked:
            return
        acc=session.query(ClickerAccount).filter_by(user_id=uid).with_for_update().first()
        if acc is None and (blocked or reset):
            acc=ClickerAccount(user_id=uid)
            session.add(acc)
        if acc is not None:
            if reset:
                for model in (ClickerUpgrade,ClickerDailyClaim,ClickerAchievement,ClickerTaskClaim,
                              ClickerTourParticipant,ClickerTap,ClickerGiftFavorite):
                    session.query(model).filter_by(user_id=uid).delete(synchronize_session=False)
                session.query(ClickerTapOutbox).filter_by(user_id=uid,delivered_at=None).update(
                    {ClickerTapOutbox.delivered_at:datetime.utcnow()},synchronize_session=False)
                acc.e_balance=acc.xp=acc.auto_per_sec=acc.auto_taps_total=acc.auto_taps_today=0
                acc.pending_sync_e=acc.auto_earned_today=acc.lifetime_clicker_earned=acc.tap_fraction=0
                acc.level=acc.multiplier=1
                acc.click_power=1
                acc.energy=acc.max_energy=1000
                acc.multiplier_expires_at=acc.auto_earned_date=None
                acc.last_synced_at=None
            changed = bool(acc.banned) != blocked
            acc.banned=blocked
            if reset or changed or reset_token is not None:
                acc.last_income_at=acc.last_energy_at=datetime.utcnow()
        session.commit()
    if reset_token is not None:
        with Database() as db:
            # A later ban or release may have staged a newer cleanup while this
            # worker was committing to the separate Clicker DB.
            db.db.query(Settings).filter_by(
                key=f"manual_sanction_pending:{uid}",value=reset_token).delete()
            db.db.commit()


_retry_after_id = 0


def retry_pending():
    from database import Database
    global _retry_after_id
    with Database() as db:
        rows=(db.db.query(Settings.id,Settings.key)
              .filter(Settings.key.like("manual_sanction_pending:%"),Settings.id>_retry_after_id)
              .order_by(Settings.id).limit(50).all())
    if not rows:
        _retry_after_id = 0
        return
    for row_id,key in rows:
        _retry_after_id = row_id
        try:
            uid=int(key.rsplit(":",1)[1])
            sync_clicker(uid)
        except Exception:
            # Keep the durable marker for retry. A damaged account must not
            # interrupt reconciliation of unrelated users.
            logging.getLogger(__name__).exception("SCM sanction cleanup failed for %s", key)
