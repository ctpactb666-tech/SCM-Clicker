"""SCM roulette prizes, verifiable tasks, referral attribution and clicker boosts.

All new tables use separate RouletteBase metadata. Wallet credits stay in BOT
PlusPoint, with the same advisory lock as clicker purchases/transfers.
"""
import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from datetime import datetime, timedelta

import aiohttp
from aiohttp import web
from sqlalchemy import BigInteger, Column, DateTime, Integer, String, UniqueConstraint, func
from sqlalchemy.exc import IntegrityError

from models import Settings, Participant, ParticipantRole, NicknameRegistry, CollectionEntry, CollectionSlot, BotUserBlock
from sanction_guard import sanctioned
from roulette import RouletteBase, RouletteSpin, BotSession, ROOT_IDS, _principal, allowed, is_admin, is_super, registered_for_roulette, REGISTRATION_MESSAGE

TASKS_KEY = "scm_roulette_tasks_v1"
# Separate task-reward limits from wheel-sector prize limits (max 500 E).
MAX_TASK_REWARD_E = 100_000
MAX_TASK_REWARD_SPINS = 20
DEFAULT_TASKS = [
    {"id":"visit_bot","title":"Зайти в SCM Bot","kind":"visit_bot","target":1,"reward_kind":"free","reward":1,"period":"daily","active":True},
    {"id":"tap_10","title":"Сделать 10 кликов","kind":"taps","target":10,"reward_kind":"e","reward":50,"period":"daily","active":True},
    {"id":"open_clicker","title":"Открыть SCM Clicker","kind":"clicker_registered","target":1,"reward_kind":"e","reward":50,"period":"once","active":True},
    {"id":"join_collection","title":"Подтвердить участие в сборе","kind":"collection","target":1,"reward_kind":"e","reward":100,"period":"daily","active":True},
    {"id":"chat_member","title":"Быть в основном чате","kind":"chat_member","target":1,"reward_kind":"e","reward":50,"period":"once","active":True},
    {"id":"invite_5","title":"Пригласить 5 друзей","kind":"referrals","target":5,"reward_kind":"e","reward":500,"period":"once","active":True},
]
KINDS = {"visit_bot","taps","clicker_registered","collection","chat_member","referrals"}
BOOST_CACHE = {}
BOOST_CACHE_TTL = 5

# A public bot username may not be injected into the web server process:
# Telegram polling publishes BOT_USERNAME after getMe, while the Clicker API
# can be started separately. Resolve it from Bot API only when absent, with
# short timeouts and a bounded cache. Never expose the token to browsers.
_BOT_LINK_CACHE = {"username": "", "until": 0.0}


def _valid_bot_name(raw):
    username = str(raw or "").strip().lstrip("@")
    return username if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", username) else ""


async def _resolve_bot_username():
    configured = _valid_bot_name(os.getenv("BOT_USERNAME"))
    if configured:
        return configured
    now = time.monotonic()
    if now < _BOT_LINK_CACHE["until"]:
        return _BOT_LINK_CACHE["username"]
    token = os.getenv("BOT_TOKEN", "")
    if not token:
        _BOT_LINK_CACHE.update(username="", until=now + 30)
        return ""
    try:
        timeout = aiohttp.ClientTimeout(total=4)
        async with aiohttp.ClientSession(timeout=timeout) as client:
            async with client.get("https://api.telegram.org/bot" + token + "/getMe") as response:
                if response.status != 200:
                    raise ValueError("Telegram getMe HTTP " + str(response.status))
                data = await response.json()
        user = data.get("result") if isinstance(data, dict) and data.get("ok") else {}
        username = _valid_bot_name((user or {}).get("username"))
        _BOT_LINK_CACHE.update(username=username, until=now + (3600 if username else 60))
        return username
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError, TypeError):
        _BOT_LINK_CACHE.update(username="", until=now + 30)
        return ""



class RouletteInventory(RouletteBase):
    __tablename__ = "scm_roulette_inventory"
    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    request_key = Column(String(80), nullable=False)
    prize_id = Column(String(40), nullable=False)
    title = Column(String(120), nullable=False)
    kind = Column(String(12), nullable=False)  # gift | boost
    amount = Column(Integer, nullable=False, default=0)  # boost minutes
    status = Column(String(16), nullable=False, default="active") # active, activated, pending, used
    acquired_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    activated_at = Column(DateTime, nullable=True)
    expires_at = Column(DateTime, nullable=True)
    __table_args__ = (UniqueConstraint("user_id","request_key",name="uq_scm_roulette_inventory_request"),)


class RoulettePrizeDetails(RouletteBase):
    """Immutable coupon code or HTTPS prize link from a completed spin."""
    __tablename__ = "scm_roulette_prize_details"
    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    request_key = Column(String(80), nullable=False)
    prize_url = Column(String(500), nullable=False, default="")
    coupon_code = Column(String(80), nullable=False, default="")
    __table_args__ = (
        UniqueConstraint("user_id", "request_key", name="uq_scm_roulette_prize_details"),
    )


class RouletteTaskClaim(RouletteBase):
    __tablename__ = "scm_roulette_task_claims"
    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    task_id = Column(String(40), nullable=False)
    period_key = Column(String(20), nullable=False)
    kind = Column(String(12), nullable=False)
    amount = Column(Integer, nullable=False)
    claimed_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    __table_args__ = (UniqueConstraint("user_id","task_id","period_key",name="uq_scm_roulette_task_once"),)


