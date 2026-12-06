"""SCM access is saved nickname + tag, never an inferred Telegram subscription.

Call sync helpers inside the existing DB executor. No positive permission cache:
profile deletion and blocklist changes must affect already-open WebViews too.
"""
from sqlalchemy import select, union_all, literal, cast, String
from models import Participant, NicknameRegistry, BotUserBlock, Settings
from party_android_recovery_barrier import BARRIERS

SCM_ADMIN_URL = 'https://t.me/Scm_maria'
REGISTRATION_REQUIRED = (
    '❌ Для участия нужны игровой ник и тег. '
    'Обратитесь к руководителю SCM, чтобы зарегистрироваться в группе и боте.\n'
    'Связь с администратором: @Scm_maria'
)


def registration_keyboard():
    from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text='💬 Связаться с администратором', url=SCM_ADMIN_URL)]])

BLOCKED = '⛔ Доступ к SCM Party заблокирован администратором.'
MIGRATION_FROZEN = 'Перенос аккаунта: вход временно недоступен.'


def complete_identity(nickname, tag):
    placeholders = {'не указан', 'не указано', 'не указана', '-', 'none', 'null'}
    return all(isinstance(v, str) and bool(v.strip()) and v.strip().casefold() not in placeholders
               for v in (nickname, tag))


def registered_identity(session, profile_id):
    # Prefer the canonical group registry, but never mix fields across rows.
    queries = []
    if int(profile_id) > 0:
        queries.append(select(NicknameRegistry.game_nickname, NicknameRegistry.game_tag).where(
            NicknameRegistry.user_id == int(profile_id)))
    queries.append(select(Participant.game_nickname, Participant.game_tag).where(
        Participant.user_id == int(profile_id)))
    for row in session.execute(union_all(*queries)).all():
        if complete_identity(*row):
            return tuple(row)
    return None


def identity_present(session, profile_id):
    return registered_identity(session, profile_id) is not None


def access_reason(session, telegram_id, *, staff=False):
    uid = int(telegram_id)
    if uid <= 0:
        return REGISTRATION_REQUIRED
    if session.execute(select(BARRIERS.c.user_id).where(BARRIERS.c.user_id==uid)).first():
        return MIGRATION_FROZEN
    if (session.query(BotUserBlock.id).filter_by(user_id=uid).first() or
            session.query(Settings.id).filter_by(key=f'manual_sanction_pending:{uid}').first()):
        return BLOCKED
    if not staff and not identity_present(session, uid):
        return REGISTRATION_REQUIRED
    return ''


def bot_access_reason(telegram_id):
    from database import Database
    from utils import is_admin
    with Database() as db:
        return access_reason(db.db, telegram_id, staff=is_admin(telegram_id))


def require_collection_identity(session, profile_id):
    """Strict service boundary for self-service and receipt approval."""
    uid = abs(int(profile_id))
    if session.execute(select(BARRIERS.c.user_id).where(BARRIERS.c.user_id==uid)).first():
        raise ValueError(MIGRATION_FROZEN)
    if (session.query(BotUserBlock.id).filter_by(user_id=uid).first() or
            session.query(Settings.id).filter_by(key=f'manual_sanction_pending:{uid}').first()):
        raise ValueError(BLOCKED)
    pair = registered_identity(session, profile_id)
    if pair is None:
        raise ValueError(REGISTRATION_REQUIRED)
    return pair


def native_state_fields(uid, outer=None):
    """Reusable live projections, optionally correlated to the session row."""
    def correlated(query):
        return query.correlate(outer) if outer is not None else query
    def key(prefix):
        return prefix + str(uid) if outer is None else literal(prefix) + cast(uid, String)
    def setting(name):
        return correlated(select(Settings.value).where(Settings.key == name)).scalar_subquery()
    def participant(column):
        return correlated(select(column).where(Participant.user_id == uid)).scalar_subquery()
    def registry(column):
        return correlated(select(column).where(NicknameRegistry.user_id == uid)).scalar_subquery()
    return (
        correlated(select(BARRIERS.c.user_id).where(BARRIERS.c.user_id == uid)).exists().label('migration_frozen'),
        correlated(select(BotUserBlock.id).where(BotUserBlock.user_id == uid)).exists().label('blocked'),
        correlated(select(Settings.id).where(Settings.key == key('manual_sanction_pending:'))).exists().label('pending'),
        setting(key('party_android_generation:')).label('generation'),
        registry(NicknameRegistry.game_nickname).label('reg_nick'),
        registry(NicknameRegistry.game_tag).label('reg_tag'),
        participant(Participant.game_nickname).label('part_nick'),
        participant(Participant.game_tag).label('part_tag'),
        participant(Participant.external_member).label('external'),
    )


def native_account_state(session, telegram_id):
    """One live read of registration, sanctions and credential generation; never cache access."""
    uid = int(telegram_id)
    if uid <= 0:
        return REGISTRATION_REQUIRED, ''
    snap = session.execute(select(*native_state_fields(uid))).mappings().one()
    return decode_native_state(snap)


def decode_native_state(snap):
    generation = snap['generation'] or ''
    if snap.get('migration_frozen'):
        return MIGRATION_FROZEN, generation
    if snap['blocked'] or snap['pending']:
        return BLOCKED, generation
    registered = complete_identity(snap['reg_nick'], snap['reg_tag'])
    fallback = complete_identity(snap['part_nick'], snap['part_tag'])
    if not (registered or fallback) or (snap['external'] is True and not registered):
        return REGISTRATION_REQUIRED, generation
    return '', generation


def native_access_reason(session, telegram_id):
    """Require genuine registration even for staff; external manual profiles alone cannot sign in."""
    return native_account_state(session, telegram_id)[0]
