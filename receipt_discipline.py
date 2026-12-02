"""Record receipt approvals and apply supervisor decisions atomically."""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, text

from config import SCM_ROOT_ADMINS, config
from models import PlusPoint, ReceiptApproval, SalariedAdmin, SessionLocal, Settings

MENU = "📋 Нарушения по чекам"
LEVELS = {1: "Выговор", 2: "Строгий выговор", 3: "Снятие с должности администратора"}


def protected(uid):
    return uid in config.ADMIN_IDS or uid in SCM_ROOT_ADMINS


def staff_setting(session):
    return session.query(Settings).filter_by(key="dynamic_admin_ids").with_for_update().first()


def staff_values(setting):
    return [value.strip() for value in (setting.value if setting else "").split(",") if value.strip()]


def record_approval(session, actor, user_id, source, *, contribution_id=None):
    if actor is None or protected(actor):
        return None
    if str(actor) not in staff_values(staff_setting(session)):
        raise PermissionError("Права администратора отозваны")
    approval = ReceiptApproval(admin_id=actor, player_id=user_id, source=source,
                               contribution_id=contribution_id)
    session.add(approval)
    session.flush()
    return approval.id


@dataclass(frozen=True)
class Decision:
    admin_id: int
    level: int
    points: int
    new: bool

    def label(self):
        return LEVELS[self.level]


def apply_warning(approval_id, supervisor):
    if supervisor not in config.ADMIN_IDS:
        raise PermissionError("Взыскания доступны только суперадминистраторам")
    with SessionLocal.begin() as session:
        dialect = session.get_bind().dialect.name
        if dialect == "sqlite":
            session.execute(text("BEGIN IMMEDIATE"))
        setting = staff_setting(session)
        row = session.get(ReceiptApproval, approval_id, with_for_update=True)
        if row is None:
            raise ValueError("Одобрение чека не найдено")
        if row.level is not None:
            return Decision(row.admin_id, row.level, row.points_removed, False)
        ids = staff_values(setting)
        if protected(row.admin_id) or str(row.admin_id) not in ids:
            raise ValueError("У пользователя нет действующих прав администратора")
        previous_removal = session.query(func.max(ReceiptApproval.disciplined_at)).filter_by(
            admin_id=row.admin_id, level=3).scalar()
        prior = session.query(ReceiptApproval).filter_by(admin_id=row.admin_id).filter(
            ReceiptApproval.level.is_not(None))
        if previous_removal is not None:
            if row.approved_at <= previous_removal:
                raise ValueError("Чек относится к предыдущему периоду работы администратора")
            prior = prior.filter(ReceiptApproval.disciplined_at > previous_removal)
        row.level = min(prior.count() + 1, 3)
        row.supervisor_id = supervisor
        row.disciplined_at = datetime.utcnow()
        row.points_removed = 0
        if row.level == 3:
            if dialect == "postgresql":
                session.execute(text("SELECT pg_advisory_xact_lock(:uid)"), {"uid": row.admin_id})
            balances = (session.query(PlusPoint.chat_id, func.sum(PlusPoint.amount))
                        .filter_by(receiver_id=row.admin_id).group_by(PlusPoint.chat_id).all())
            for chat_id, balance in balances:
                remaining = max(0, int(balance or 0))
                row.points_removed += remaining
                # The total may exceed PostgreSQL's INTEGER ledger column.
                while remaining:
                    chunk = min(remaining, 2_000_000_000)
                    session.add(PlusPoint(chat_id=chat_id, giver_id=supervisor,
                                          receiver_id=row.admin_id, amount=-chunk,
                                          reason="admin_reset"))
                    remaining -= chunk
            setting.value = ",".join(value for value in ids if value != str(row.admin_id))
            session.query(SalariedAdmin).filter_by(user_id=row.admin_id).delete()
        decision = Decision(row.admin_id, row.level, row.points_removed, True)
    # Invalidate only after the transaction has committed successfully.
    if decision.level == 3:
        from database import Database
        Database._settings_cache.pop('dynamic_admin_ids',None)
        from utils import invalidate_dynamic_admin_cache
        invalidate_dynamic_admin_cache()
    return decision


def history(page):
    with SessionLocal() as session:
        rows = (session.query(ReceiptApproval).filter(ReceiptApproval.level.is_not(None))
                .order_by(ReceiptApproval.disciplined_at.desc(), ReceiptApproval.id.desc())
                .offset(page * 15).limit(16).all())
        return [
            f"{row.disciplined_at:%d.%m.%Y %H:%M} UTC · админ {row.admin_id}\n"
            f"№{row.level} · {LEVELS[row.level]} · чек #{row.id} · {row.source}\n"
            f"Игрок {row.player_id} · вынес {row.supervisor_id}"
            + (f" · списано {row.points_removed} Е" if row.level == 3 else "")
            for row in rows[:15]
        ], len(rows) > 15