class RouletteReferral(RouletteBase):
    __tablename__ = "scm_roulette_referrals"
    invitee_id = Column(BigInteger, primary_key=True)
    inviter_id = Column(BigInteger, nullable=False, index=True)
    invited_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class RouletteReferralCode(RouletteBase):
    """One stable, random invite CODE per SCM user; never exposes Telegram ID."""
    __tablename__ = "scm_roulette_referral_codes"
    user_id = Column(BigInteger, primary_key=True)
    code = Column(String(20), unique=True, nullable=False, index=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class RoulettePendingReferralCode(RouletteBase):
    """A 90-second prompt only after FIRST successful nick/tag registration."""
    __tablename__ = "scm_roulette_pending_referral_codes"
    user_id = Column(BigInteger, primary_key=True)
    chat_id = Column(BigInteger, nullable=False)
    topic_id = Column(BigInteger, nullable=False)
    prompt_message_id = Column(BigInteger, nullable=False)
    registration_message_id = Column(BigInteger, nullable=True)
    expires_at = Column(DateTime, nullable=False)


REFERRAL_CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
REFERRAL_CODE_PATTERN = re.compile(r"SCM-[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{10}")


def referral_code_for_user(uid):
    """Generate one permanent code, race-safe via DB uniqueness.

    Older users also receive a code on their own Tasks screen. Only a new
    invitee can enter a code within 90 seconds of first nick/tag registration.
    """
    uid = int(uid)
    if uid <= 0:
        raise ValueError("Недопустимый Telegram ID")
    with BotSession() as db:
        current = db.get(RouletteReferralCode, uid)
        if current:
            return current.code
        for _ in range(6):
            code = "SCM-" + "".join(secrets.choice(REFERRAL_CODE_ALPHABET) for i in range(10))
            try:
                db.add(RouletteReferralCode(user_id=uid, code=code))
                db.commit()
                return code
            except IntegrityError:
                db.rollback()
                # Concurrent request for the same Telegram user should reuse
                # the code committed by the other request.
                found = db.get(RouletteReferralCode, uid)
                if found:
                    return found.code
    raise RuntimeError("Не удалось создать код. Повтори попытку.")


def nickname_is_registered(uid):
    with BotSession() as db:
        reg = db.query(NicknameRegistry.id).filter(
            NicknameRegistry.user_id == uid,
            func.length(func.trim(NicknameRegistry.game_nickname)) > 0,
            func.length(func.trim(NicknameRegistry.game_tag)) > 0,
        ).first()
        return bool(reg)


def start_nickname_referral_prompt(uid, chat_id, topic_id, prompt_id, registration_id):
    """Persist a one-shot 90-second code entry window after successful +ник.

    Does not mark ANY referral merely because user joined a chat. An admin
    may independently send a usual private-group invitation link.
    """
    now = datetime.utcnow()
    with BotSession() as db:
        if db.get(RouletteReferral, uid):
            return False
        if not nickname_is_registered_session(db, uid):
            return False
        row = db.get(RoulettePendingReferralCode, uid)
        if row is None:
            db.add(RoulettePendingReferralCode(
                user_id=uid, chat_id=chat_id, topic_id=topic_id,
                prompt_message_id=prompt_id,
                registration_message_id=registration_id,
                expires_at=now + timedelta(seconds=90),
            ))
        else:
            row.chat_id = chat_id
            row.topic_id = topic_id
            row.prompt_message_id = prompt_id
            row.registration_message_id = registration_id
            row.expires_at = now + timedelta(seconds=90)
        db.commit()
        return True


def nickname_is_registered_session(db, uid):
    return bool(db.query(NicknameRegistry.id).filter(
        NicknameRegistry.user_id == uid,
        func.length(func.trim(NicknameRegistry.game_nickname)) > 0,
        func.length(func.trim(NicknameRegistry.game_tag)) > 0,
    ).first())


def get_pending_referral_prompt(uid, chat_id, topic_id=None):
    with BotSession() as db:
        row = db.get(RoulettePendingReferralCode, uid)
        if row is None or row.chat_id != chat_id:
            return None
        if topic_id is not None and row.topic_id != topic_id:
            return None
        return {
            "user_id": uid, "chat_id": row.chat_id, "topic_id": row.topic_id,
            "prompt_message_id": row.prompt_message_id,
            "registration_message_id": row.registration_message_id,
            "expired": row.expires_at <= datetime.utcnow()
        }


def finish_referral_prompt(uid, chat_id, code=None, *, cancel=False):
    """Atomically attribute an invitee once; invalid codes keep the 90s window.

    Returns (status, prompt metadata). Only nick/tag-registered users with a
    prompt created by their own first +ник in the approved topic may claim.
    """
    with BotSession() as db:
        row = db.get(RoulettePendingReferralCode, uid)
        if not row or row.chat_id != chat_id:
            return "absent", None
        info = {
            "chat_id": row.chat_id, "prompt_message_id": row.prompt_message_id,
            "registration_message_id": row.registration_message_id
        }
        now = datetime.utcnow()
        if cancel or row.expires_at <= now:
            db.delete(row)
            db.commit()
            return ("cancelled" if cancel else "expired"), info
        cleaned = str(code or "").strip().upper().replace(" ", "")
        if not REFERRAL_CODE_PATTERN.fullmatch(cleaned):
            return "invalid", info
        token = db.query(RouletteReferralCode).filter_by(code=cleaned).first()
        if token is None:
            return "invalid", info
        if token.user_id == uid:
            return "self", info
        if not nickname_is_registered_session(db, uid):
            return "unregistered", info
        if db.get(RouletteReferral, uid):
            db.delete(row)
            db.commit()
            return "already", info
        try:
            db.add(RouletteReferral(
                invitee_id=uid,
                inviter_id=token.user_id,
                invited_at=now,
            ))
            db.delete(row)
            db.commit()
            return "accepted", info
        except IntegrityError:
            db.rollback()
            return "already", info


def expire_specific_referral_prompt(uid, chat_id, message_id):
    """Exact 90s expiry; watchdog separately recovers pending rows on restart."""
    with BotSession() as db:
        row = db.get(RoulettePendingReferralCode, uid)
        if (not row or row.chat_id != chat_id or
                row.prompt_message_id != message_id or
                row.expires_at > datetime.utcnow()):
            return None
        data = (row.chat_id, row.prompt_message_id, row.registration_message_id)
        db.delete(row)
        db.commit()
        return data


def pop_expired_referral_prompts():
    """Called by a bot background worker, so prompts expire after restarts."""
    now = datetime.utcnow()
    with BotSession() as db:
        rows = db.query(RoulettePendingReferralCode).filter(
            RoulettePendingReferralCode.expires_at <= now
        ).limit(100).all()
        result = [
            (row.chat_id, row.prompt_message_id, row.registration_message_id)
            for row in rows
        ]
        for row in rows:
            db.delete(row)
        if rows:
            db.commit()
        return result


class RoulettePrivateGroupInvite(RouletteBase):
    """Single-use private SCM Sunday City Mafia invitation for a Telegram ID."""
    __tablename__ = "scm_roulette_private_group_invites"
    user_id = Column(BigInteger, primary_key=True)
    chat_id = Column(BigInteger, nullable=False)
    invite_link = Column(String(350), nullable=False)
    expires_at = Column(DateTime, nullable=False)
    issued_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class RouletteAdminGrant(RouletteBase):
    """Receipt for one recipient in a manually issued batch."""
    __tablename__ = "scm_roulette_admin_grants"
    id = Column(Integer, primary_key=True)
    batch_key = Column(String(60), nullable=False)
    recipient_id = Column(BigInteger, nullable=False)
    actor_id = Column(BigInteger, nullable=False)
    kind = Column(String(12), nullable=False)
    title = Column(String(120), nullable=False)
    amount = Column(Integer, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    __table_args__ = (UniqueConstraint("batch_key","recipient_id",name="uq_scm_roulette_grant_once"),)


def validate_tasks(raw):
    if not isinstance(raw, list) or len(raw) > 30:
        raise ValueError("Ожидается список до 30 заданий")
    out, names = [], set()
    for task_num, t in enumerate(raw, start=1):
        if not isinstance(t, dict):
            raise ValueError(f"Задание №{task_num}: неверный формат")
        tid, title, kind = t.get("id"), t.get("title"), t.get("kind")
        target, reward, typ = t.get("target"), t.get("reward"), t.get("reward_kind")
        period, active = t.get("period"), t.get("active")
        if (not isinstance(tid,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}",tid)
            or tid in names or not isinstance(title,str) or not 1<=len(title.strip())<=120
            or kind not in KINDS or type(target) is not int or not 1<=target<=10000
            or typ not in ("e","free") or type(reward) is not int
            or period not in ("daily","once") or type(active) is not bool):
            raise ValueError(f"Задание №{task_num}: проверьте название, действие, цель, тип награды, период и статус")
        if typ == "e" and not 1 <= reward <= MAX_TASK_REWARD_E:
            raise ValueError(f"Задание №{task_num} «{title}»: награда от 1 до {MAX_TASK_REWARD_E:,} Е".replace(",", " "))
        if typ == "free" and not 1 <= reward <= MAX_TASK_REWARD_SPINS:
            raise ValueError(f"Задание №{task_num} «{title}»: награда от 1 до {MAX_TASK_REWARD_SPINS} бесплатных вращений")
        if kind in ("visit_bot","clicker_registered","chat_member","collection") and target!=1:
            raise ValueError(f"Задание №{task_num}: для этого действия цель должна быть равна 1")
        if kind=="clicker_registered" and period!="once":
            raise ValueError(f"Задание №{task_num}: регистрация в кликере может награждаться только один раз")
        names.add(tid)
        out.append({"id":tid,"title":title.strip(),"kind":kind,"target":target,
                    "reward_kind":typ,"reward":reward,"period":period,"active":active})
    return out


def current_tasks(db):
    raw = db.query(Settings.value).filter_by(key=TASKS_KEY).scalar()
    if not raw:
        return json.loads(json.dumps(DEFAULT_TASKS))
    try:
        return validate_tasks(json.loads(raw))
    except (ValueError,TypeError,KeyError):
        return json.loads(json.dumps(DEFAULT_TASKS))


def _period(task, now=None):
    now=now or datetime.utcnow()
    return now.strftime("%Y-%m-%d") if task["period"]=="daily" else "once"


def _tap_progress(uid, period):
    from clicker_api import SessionLocal, ClickerTap
    with SessionLocal() as db:
        q=db.query(func.coalesce(func.sum(ClickerTap.tap_count),0)).filter(ClickerTap.user_id==uid)
        if period=="daily":
            day=datetime.utcnow().replace(hour=0,minute=0,second=0,microsecond=0)
            q=q.filter(ClickerTap.created_at>=day)
        return int(q.scalar() or 0)


def _has_clicker_account(uid):
    from clicker_api import SessionLocal, ClickerAccount
    with SessionLocal() as db:
        return bool(db.query(ClickerAccount.user_id).filter_by(user_id=uid).first())


def _collection_progress(db, uid):
    """Confirmed paid dealer/sponsor in an open collection, on either profile.

    A user's registered second game profile uses virtual user_id=-telegram_id.
    Its receipts belong to the SAME Telegram person but guests/test registrations
    and stale approvals must not earn the paid-participation reward.
    """
    profile_ids = (uid, -uid) if uid >= 1_000_000 and db.query(
        Participant.user_id).filter_by(user_id=-uid).first() else (uid,)
    open_primary = db.query(Settings.value).filter_by(key="collection_open").scalar() == "1"
    primary = False
    if open_primary:
        primary = bool(db.query(Participant.user_id).filter(
            Participant.user_id.in_(profile_ids),
            Participant.role.in_((ParticipantRole.DONAT, ParticipantRole.RUBY)),
            Participant.is_guest.is_(False),
            Participant.paid.is_(True),
            Participant.receipt_status == "approved").first())
    secondary = bool(
        db.query(CollectionEntry.id)
          .join(CollectionSlot, CollectionSlot.id == CollectionEntry.collection_id)
          .filter(CollectionEntry.user_id.in_(profile_ids),
                  CollectionEntry.role.in_(("donat", "ruby")),
                  CollectionEntry.is_guest.is_(False),
                  CollectionEntry.receipt_status == "approved",
                  CollectionEntry.approved_at.is_not(None),
                  CollectionSlot.status == "open")
          .first()
    )
    return int(primary or secondary)


def _referral_candidates(db, inviter_id, limit=200):
    """Eligible unique friends attributed after first nickname/tag registration.

    New friends enter their inviter's permanent code in the 90-second topic
    prompt. Final task progress still requires SCM Bot registration/consent,
    a valid nick/tag record and LIVE membership of the main chat.
    Historical /start attributions remain readable for compatibility.
    """
    rows = (
        db.query(RouletteReferral.invitee_id)
          .join(Participant, Participant.user_id == RouletteReferral.invitee_id)
          .join(NicknameRegistry, NicknameRegistry.user_id == RouletteReferral.invitee_id)
          .filter(RouletteReferral.inviter_id == inviter_id,
                  Participant.consent_given.is_(True),
                  Participant.external_member.is_(False),
                  func.length(func.trim(NicknameRegistry.game_nickname)) > 0,
                  func.length(func.trim(NicknameRegistry.game_tag)) > 0)
          .order_by(RouletteReferral.invited_at.asc())
          .limit(limit).all()
    )
    return [int(row[0]) for row in rows]


def _main_chat_id(db):
    """Exactly the same required SCM group used for ordinary chat membership."""
    raw = (db.query(Settings.value).filter_by(key="welcome_chat_id").scalar()
           or os.getenv("REQUIRED_CHAT_ID", ""))
    try:
        cid = int(raw)
    except (ValueError, TypeError):
        return None
    return cid or None


async def _membership(uid, *, chat_id=None, session=None):
    """Live Telegram group membership, fail closed on API/network errors."""
    token = os.getenv("BOT_TOKEN", "")
    if not token:
        return False
    if chat_id is None:
        with BotSession() as db:
            chat_id = _main_chat_id(db)
    if not chat_id:
        return False
    if session is None:
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as client:
                return await _membership(uid, chat_id=chat_id, session=client)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError):
            return False
    try:
        async with session.post(
            "https://api.telegram.org/bot" + token + "/getChatMember",
            json={"chat_id":chat_id, "user_id":uid}
        ) as response:
            if response.status != 200:
                return False
            obj = await response.json()
        if not isinstance(obj, dict) or not obj.get("ok"):
            return False
        member = obj.get("result") or {}
        status = member.get("status")
        return status in ("creator", "administrator", "member") or (
            status == "restricted" and member.get("is_member") is True)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError):
        return False


# Access to the private main SCM group is never a public t.me/username URL.
# The bot is administrator and creates a one-person Telegram invite per user.
# One invite is cached for that user until it is near expiry, so repeated
# button taps do not flood Telegram with new one-use links.
async def private_group_invite(uid, *, refresh=False):
    if type(uid) is not int or uid <= 0:
        raise ValueError("Неверный Telegram ID")
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("Не указан токен SCM Bot для приглашений")
    now = datetime.utcnow()
    with BotSession() as db:
        chat_id = _main_chat_id(db)
        if not chat_id:
            raise RuntimeError("Администратор должен привязать основной чат SCM Sunday City Mafia")
        cached = db.get(RoulettePrivateGroupInvite, uid)
        if (cached is not None and cached.chat_id == chat_id
                and cached.expires_at > now + timedelta(minutes=5)):
            # Optional regeneration after 2 minutes lets users recover if a
            # one-use link was accidentally consumed or rejected by Telegram.
            if not refresh or cached.issued_at > now - timedelta(minutes=2):
                return cached.invite_link
    # Calls to Telegram never hold a DB transaction open.
    # The caller must be a trusted signed Telegram user or the /start handler.
    expires_at = now + timedelta(hours=24)
    payload = {
        "chat_id": chat_id,
        "name": ("SCM Party referral " + str(uid)[-10:])[:32],
        # datetime.utcnow() is naive; datetime.timestamp() would interpret it
        # as server-local time. Unix expiry must be UTC on NL-region hosts.
        "expire_date": int(time.time()) + 24 * 3600,
        "member_limit": 1,
    }
    try:
        timeout = aiohttp.ClientTimeout(total=6)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                "https://api.telegram.org/bot" + token + "/createChatInviteLink",
                json=payload
            ) as response:
                body = await response.json(content_type=None)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError):
        raise RuntimeError("Не удалось получить ссылку от Telegram. Повтори позже.")
    if not isinstance(body, dict) or body.get("ok") is not True:
        raise RuntimeError(
            "SCM Bot не может создать приглашение. "
            "Выдайте ему права администратора «Приглашать пользователей» в основной группе."
        )
    info = body.get("result") or {}
    invite_url = str(info.get("invite_link") or "")
    if not re.fullmatch(
        r"https://(?:t\.me|telegram\.me)/(?:\+|joinchat/)[A-Za-z0-9_-]+",
        invite_url
    ):
        raise RuntimeError("Telegram вернул некорректную ссылку на закрытую группу")
    with BotSession() as db:
        record = db.get(RoulettePrivateGroupInvite, uid)
        if record is None:
            db.add(RoulettePrivateGroupInvite(
                user_id=uid, chat_id=chat_id, invite_link=invite_url,
                issued_at=now, expires_at=expires_at
            ))
        else:
            record.chat_id = chat_id
            record.invite_link = invite_url
            record.issued_at = now
            record.expires_at = expires_at
        db.commit()
    return invite_url


async def group_invite(req):
    """Request a private one-use group link from signed SCM PARTY Mini App."""
    from clicker_api import j
    uid = _principal(req)
    with BotSession() as db:
        if not allowed(db, uid):
            return j({"error": "Рулетка закрыта"}, 403)
    if await _membership(uid):
        return j({"already_member": True, "invite_link": ""})
    try:
        request_data = await req.json()
        refresh = isinstance(request_data, dict) and request_data.get("refresh") is True
        url = await private_group_invite(uid, refresh=refresh)
    except (RuntimeError, ValueError) as exc:
        return j({"error": str(exc)}, 503)
    return j({"already_member": False, "invite_link": url})


async def _verified_referral_ids(invitee_ids, target, chat_id):
    """Bounded, parallel membership validation; no Telegram calls under DB lock.

    Only candidates already known to have started the bot and registered
    nick/tag are checked. Never assume a historical group entry means that
    the member still belongs to the group.
    """
    if not chat_id or not invitee_ids:
        return []
    accepted = []
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session:
            for start in range(0, min(len(invitee_ids), 200), 6):
                batch = invitee_ids[start:start+6]
                checks = await asyncio.gather(*[
                    _membership(int(friend), chat_id=chat_id, session=session)
                    for friend in batch
                ], return_exceptions=True)
                accepted.extend(int(friend) for friend, member in zip(batch, checks) if member is True)
                if len(accepted) >= target:
                    break
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
        return []
    return accepted


def _progress(db, uid, task, chat_member=None, referral_verified=None):
    kind = task["kind"]
    if kind == "visit_bot":
        return 1  # This task requires signed Mini App data; /start gate applies to invitees.
    if kind == "clicker_registered":
        return int(_has_clicker_account(uid))
    if kind == "taps":
        return _tap_progress(uid, task["period"])
    if kind == "collection":
        return _collection_progress(db, uid)
    if kind == "referrals":
        # Re-query registration during the locked claim to avoid stale credit
        # after a nickname/tag or bot registration is removed.
        eligible = set(_referral_candidates(db, uid))
        return len(eligible.intersection(referral_verified or ()))
    if kind == "chat_member":
        return int(bool(chat_member))
    return 0


def _ref_code(uid):
    key=os.getenv("BOT_TOKEN","").encode()
    sig=hmac.new(key,("roulette-ref:"+str(uid)).encode(),hashlib.sha256).hexdigest()[:12]
    return "rlt_"+str(uid)+"_"+sig


def parse_ref_code(text):
    m=re.fullmatch(r"/start(?:@\w+)?\s+rlt_([0-9]{1,19})_([0-9a-f]{12})",text or "")
    if not m or not os.getenv("BOT_TOKEN"):return None
    inviter=int(m.group(1))
    if inviter<=0:return None
    return inviter if hmac.compare_digest(_ref_code(inviter), "rlt_"+m.group(1)+"_"+m.group(2)) else None


def capture_referral(invitee_id, inviter_id):
    """Called BEFORE ordinary /start processing; never consumes the original /start."""
    if type(invitee_id) is not int or type(inviter_id) is not int or invitee_id<=0 or inviter_id<=0 or invitee_id==inviter_id:
        return False
    with BotSession() as db:
        if db.query(Participant.user_id).filter_by(user_id=invitee_id).first():
            return False
        # A participant imported only into the nickname/topic registry is
        # also an existing SCM member, not a newly invited friend.
        if db.query(NicknameRegistry.user_id).filter_by(user_id=invitee_id).first():
            return False
        if db.get(RouletteReferral,invitee_id):return False
        db.add(RouletteReferral(invitee_id=invitee_id,inviter_id=inviter_id))
        db.commit()
        return True


async def tasks_state(req):
    from clicker_api import j
    uid = _principal(req)
    with BotSession() as db:
        if not allowed(db, uid):
            return j({"error": "Рулетка закрыта"}, 403)
        tasks = current_tasks(db)
        needs_referrals = [t for t in tasks if t["active"] and t["kind"] == "referrals"]
        needs_group = any(t["active"] and t["kind"] == "chat_member" for t in tasks)
        chat_id = _main_chat_id(db) if needs_group or needs_referrals else None
        invitee_ids = _referral_candidates(db, uid) if needs_referrals else []
        required = max((t["target"] for t in needs_referrals), default=0)

    # Do not hold the BOT DB transaction open during Telegram network calls.
    friend_ids = await _verified_referral_ids(invitee_ids, required, chat_id) if needs_referrals else []
    member = await _membership(uid, chat_id=chat_id) if needs_group else False

    code = referral_code_for_user(uid)
    with BotSession() as db:
        if not allowed(db, uid):
            return j({"error": "Рулетка закрыта"}, 403)
        out = []
        for t in current_tasks(db):
            if not t["active"]:
                continue
            progress = min(t["target"], _progress(db, uid, t, member, friend_ids))
            claimed = bool(db.query(RouletteTaskClaim.id).filter_by(
                user_id=uid, task_id=t["id"], period_key=_period(t)).first())
            out.append({**t, "progress": progress, "claimed": claimed})
        # Admins can invite newcomers using the group's regular invitation.
        # Attribution happens only after the newcomer enters this CODE in the
        # nickname/topic prompt, not after following a Telegram deep link.
        return j({
            "tasks": out,
            "referral_code": code,
            "referral_status": "ready",
            "group_link": "",
            "group_invite_mode": "admin_invite",
        })




async def claim_task(req):
    from clicker_api import j, core_delta, locked_transfer_balance
    uid=_principal(req)
    data=await req.json()
    task_id=data.get("task_id")
    if not isinstance(task_id,str) or len(task_id)>40:
        return j({"error":"Неверный ID задания"},400)
    # Network check happens outside DB lock.
    with BotSession() as db:
        task=next((t for t in current_tasks(db) if t["id"]==task_id and t["active"]),None)
        if not allowed(db,uid):return j({"error":"Рулетка закрыта"},403)
        if not registered_for_roulette(db,uid):
            return j({"error":REGISTRATION_MESSAGE,"registration_required":True},403)
    if not task:return j({"error":"Задание отключено"},404)
    member = False
    verified_friends = []
    with BotSession() as db:
        chat_id = _main_chat_id(db) if task["kind"] in ("chat_member", "referrals") else None
        invitees = _referral_candidates(db, uid) if task["kind"] == "referrals" else []
    if task["kind"] == "chat_member":
        member = await _membership(uid, chat_id=chat_id)
    elif task["kind"] == "referrals":
        verified_friends = await _verified_referral_ids(invitees, task["target"], chat_id)
    with BotSession() as db:
        try:
            locked_transfer_balance(db,uid)
            if sanctioned(db,uid,BotUserBlock,Settings):
                db.rollback()
                return j({"error":"Аккаунт SCM заблокирован"},403)
            if not allowed(db,uid):
                db.rollback()
                return j({"error":"Рулетка закрыта"},403)
            if not registered_for_roulette(db,uid):
                db.rollback()
                return j({"error":REGISTRATION_MESSAGE,"registration_required":True},403)
            actual=next((t for t in current_tasks(db) if t["id"]==task_id and t["active"]),None)
            if not actual:
                db.rollback()
                return j({"error":"Задание отключено"},404)
            period=_period(actual)
            if db.query(RouletteTaskClaim.id).filter_by(user_id=uid,task_id=task_id,period_key=period).first():
                db.rollback()
                return j({"error":"Награда уже получена"},409)
            if _progress(db,uid,actual,member,verified_friends)<actual["target"]:
                db.rollback()
                return j({"error":"Условие ещё не выполнено"},409)
            claim=RouletteTaskClaim(user_id=uid,task_id=task_id,period_key=period,
                                    kind=actual["reward_kind"],amount=actual["reward"])
            db.add(claim)
            if actual["reward_kind"]=="e":
                core_delta(None,uid,actual["reward"],giver=uid,reason="roulette_task",bot_db=db)
            else:
                from roulette import RouletteAllowance
                allowance=db.get(RouletteAllowance,uid)
                if not allowance:
                    allowance=RouletteAllowance(user_id=uid,free_spins=0)
                    db.add(allowance)
                allowance.free_spins+=actual["reward"]
            db.commit()
            return j({"ok":True,"title":actual["title"],"reward_kind":actual["reward_kind"],
                      "reward":actual["reward"]})
        except Exception:
            db.rollback()
            raise


def record_spin_inventory(db,uid,prize,request_key):
    if prize["kind"] not in ("gift","boost","pass","coupon"):return
    db.add(RouletteInventory(user_id=uid,request_key=request_key,
        prize_id=prize["id"],title=prize["title"],kind=prize["kind"],amount=prize["amount"],
        status="pending" if prize["kind"]=="gift" else "active"))
    if prize.get("url") or prize.get("coupon_code"):
        db.add(RoulettePrizeDetails(user_id=uid,request_key=request_key,
            prize_url=prize.get("url",""),coupon_code=prize.get("coupon_code","")))


def _inventory_dict(x, detail=None):
    now=datetime.utcnow()
    expired=(x.kind=="boost" and x.status=="activated" and
             x.expires_at is not None and x.expires_at<=now)
    return {"id":x.id,"kind":x.kind,"title":x.title,"amount":x.amount,
            "status":"expired" if expired else x.status,"acquired_at":x.acquired_at.isoformat()+"Z",
            "activated_at":x.activated_at.isoformat()+"Z" if x.activated_at else None,
            "expires_at":x.expires_at.isoformat()+"Z" if x.expires_at else None,
            "url":detail.prize_url if detail else "",
            "coupon_code":detail.coupon_code if detail else ""}


async def user_prizes(req):
    from clicker_api import j
    uid=_principal(req)
    with BotSession() as db:
        if not allowed(db,uid):return j({"error":"Рулетка закрыта"},403)
        items=db.query(RouletteInventory).filter_by(user_id=uid).order_by(RouletteInventory.id.desc()).limit(100).all()
        username=os.getenv("BOT_USERNAME","").replace("@","").strip()
        link=("https://t.me/"+username+"?start=roulette_pass"
              if re.fullmatch(r"[A-Za-z0-9_]{5,32}",username) else "")
        keys=[x.request_key for x in items]
        details={x.request_key:x for x in db.query(RoulettePrizeDetails).filter(
            RoulettePrizeDetails.user_id==uid,
            RoulettePrizeDetails.request_key.in_(keys)).all()} if keys else {}
        return j({"prizes":[_inventory_dict(x,details.get(x.request_key))
                            for x in items],"bot_pass_link":link,
                  "server_time":datetime.utcnow().isoformat()+"Z"})


async def use_prize(req):
    from clicker_api import j, locked_transfer_balance
    uid=_principal(req);data=await req.json()
    rid=data.get("id")
    if type(rid) is not int or rid<=0:return j({"error":"Неверный приз"},400)
    with BotSession() as db:
        try:
            locked_transfer_balance(db,uid)
            if sanctioned(db,uid,BotUserBlock,Settings):
                db.rollback()
                return j({"error":"Аккаунт SCM заблокирован"},403)
            if not allowed(db,uid):
                db.rollback();return j({"error":"Рулетка закрыта"},403)
            item=db.query(RouletteInventory).filter_by(id=rid,user_id=uid).first()
            if not item or item.kind not in ("boost","coupon") or item.status!="active":
                db.rollback();return j({"error":"Приз недоступен"},409)
            item.activated_at=datetime.utcnow()
            if item.kind=="boost":
                item.expires_at=item.activated_at+timedelta(minutes=item.amount)
                item.status="activated"
            else:
                item.status="used"
            db.commit()
            if item.kind=="boost":
                BOOST_CACHE.pop(uid,None)
            return j({"ok":True,"expires_at":item.expires_at.isoformat() if item.expires_at else None})
        except Exception:
            db.rollback()
            raise


def clicker_boost_periods(uid,start,end):
    """Read historical activation windows so offline taps get x2 only during the hour."""
    from sqlalchemy.exc import OperationalError
    try:
        with BotSession() as db:
            return [(begin,finish) for begin,finish in db.query(
                RouletteInventory.activated_at,RouletteInventory.expires_at).filter(
                    RouletteInventory.user_id==uid,RouletteInventory.kind=='boost',
                    RouletteInventory.status.in_(['activated','expired']),
                    RouletteInventory.activated_at.isnot(None),
                    RouletteInventory.activated_at<=end,
                    RouletteInventory.expires_at>start).all()]
    except OperationalError as exc:
        # An installation without the optional roulette has no boost awards.
        if 'no such table' in str(exc).lower():
            return []
        raise


def active_clicker_bonus_multiplier(uid):
    """Optional Clicker hook. Short per-user cache, fail-open for normal taps.

    When roulette is unavailable, always return 1.0; never block tapping.
    """
    now=time.monotonic()
    cached=BOOST_CACHE.get(uid)
    if cached and now<cached[0]:return cached[1]
    try:
        with BotSession() as db:
            expires_at=db.query(func.max(RouletteInventory.expires_at)).filter(
                RouletteInventory.user_id==uid,
                RouletteInventory.kind=="boost",
                RouletteInventory.status=="activated",
                RouletteInventory.expires_at>datetime.utcnow()).scalar()
        remaining=max(0.0,(expires_at-datetime.utcnow()).total_seconds()) if expires_at else 0.0
        multiplier=2.0 if remaining>0 else 1.0
        if len(BOOST_CACHE)>3000:BOOST_CACHE.clear()
        # A cached positive result must never outlive the prize's deadline.
        ttl=min(BOOST_CACHE_TTL,remaining) if multiplier>1 else BOOST_CACHE_TTL
        BOOST_CACHE[uid]=(now+ttl,multiplier)
        return multiplier
    except Exception:
        BOOST_CACHE[uid]=(now+2,1.0)
        return 1.0


async def admin_tasks(req):
    from clicker_api import j
    uid=_principal(req)
    with BotSession() as db:
        if not is_super(uid):return j({"error":"Только суперадминистраторам"},403)
        claims=db.query(RouletteTaskClaim).order_by(RouletteTaskClaim.id.desc()).limit(50).all()
        pending=db.query(RouletteInventory).filter_by(kind="gift",status="pending").order_by(RouletteInventory.id.desc()).limit(100).all()
        return j({"tasks":current_tasks(db),
                  "claims":[{"user_id":x.user_id,"task_id":x.task_id,"amount":x.amount,
                              "kind":x.kind,"date":x.claimed_at.isoformat()} for x in claims],
                  "pending_gifts":[{"id":x.id,"user_id":x.user_id,"title":x.title} for x in pending]})


async def admin_save_tasks(req):
    from clicker_api import j
    uid=_principal(req);raw=await req.json()
    with BotSession() as db:
        if not is_super(uid):return j({"error":"Только суперадминистраторам"},403)
        try:tasks=validate_tasks(raw.get("tasks"))
        except ValueError as e:return j({"error":str(e)},400)
        row=db.query(Settings).filter_by(key=TASKS_KEY).first()
        serialized=json.dumps(tasks,ensure_ascii=False)
        if row:row.value=serialized
        else:db.add(Settings(key=TASKS_KEY,value=serialized))
        db.commit()
        return j({"ok":True,"tasks":tasks})


async def admin_fulfill_gift(req):
    from clicker_api import j
    uid=_principal(req);data=await req.json()
    rid=data.get("id")
    if type(rid) is not int or rid<=0:return j({"error":"Неверный приз"},400)
    with BotSession() as db:
        if not is_super(uid):return j({"error":"Только суперадминистраторам"},403)
        item=db.query(RouletteInventory).filter_by(id=rid,kind="gift",status="pending").first()
        if not item:return j({"error":"Подарок уже выдан или не найден"},409)
        item.status="used"
        db.commit()
        return j({"ok":True})


async def admin_statistics(req):
    from clicker_api import j
    uid=_principal(req)
    with BotSession() as db:
        if not is_super(uid):return j({"error":"Только суперадминистраторам"},403)
        count=int(db.query(func.count(RouletteSpin.id)).scalar() or 0)
        spend=int(db.query(func.coalesce(func.sum(RouletteSpin.price_e),0)).scalar() or 0)
        awards=int(db.query(func.coalesce(func.sum(RouletteSpin.amount),0)).filter(RouletteSpin.prize_kind=="e").scalar() or 0)
        distribution=[{"title":t,"count":int(c)} for t,c in
             db.query(RouletteSpin.prize_title,func.count(RouletteSpin.id)).group_by(RouletteSpin.prize_title).order_by(func.count(RouletteSpin.id).desc()).limit(50)]
        pending_gifts=int(db.query(func.count(RouletteInventory.id)).filter_by(kind="gift",status="pending").scalar() or 0)
        return j({"spins_total":count,"spent_e":spend,"won_e":awards,
                  "pending_gifts":pending_gifts,"distribution":distribution})


def admin_history_data(db, *, offset=0, view="history", user_id=None, search="", prize=""):
    """Search all winners or paginate prizes for one Telegram ID."""
    from sqlalchemy import cast, or_
    fold = func.lower
    if (search or prize) and db.get_bind().dialect.name == "sqlite":
        # SQLite's built-in lower() only handles ASCII, including for Russian names.
        db.connection().connection.driver_connection.create_function(
            "scm_casefold", 1, lambda value: str(value or "").casefold())
        fold = func.scm_casefold
    if view == "users":
        counts = (db.query(RouletteSpin.user_id.label("uid"),
                          func.count(RouletteSpin.id).label("wins"),
                          func.max(RouletteSpin.id).label("last"))
                  .group_by(RouletteSpin.user_id).subquery())
        name = func.coalesce(Participant.name, NicknameRegistry.name,
                             NicknameRegistry.game_nickname, "Пользователь")
        query = (db.query(counts.c.uid, counts.c.wins, name.label("name"))
                 .outerjoin(Participant, Participant.user_id == counts.c.uid)
                 .outerjoin(NicknameRegistry, NicknameRegistry.user_id == counts.c.uid))
        if search:
            query = query.filter(or_(
                cast(counts.c.uid, String).contains(search, autoescape=True),
                fold(name).contains(search.casefold(), autoescape=True),
                fold(Participant.game_nickname).contains(search.casefold(), autoescape=True),
                fold(NicknameRegistry.game_nickname).contains(search.casefold(), autoescape=True)))
        rows = query.order_by(counts.c.last.desc()).offset(offset).limit(51).all()
        return {"offset": offset, "limit": 50, "has_more": len(rows) > 50,
                "users": [{"user_id": uid, "name": n, "wins": int(wins)}
                          for uid, wins, n in rows[:50]]}
    query = db.query(RouletteSpin)
    if user_id is not None:
        query = query.filter(RouletteSpin.user_id == user_id)
    if prize:
        query = query.filter(fold(RouletteSpin.prize_title).contains(prize.casefold(), autoescape=True))
    rows = query.order_by(RouletteSpin.id.desc()).offset(offset).limit(51).all()
    return {"offset": offset, "limit": 50, "has_more": len(rows) > 50,
            "items": [{"user_id": x.user_id, "title": x.prize_title, "kind": x.prize_kind,
                       "amount": x.amount, "price_e": x.price_e,
                       "date": x.created_at.isoformat()} for x in rows[:50]]}


async def admin_history(req):
    from clicker_api import j
    uid=_principal(req)
    try:offset=max(0,min(int(req.query.get("offset","0")),100000))
    except (ValueError,TypeError):offset=0
    with BotSession() as db:
        if not is_super(uid):return j({"error":"Только суперадминистраторам"},403)
        raw_id = req.query.get("user_id")
        try:
            user_id = int(raw_id) if raw_id else None
            if user_id is not None and user_id <= 0:
                raise ValueError()
        except (ValueError, TypeError):
            return j({"error": "Введите корректный Telegram ID"}, 400)
        return j(admin_history_data(
            db, offset=offset, user_id=user_id,
            view=req.query.get("view", "history"),
            search=str(req.query.get("search", "")).strip()[:100],
            prize=str(req.query.get("prize", "")).strip()[:120]))


async def admin_mass_grant(req):
    """Only root admins may mint E or free spins or issue gifts in a batch.

    Validate all recipients before beginning; use BOT advisory wallet locks in
    ascending ID order, with receipts and credits in one transaction.
    """
    from clicker_api import j, core_delta, locked_transfer_balance
    actor=_principal(req)
    if not is_super(actor):return j({"error":"Только суперадминистратор"},403)
    data=await req.json()
    key=data.get("batch_key");kind=data.get("kind");title=data.get("title");amount=data.get("amount")
    targets=data.get("user_ids")
    if not isinstance(key,str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,60}",key):
        return j({"error":"Недопустимый ключ операции"},400)
    if kind not in ("e","free","gift") or type(amount) is not int:
        return j({"error":"Неверный тип награды"},400)
    if (kind=="e" and not 1<=amount<=500) or (kind=="free" and not 1<=amount<=20) or (kind=="gift" and amount!=0):
        return j({"error":"Недопустимый размер награды"},400)
    if not isinstance(title,str) or not 1<=len(title.strip())<=120:
        return j({"error":"Введите название награды"},400)
    if not isinstance(targets,list) or not 1<=len(targets)<=100 or any(type(x) is not int or x<=0 for x in targets):
        return j({"error":"От 1 до 100 действительных Telegram ID"},400)
    ids=sorted(set(targets))
    with BotSession() as db:
        try:
            # PostgreSQL: acquire per-user advisory locks in ascending order.
            # SQLite: BEGIN IMMEDIATE is a *database-wide* writer lock;
            # repeating it for every user raises "cannot start a transaction
            # within a transaction" and aborts an otherwise valid grant.
            if db.get_bind().dialect.name == "sqlite":
                locked_transfer_balance(db, ids[0])
            else:
                for target in ids:
                    locked_transfer_balance(db,target)
            registered={v for (v,) in db.query(Participant.user_id).filter(Participant.user_id.in_(ids)).all()}
            if set(ids)-registered:
                db.rollback()
                return j({"error":"Среди получателей есть незарегистрированные пользователи"},400)
            existing=db.query(RouletteAdminGrant).filter_by(batch_key=key).all()
            if existing:
                shape={(x.recipient_id,x.kind,x.amount,x.title) for x in existing}
                expected={(i,kind,amount,title.strip()) for i in ids}
                if shape!=expected:
                    db.rollback()
                    return j({"error":"Ключ операции уже использован с другими параметрами"},409)
                db.rollback()
                return j({"ok":True,"replayed":True,"recipients":len(ids)})
            if any(sanctioned(db,target,BotUserBlock,Settings) for target in ids):
                db.rollback()
                return j({"error":"Среди получателей есть заблокированные пользователи"},403)
            for target in ids:
                if kind=="e":
                    core_delta(None,target,amount,giver=actor,reason="roulette_admin",bot_db=db)
                elif kind=="free":
                    from roulette import RouletteAllowance
                    a=db.get(RouletteAllowance,target)
                    if not a:a=RouletteAllowance(user_id=target,free_spins=0);db.add(a)
                    a.free_spins+=amount
                elif kind=="gift":
                    db.add(RouletteInventory(user_id=target,request_key="grant_"+key,
                        prize_id="admin_gift",title=title.strip(),kind="gift",amount=0,status="pending"))
                db.add(RouletteAdminGrant(batch_key=key,recipient_id=target,actor_id=actor,
                    kind=kind,title=title.strip(),amount=amount))
            db.commit()
            return j({"ok":True,"recipients":len(ids)})
        except Exception:
            db.rollback()
            raise



def available_guest_passes(telegram_user_id):
    """List only unused passes tied to the real Telegram identity."""
    with BotSession() as db:
        return [
            {"id": item.id, "title": item.title}
            for item in db.query(RouletteInventory)
                .filter_by(user_id=telegram_user_id, kind="pass", status="active")
                .order_by(RouletteInventory.id.asc()).limit(30).all()
        ]


def apply_guest_pass(telegram_user_id, pass_id, slot_number, *,
                     expected_profile_id=None, display_name="", username="",
                     android_round=None, android_actor=None):
    """Atomically trade ONE unused roulette pass for ONE confirmed E-guest seat.

    No PlusPoint write is made. The guest seat and the pass are committed in
    the same BOT DB transaction. The existing E-paid admission capacity locks
    and constraints are preserved. Does not allow free candidates in E-only
    mode or entry when guests are disabled.
    """
    from database import Database
    from models import ParticipantRole, CollectionSlot, CollectionEntry
    from sqlalchemy import text

    if (type(telegram_user_id) is not int or telegram_user_id <= 0
            or type(pass_id) is not int or pass_id <= 0
            or slot_number not in (1, 2)):
        raise ValueError("Некорректные данные пропуска")
    with Database() as db:
        try:
            # First obtain the same collection-specific admission lock as the
            # standard E-payment method. SQLite needs a single write lock.
            if slot_number == 1:
                db._lock_primary_collection_capacity()
            elif db.db.get_bind().dialect.name == "sqlite":
                db.db.execute(text("BEGIN IMMEDIATE"))
            from party_android_recovery_barrier import guard_writes
            guard_writes(db.db.connection(), telegram_user_id)
            slot = (db.db.query(CollectionSlot).filter_by(slot_number=2)
                    .with_for_update().first()) if slot_number == 2 else None

            db._android_check_round(slot_number, android_round, slot)
            profile_id = (db.android_guest_profile(telegram_user_id) if android_actor is not None
                          else db.get_effective_user_id(telegram_user_id))
            if (abs(profile_id) != telegram_user_id
                    or (expected_profile_id is not None and profile_id != expected_profile_id)
                    or not db._valid_collection_profile_id(profile_id)):
                raise ValueError("Игровой профиль изменился. Откройте применение пропуска заново.")
            # Serialize with wallet redemption in both collections and both
            # profiles. A free pass substitutes for E, not for the weekly cap.
            db._lock_plus_wallet(telegram_user_id)
            if android_actor is not None:
                db._android_guest_identity(telegram_user_id, profile_id)
                if slot_number == 1:
                    db._android_primary_guest_guard(profile_id)
            db._check_paid_guest_weekly_limit(telegram_user_id)
            pass_item = (db.db.query(RouletteInventory)
                         .filter_by(id=pass_id, user_id=telegram_user_id, kind="pass")
                         .with_for_update().first())
            if pass_item is None or pass_item.status != "active":
                raise ValueError("Пропуск уже использован или не найден")

            if slot_number == 1:
                if db._primary_live_setting("collection_open", "0") != "1":
                    raise ValueError("Сбор №1 закрыт — пропуск сохранён")
                if db._primary_live_setting("collection_test_mode", "0") == "1":
                    raise ValueError("В тестовом сборе платные гости отключены — пропуск сохранён")
                mode = db._primary_guest_mode()
                if mode not in ("e", "legacy"):
                    raise ValueError("Участие за Е в сборе №1 отключено — пропуск сохранён")
                capacity = db._primary_capacity_limits()["guest"]
                if capacity < 1 or db._primary_guest_e_cost() <= 0:
                    raise ValueError("Гостевые места за Е не настроены — пропуск сохранён")
                participant = db.get_participant(profile_id)
                if participant is None or participant.role != ParticipantRole.PENDING:
                    raise ValueError("Место уже назначено или профиль не зарегистрирован")
                approved_guests = db.get_participants_by_role(ParticipantRole.GUEST)
                if len(approved_guests) >= capacity:
                    raise ValueError("Гостевые места сбора №1 закончились — пропуск сохранён")
                if mode == "e":
                    e_cap = capacity
                else:
                    ratio = db._live_plus_guest_ratio()
                    extra_raw = db._primary_live_setting("plus_guest_extra_slots", "0")
                    try:
                        extra = int(extra_raw)
                    except (TypeError, ValueError):
                        extra = 0
                    e_cap = max(0, capacity * ratio // 100 + max(0, extra))
                used_e_slots = sum(bool(p.guest_via_plus) for p in approved_guests)
                if used_e_slots >= e_cap:
                    raise ValueError("Места за Е в сборе №1 закончились — пропуск сохранён")
                participant.role = ParticipantRole.GUEST
                participant.is_guest = True
                participant.guest_via_plus = True
            else:
                if slot is None or slot.status != "open":
                    raise ValueError("Сбор №2 закрыт — пропуск сохранён")
                if slot.mode == "test":
                    raise ValueError("В тестовом сборе пропуск применить нельзя")
                if db.get_collection_entry(2, profile_id) is not None:
                    raise ValueError("Вы уже участвуете в сборе №2 — пропуск сохранён")
                offer = db.get_collection_two_e_guest_availability()
                if offer["available"] <= 0 or offer["cost"] <= 0:
                    raise ValueError("Нет доступных гостевых мест за Е в сборе №2 — пропуск сохранён")
                registry = db.get_nickname_tag(profile_id)
                primary = db.get_participant(profile_id)
                if primary is None:
                    raise ValueError("Игровой профиль не зарегистрирован")
                db.db.add(CollectionEntry(
                    collection_id=slot.id, user_id=profile_id,
                    display_name=str(display_name or primary.name or "")[:255],
                    username=str(username or primary.username or "")[:255],
                    game_nickname=str((registry.game_nickname if registry else None)
                                      or primary.game_nickname or "")[:100],
                    game_tag=str((registry.game_tag if registry else None)
                                 or primary.game_tag or "")[:50],
                    role="guest", is_guest=True, tickets=0, ruby_amount=0,
                    total_price=0, receipt_status="redeemed_e",
                    approved_at=datetime.now(),
                ))
            # No E credit or debit: the prize directly exempts E admission.
            key = f"guest_e_payment:{slot_number}:{profile_id}"
            payment_link = db.db.query(Settings).filter_by(key=key).first()
            if payment_link is None:
                db.db.add(Settings(key=key, value=f"pass:{pass_item.id}"))
            else:
                payment_link.value = f"pass:{pass_item.id}"
            pass_item.status = "used"
            pass_item.activated_at = datetime.utcnow()
            from guest_usage import record_pass
            record_pass(db, pass_item, slot_number, profile_id)
            db._android_collection_audit(android_actor, "guest_pass", slot_number, profile_id, {"pass_id": pass_id})
            db.db.commit()
            return {"slot": slot_number, "profile_id": profile_id,
                    "pass_id": pass_id, "charged_e": 0}
        except Exception:
            db.db.rollback()
            raise


def extra_routes():
    return [
        ("get","/api/roulette/tasks",tasks_state),
        ("post","/api/roulette/group-invite",group_invite),
        ("post","/api/roulette/tasks/claim",claim_task),
        ("get","/api/roulette/prizes",user_prizes),
        ("post","/api/roulette/prizes/use",use_prize),
        ("get","/api/roulette/admin/tasks",admin_tasks),
        ("post","/api/roulette/admin/tasks/save",admin_save_tasks),
        ("post","/api/roulette/admin/gifts/fulfilled",admin_fulfill_gift),
        ("get","/api/roulette/admin/stats",admin_statistics),
        ("get","/api/roulette/admin/history",admin_history),
        ("post","/api/roulette/admin/grant",admin_mass_grant),
    ]

