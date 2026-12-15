from __future__ import annotations
import os, json, time, hmac, hashlib, urllib.parse, logging, uuid, mimetypes, re
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from datetime import datetime, timedelta
from aiohttp import web
from sqlalchemy import create_engine, Column, Integer, BigInteger, String, Boolean, DateTime, Text, Float, UniqueConstraint, func, inspect, text, case, or_
from sqlalchemy.exc import IntegrityError, OperationalError, TimeoutError as SQLAlchemyTimeoutError
from sqlalchemy.orm import sessionmaker, declarative_base
# ВАЖНО: Base/engine/SessionLocal бота импортируются под ДРУГИМИ именами -
# ниже они ПЕРЕОПРЕДЕЛЯЮТСЯ (те же имена Base/SessionLocal, но указывают
# уже на ОТДЕЛЬНУЮ локальную базу кликера). Это сделано специально: весь
# остальной код в этом файле (~170 функций, ~50 классов таблиц) продолжает
# писать `db=SessionLocal()` и `class ClickerXxx(Base)` без единого
# изменения - но теперь это автоматически означает "локальная быстрая база
# кликера", а не "та же база, что и у бота". Функции, которым ДЕЙСТВИТЕЛЬНО
# нужна база бота (баланс "Е", участники, настройки, зарплатные админы,
# розыгрыши) - используют BotSessionLocal()/_bot_db() явно, отдельно.
from models import Base as BotBase, engine as bot_engine, SessionLocal as BotSessionLocal, Participant, PlusPoint, UserRatingStats, SalariedAdmin, Giveaway, GiveawayParticipant, Settings, ChatMember, ChatActivityDaily, ClickerTransferReceipt, ClickerPurchaseReceipt

log = logging.getLogger('scm.clicker')

# ===== ОТДЕЛЬНАЯ БАЗА КЛИКЕРА (по просьбе Ивана) =====
# ПРОБЛЕМА: после переезда ВСЕГО (бот + кликер + Алиса) на общий сетевой
# PostgreSQL кликер начал ощутимо тормозить на каждом тапе (~90 мс на
# каждое из ~30 обращений к базе за один payload()). Бот тоже стал
# немного медленнее, но для него это не так критично - он не требует
# мгновенного отклика на КАЖДОЕ нажатие, как игра с тапами.
# РЕШЕНИЕ: у кликера своя, отдельная (по умолчанию локальная SQLite) база
# для ВСЕХ его собственных таблиц - без сетевой задержки вообще. Общий с
# ботом баланс "Е" (таблица PlusPoint) и данные участников по-прежнему
# читаются с сервера бота - см. _bot_db()/BotSessionLocal выше - но НЕ на
# каждый тап (см. refresh_external_balance), а по необходимости.
CLICKER_DATABASE_URL = os.getenv('CLICKER_DATABASE_URL', 'sqlite:///data/clicker.db')
_clicker_connect_args = {}
if CLICKER_DATABASE_URL.startswith('sqlite'):
    _clicker_connect_args = {'check_same_thread': False, 'timeout': 15}
    if CLICKER_DATABASE_URL.startswith('sqlite:///') and not CLICKER_DATABASE_URL.startswith('sqlite:////'):
        _clicker_db_path = CLICKER_DATABASE_URL[len('sqlite:///'):]
        _clicker_db_parent = os.path.dirname(_clicker_db_path)
        if _clicker_db_parent:
            os.makedirs(_clicker_db_parent, exist_ok=True)

elif CLICKER_DATABASE_URL.startswith('postgresql'):
    _clicker_connect_args = {'connect_timeout': 5}

engine = create_engine(
    CLICKER_DATABASE_URL, connect_args=_clicker_connect_args,
    **({'pool_size': max(1, int(os.getenv('SCM_CLICKER_PG_POOL_SIZE', '20'))), 'max_overflow': max(0, int(os.getenv('SCM_CLICKER_PG_MAX_OVERFLOW', '30'))), 'pool_timeout': max(1, int(os.getenv('SCM_CLICKER_PG_POOL_TIMEOUT', '30'))), 'pool_pre_ping': True} if CLICKER_DATABASE_URL.startswith('postgresql') else {})
)
if CLICKER_DATABASE_URL.startswith('sqlite'):
    from sqlalchemy import event as _sa_event
    @_sa_event.listens_for(engine, "connect")
    def _clicker_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=15000")
        cursor.close()

SessionLocal = sessionmaker(bind=engine)
Base = declarative_base()

# Рейтинг дорогой: «Все» пересчитывает реальные E-балансы, а недельный/месячный
# рейтинг агрегирует PlusPoint. Кэшируем готовые строки на 60 минут.
LEADERBOARD_CACHE_SECONDS = 300
_LEADERBOARD_CACHE = {}
_RANK_HIDDEN_CACHE = {'ts': -1000000000.0, 'ids': set()}

BOT_TOKEN = os.getenv('BOT_TOKEN','')
ROOT_ADMINS = {int(x.strip()) for x in (os.getenv('SCM_ROOT_ADMINS','') + ',' + os.getenv('ADMIN_IDS','')).split(',') if x.strip().isdigit() and int(x.strip()) > 0}
SESSION_COOKIE = 'scm_clicker_session'
# БАГ, который это чинит: сессия ассистента жила всего 24 часа (86400с), и
# при этом нигде не было автопродления токена - через сутки у КАЖДОГО
# пользователя ассистент тихо "отваливался" (401 на все запросы), и
# требовалась ручная перепривязка. Ассистент - фоновое приложение, которое
# должно оставаться подключённым подолгу, поэтому срок жизни увеличен до
# 30 дней вместо суток.
SESSION_TTL = 2592000

class ClickerAccount(Base):
    __tablename__='clicker_accounts'
    id=Column(Integer, primary_key=True)
    user_id=Column(BigInteger, unique=True, nullable=False, index=True)
    e_balance=Column(Integer, default=0)
    xp=Column(Integer, default=0)
    level=Column(Integer, default=1)
    energy=Column(Integer, default=1000)
    max_energy=Column(Integer, default=1000)
    click_power=Column(Float, default=1)
    auto_per_sec=Column(Integer, default=0)
    auto_taps_total=Column(BigInteger, default=0)
    auto_taps_today=Column(Integer, default=0)  # automatic tap COUNT, does not affect energy
    multiplier=Column(Integer, default=1)
    multiplier_expires_at=Column(DateTime, nullable=True)
    tap_fraction=Column(Float, default=0.0)  # дробный остаток тапов (например при tap_reward=0.1 E) - копится тут, в баланс уходит только целыми E, когда наберётся 1
    pending_sync_e=Column(Integer, default=0)  # legacy column; kept for DB compatibility, no withdrawal flow
    auto_earned_today=Column(Float, default=0)  # local daily counter for auto-income cap
    auto_earned_date=Column(String(10), nullable=True)  # 'YYYY-MM-DD' - на какой день считается auto_earned_today, сбрасывается при смене даты
    lifetime_clicker_earned=Column(Integer, default=0)  # всего заработано тапами+автодоходом за всё время - для карточки "Заработано" в профиле (та же причина не считать через PlusPoint, что и у auto_earned_today)
    last_synced_at=Column(DateTime, nullable=True)  # когда последний раз сверяли локальный баланс с общей историей PlusPoint (переводы/ручные подарки из группы)
    banned=Column(Boolean, default=False)
    display_name=Column(String(255), default='Игрок')
    username=Column(String(255), default='')
    game_tag=Column(String(50), default='')
    last_energy_at=Column(DateTime, default=datetime.utcnow)
    last_income_at=Column(DateTime, default=datetime.utcnow)
    created_at=Column(DateTime, default=datetime.utcnow)
    updated_at=Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

class ClickerUpgrade(Base):
    __tablename__='clicker_upgrades'
    id=Column(Integer, primary_key=True); user_id=Column(BigInteger, nullable=False, index=True); kind=Column(String(30), nullable=False); level=Column(Integer, default=0); updated_at=Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
class ClickerPurchaseApplied(Base):
    """Clicker-side exactly-once delivery marker for a BOT-funded purchase.

    Inserted in the SAME Clicker transaction as the upgrade/tour entitlement.
    """
    __tablename__='clicker_purchase_applied'
    id=Column(Integer,primary_key=True)
    user_id=Column(BigInteger,nullable=False,index=True)
    request_key=Column(String(80),nullable=False)
    created_at=Column(DateTime,default=datetime.utcnow,nullable=False)
    __table_args__=(UniqueConstraint('user_id','request_key',name='uq_clicker_purchase_applied'),)

class ClickerGiftPurchase(Base):
    __tablename__='clicker_gift_purchases'
    id=Column(Integer, primary_key=True); user_id=Column(BigInteger, nullable=False, index=True); recipient_id=Column(BigInteger, nullable=True, index=True); gift_key=Column(String(50), nullable=False); price=Column(Integer, nullable=False); currency=Column(String(10), default='E'); status=Column(String(20), default='sent'); created_at=Column(DateTime, default=datetime.utcnow)
class ClickerGiftFavorite(Base):
    __tablename__='clicker_gift_favorites'
    id=Column(Integer, primary_key=True); user_id=Column(BigInteger, nullable=False, index=True); gift_key=Column(String(50), nullable=False, index=True); created_at=Column(DateTime, default=datetime.utcnow)
class ClickerActivityLog(Base):
    """Лента 'Последняя активность' на странице профиля (получил подарок,
    выполнил задание, открыл достижение, собрал бонус) - записывается в
    момент события, поэтому история настоящая, а не придуманная."""
    __tablename__='clicker_activity_log'
    id=Column(Integer, primary_key=True); user_id=Column(BigInteger, nullable=False, index=True); icon=Column(String(10), default='⭐'); text=Column(String(255), nullable=False); created_at=Column(DateTime, default=datetime.utcnow, index=True)
def log_activity(db,uid,icon,text):
    db.add(ClickerActivityLog(user_id=uid,icon=icon,text=text[:255]))
class ClickerTap(Base):
    __tablename__='clicker_taps'
    id=Column(Integer, primary_key=True); user_id=Column(BigInteger, nullable=False, index=True); gain=Column(Float, nullable=False); tap_count=Column(Integer, default=1, nullable=False); created_at=Column(DateTime, default=datetime.utcnow, index=True)
class ClickerTapOutbox(Base):
    """Durable local award intent; a BOT receipt prevents repeat credits."""
    __tablename__ = 'clicker_tap_outbox'
    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger, nullable=False, index=True)
    event_key = Column(String(80), nullable=False, unique=True)
    amount = Column(Integer, nullable=False)
    reason = Column(String(30), nullable=False, default='clicker_tap')
    delivered_at = Column(DateTime, nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class ClickerTransfer(Base):
    __tablename__='clicker_transfers'
    id=Column(Integer, primary_key=True); sender_id=Column(BigInteger, nullable=False, index=True); receiver_id=Column(BigInteger, nullable=False, index=True); amount=Column(Integer, nullable=False); commission=Column(Integer, default=0); created_at=Column(DateTime, default=datetime.utcnow)
class ClickerTransferAudit(Base):
    """Local mirror of transfers confirmed in the BOT DB.

    The BOT's ClickerTransferReceipt is authoritative. This record exists
    for displaying history and can be reconstructed after a network failure.
    """
    __tablename__='clicker_transfer_audit'
    id=Column(Integer, primary_key=True)
    sender_id=Column(BigInteger, nullable=False)
    request_key=Column(String(80), nullable=False)
    receiver_id=Column(BigInteger, nullable=False)
    amount=Column(Integer, nullable=False)
    commission=Column(Integer, nullable=False)
    created_at=Column(DateTime, default=datetime.utcnow)
    __table_args__=(
        __import__('sqlalchemy').UniqueConstraint(
            'sender_id','request_key',name='uq_clicker_transfer_audit'
        ),
    )


class ClickerDailyClaim(Base):
    __tablename__='clicker_daily_claims'
    id=Column(Integer, primary_key=True); user_id=Column(BigInteger, nullable=False, unique=True, index=True); streak=Column(Integer, default=0); last_claim=Column(DateTime, nullable=True)
class ClickerAchievement(Base):
    __tablename__='clicker_achievements'
    id=Column(Integer, primary_key=True); user_id=Column(BigInteger, nullable=False, index=True); key=Column(String(50), nullable=False); activated_at=Column(DateTime, default=datetime.utcnow)
class ClickerSetting(Base):
    __tablename__='clicker_settings'
    id=Column(Integer, primary_key=True); key=Column(String(80), unique=True, nullable=False); value=Column(String(255), nullable=False); updated_at=Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
class ClickerSecurityLog(Base):
    __tablename__='clicker_security_logs'
    id=Column(Integer, primary_key=True); user_id=Column(BigInteger, nullable=True, index=True); action=Column(String(80), nullable=False); status=Column(String(30), nullable=False, default='ok'); detail=Column(Text, default=''); created_at=Column(DateTime, default=datetime.utcnow, index=True)
class ClickerGiftCatalog(Base):
    __tablename__='clicker_gift_catalog'
    id=Column(Integer, primary_key=True); key=Column(String(50), unique=True, nullable=False); name=Column(String(120), nullable=False); price=Column(Integer, nullable=False); icon=Column(String(20), default='🎁'); currency=Column(String(10), default='E'); active=Column(Boolean, default=True); created_at=Column(DateTime, default=datetime.utcnow)
    preview_url=Column(String(500), default='')  # PNG/статичная картинка - показывается в каталоге ДО покупки
    media_url=Column(String(500), default='')  # GIF/WebM/MP4 (можно со звуком) - показывается получателю ПОСЛЕ покупки
class ClickerUpgradeCatalog(Base):
    __tablename__='clicker_upgrade_catalog'
    id=Column(Integer, primary_key=True); kind=Column(String(30), unique=True, nullable=False); title=Column(String(120), nullable=False); base_price=Column(Integer, nullable=False); value=Column(Integer, nullable=False); value_decimal=Column(String(16), nullable=True); description=Column(String(255), default=''); active=Column(Boolean, default=True)
class ClickerUpgradeLevel(Base):
    """Настройка КАЖДОГО уровня прокачки отдельно (по просьбе - "настройка по
    уровням, сколько для прокачки на первый уровень и т.д."). Если для
    какого-то уровня нет своей строки здесь - используется старая формула
    (base_price*(level+1), value из каталога), так что уже включённые
    прокачки у игроков не ломаются, если админ ничего не настраивал."""
    __tablename__='clicker_upgrade_levels'
    id=Column(Integer, primary_key=True); kind=Column(String(30), nullable=False, index=True); level=Column(Integer, nullable=False); price=Column(Integer, nullable=False); value=Column(Integer, nullable=False); value_decimal=Column(String(16), nullable=True)
class ClickerTour(Base):
    __tablename__='clicker_tours'
    id=Column(Integer, primary_key=True); city=Column(String(120), nullable=False); title=Column(String(255), nullable=False); venue=Column(String(255), default=''); price=Column(Integer, default=100); capacity=Column(Integer, default=100); status=Column(String(30), default='open'); start_at=Column(DateTime, nullable=True); description=Column(Text, default=''); active=Column(Boolean, default=True); created_at=Column(DateTime, default=datetime.utcnow)
class ClickerTourParticipant(Base):
    __tablename__='clicker_tour_participants'
    id=Column(Integer, primary_key=True); tour_id=Column(Integer, nullable=False, index=True); user_id=Column(BigInteger, nullable=False, index=True); paid_e=Column(Integer, default=0); created_at=Column(DateTime, default=datetime.utcnow)
class ClickerTask(Base):
    __tablename__='clicker_tasks'
    id=Column(Integer, primary_key=True); title=Column(String(255), nullable=False); description=Column(Text, default=''); kind=Column(String(30), nullable=False); target=Column(Integer, default=1); reward_e=Column(Integer, default=0); period=Column(String(20), default='once'); active=Column(Boolean, default=True); created_at=Column(DateTime, default=datetime.utcnow)
class ClickerTaskClaim(Base):
    __tablename__='clicker_task_claims'
    id=Column(Integer, primary_key=True); task_id=Column(Integer, nullable=False, index=True); user_id=Column(BigInteger, nullable=False, index=True); period_key=Column(String(30), nullable=False); claimed_at=Column(DateTime, default=datetime.utcnow)
    __table_args__=(UniqueConstraint('task_id','user_id','period_key',name='uq_clicker_task_claim_once'),)
class ClickerFriend(Base):
    __tablename__='clicker_friends'
    id=Column(Integer, primary_key=True); user_id=Column(BigInteger, nullable=False, index=True); friend_id=Column(BigInteger, nullable=False, index=True); status=Column(String(20), default='accepted'); created_at=Column(DateTime, default=datetime.utcnow)
class ClickerVote(Base):
    """Лайк/дизлайк на аккаунт игрока - value=1 (лайк) или -1 (дизлайк), не
    требует подтверждения, в отличие от заявки в друзья. Один голос на пару
    (voter_id,target_id) - повторный голос просто меняет value."""
    __tablename__='clicker_votes'
    id=Column(Integer, primary_key=True); voter_id=Column(BigInteger, nullable=False, index=True); target_id=Column(BigInteger, nullable=False, index=True); value=Column(Integer, nullable=False, default=0); created_at=Column(DateTime, default=datetime.utcnow)
class ClickerSubscription(Base):
    """Подписка на игрока - односторонняя, без подтверждения (в отличие от
    друзей). subscriber_id следит за target_id."""
    __tablename__='clicker_subscriptions'
    id=Column(Integer, primary_key=True); subscriber_id=Column(BigInteger, nullable=False, index=True); target_id=Column(BigInteger, nullable=False, index=True); created_at=Column(DateTime, default=datetime.utcnow)
# ClickerPrivateMessage убран по просьбе Ивана - личные сообщения между
# игроками/админами через кликер отключены как функция (таблица в базе
# была никогда не задействована ни одним реальным эндпоинтом - это была
# незавершённая заготовка, а не рабочая функция).

Base.metadata.create_all(engine)
# Install composite indexes on both new and existing Clicker databases.
def _ensure_clicker_hot_indexes():
    from sqlalchemy import Index
    taps = ClickerTap.__table__
    outbox = ClickerTapOutbox.__table__
    accounts = ClickerAccount.__table__
    for table, name, columns in (
        (taps, 'ix_clicker_taps_user_created', (taps.c.user_id, taps.c.created_at)),
        (taps, 'ix_clicker_taps_created_user', (taps.c.created_at, taps.c.user_id)),
        (outbox, 'ix_clicker_outbox_user_delivery_id', (outbox.c.user_id, outbox.c.delivered_at, outbox.c.id)),
        (outbox, 'ix_clicker_outbox_delivery_user_id', (outbox.c.delivered_at, outbox.c.user_id, outbox.c.id)),
    ):
        index = next((ix for ix in table.indexes if ix.name == name), None)
        if index is None:
            index = Index(name, *columns)
        index.create(bind=engine, checkfirst=True)
    # The offline worker selects only eligible accounts in oldest-first order.
    name = 'ix_clicker_accounts_auto_due'
    eligible = (accounts.c.auto_per_sec > 0) & accounts.c.banned.is_(False)
    index = next((ix for ix in accounts.indexes if ix.name == name), None)
    if index is None:
        index = Index(name, accounts.c.last_income_at, accounts.c.user_id,
                      postgresql_where=eligible, sqlite_where=eligible)
    index.create(bind=engine, checkfirst=True)

_ensure_clicker_hot_indexes()
from party_android_recovery_barrier import BARRIERS
BARRIERS.create(engine, checkfirst=True)


# Lightweight migration for the shared Clicker chat. Existing databases keep their
# messages; new metadata fields are added when the V11/V12 code is deployed.
def _ensure_clicker_chat_columns():
    from sqlalchemy import inspect as _inspect
    insp = _inspect(engine)
    try:
        cols = {c['name'] for c in insp.get_columns('clicker_chat_messages')}
    except Exception:
        return
    with engine.begin() as conn:
        if 'source' not in cols:
            conn.execute(text("ALTER TABLE clicker_chat_messages ADD COLUMN source VARCHAR(20) DEFAULT 'clicker'"))
        if 'telegram_message_id' not in cols:
            conn.execute(text("ALTER TABLE clicker_chat_messages ADD COLUMN telegram_message_id INTEGER"))
        if 'author_name' not in cols:
            conn.execute(text("ALTER TABLE clicker_chat_messages ADD COLUMN author_name VARCHAR(255)"))
        if 'author_username' not in cols:
            conn.execute(text("ALTER TABLE clicker_chat_messages ADD COLUMN author_username VARCHAR(255)"))
        if 'telegram_chat_id' not in cols:
            conn.execute(text("ALTER TABLE clicker_chat_messages ADD COLUMN telegram_chat_id INTEGER"))
        if 'telegram_main_message_id' not in cols:
            conn.execute(text("ALTER TABLE clicker_chat_messages ADD COLUMN telegram_main_message_id INTEGER"))
        if 'reply_to_id' not in cols:
            conn.execute(text("ALTER TABLE clicker_chat_messages ADD COLUMN reply_to_id INTEGER"))
        if 'reply_to_user_id' not in cols:
            conn.execute(text("ALTER TABLE clicker_chat_messages ADD COLUMN reply_to_user_id INTEGER"))
        if 'reply_to_name' not in cols:
            conn.execute(text("ALTER TABLE clicker_chat_messages ADD COLUMN reply_to_name VARCHAR(255)"))
        if 'attachment_url' not in cols:
            conn.execute(text("ALTER TABLE clicker_chat_messages ADD COLUMN attachment_url VARCHAR(500)"))
_ensure_clicker_chat_columns()

def ensure_columns():
    insp=inspect(engine)
    wanted={
      'clicker_accounts': {'display_name':'TEXT','username':'TEXT','game_tag':'TEXT','tap_fraction':'REAL','banned':'INTEGER','multiplier_expires_at':'DATETIME','auto_taps_total':'BIGINT NOT NULL DEFAULT 0','auto_taps_today':'INTEGER NOT NULL DEFAULT 0'},
      'clicker_gift_purchases': {'recipient_id':'INTEGER','status':'TEXT','currency':'TEXT'},
      'clicker_gift_favorites': {},
      'clicker_gift_catalog': {'currency':'TEXT','preview_url':'TEXT','media_url':'TEXT'},
      'clicker_upgrade_catalog': {'value_decimal':'VARCHAR(16)'},
      'clicker_upgrade_levels': {'value_decimal':'VARCHAR(16)'},
      'clicker_taps': {'tap_count':'INTEGER NOT NULL DEFAULT 1'},
      'clicker_tap_outbox': {'reason':"VARCHAR(30) NOT NULL DEFAULT 'clicker_tap'"},
    }
    with engine.begin() as conn:
        for table, cols in wanted.items():
            if not insp.has_table(table): continue
            existing={c['name'] for c in inspect(engine).get_columns(table)}
            for col, typ in cols.items():
                if col not in existing: conn.execute(text(f'ALTER TABLE {table} ADD COLUMN {col} {typ}'))
ensure_columns()

def ensure_performance_indexes():
    # Hot-path composite indexes: daily tap sums/counts and recent activity
    # all filter by user_id + created_at. Single-column indexes force extra
    # work once clicker_taps grows large.
    statements=(
        'CREATE INDEX IF NOT EXISTS ix_clicker_taps_user_created ON clicker_taps (user_id, created_at)',
        'CREATE INDEX IF NOT EXISTS ix_clicker_taps_created_user ON clicker_taps (created_at, user_id)',
        'CREATE INDEX IF NOT EXISTS ix_clicker_gifts_recipient_created ON clicker_gift_purchases (recipient_id, created_at)',
        'CREATE INDEX IF NOT EXISTS ix_clicker_activity_user_created ON clicker_activity_log (user_id, created_at)',
        'CREATE UNIQUE INDEX IF NOT EXISTS uq_clicker_task_claim_once ON clicker_task_claims (task_id, user_id, period_key)',
    )
    with engine.begin() as conn:
        for stmt in statements:
            try: conn.execute(text(stmt))
            except Exception: log.exception('Could not create performance index: %s', stmt)
ensure_performance_indexes()

UPGRADES=[('click','Сила клика',2300,1,'+1 E за тап'),('energy','Энергия',3200,100,'+100 макс. энергии'),('auto','Автотап',4750,1,'Купите один раз навсегда: 1 автотап/сек без расхода энергии'),('multiplier','Множитель',6000,1,'+1 к множителю на 1 час')]
TASKS=[('tap_100','100 кликов','Сделайте 100 кликов','taps',100,100,'daily'),('earn_1000','1000 E кликами','Заработайте 1000 E кликами','tap_gain',1000,250,'daily')]

def seed():
    db=SessionLocal()
    try:
        # Миграция старой настройки автодобычи: прежний дефолт 2 E/день
        # мешал новой механике 1 E/мин. Меняем только именно старый дефолт,
        # не трогая значение, если администратор уже задавал своё.
        legacy_auto_cap=db.query(ClickerSetting).filter_by(key='daily_e_cap_auto').first()
        if legacy_auto_cap and str(legacy_auto_cap.value).strip()=='2':
            legacy_auto_cap.value='0'
        # Новая базовая прокачка: +1 E/мин на уровень. Меняем только
        # старую встроенную запись (+5 E/сек), если она ещё не настраивалась.
        auto_cat=db.query(ClickerUpgradeCatalog).filter_by(kind='auto').first()
        if auto_cat and int(auto_cat.value or 0)==5 and 'в секунду' in str(auto_cat.description or ''):
            auto_cat.value=1
            auto_cat.description='+1 E в минуту'
        if auto_cat:
            auto_cat.title='Автотап'
            auto_cat.value=1
            auto_cat.value_decimal=None
            auto_cat.description='Одна покупка навсегда: 1 автотап/сек без расхода энергии'
        for k,t,p,v,d in UPGRADES:
            existing_cat=db.query(ClickerUpgradeCatalog).filter_by(kind=k).first()
            if not existing_cat:
                db.add(ClickerUpgradeCatalog(kind=k,title=t,base_price=p,value=v,description=d))
            elif k=='multiplier' and str(existing_cat.description or '').strip() in ('+1 к множителю','+1 к множителю на 1 час'):
                existing_cat.description='+1 к множителю на 1 час'
        for k,t,d,kind,target,re,period in TASKS:
            if not db.query(ClickerTask).filter_by(title=t).first(): db.add(ClickerTask(title=t,description=d,kind=kind,target=target,reward_e=re,period=period))
        defaults={'tap_reward':'1','max_energy':'1000','daily_bonus_base':'1','daily_bonus_cap':'3','auto_enabled':'true','energy_regen_seconds':'60','daily_e_cap_tap':'4','daily_e_cap_auto':'0','daily_auto_taps_limit':'1000','transfer_commission_percent':'30'}
        # То же самое правило для всех настроек ниже: create-if-missing,
        # НИКОГДА не перезаписываем то, что уже стоит в базе (даже если
        # значение по умолчанию в коде поменялось в новом обновлении) - раз
        # админ (или сам игрок своими действиями) что-то туда записал, это
        # его данные, а не то, что можно тихо откатить обновлением кода.
        for k,v in defaults.items():
            if not db.query(ClickerSetting).filter_by(key=k).first(): db.add(ClickerSetting(key=k,value=v))
        db.commit()
    finally: db.close()
seed()

def j(data,status=200): return web.json_response(data,status=status)
def setting(db,k,d):
    # БАГ, который это чинит: каждый вызов setting() раньше делал отдельный
    # SQL-запрос, даже если та же самая настройка уже читалась секунду
    # назад. На локальном SQLite (доли миллисекунды на запрос) это было
    # незаметно, но после переезда на сетевой PostgreSQL каждое такое
    # обращение стало стоить реальное время (round-trip по сети).
    #
    # ВАЖНОЕ УТОЧНЕНИЕ №2: первая версия кэша хранила его в db.info - то
    # есть кэш жил только в пределах ОДНОГО запроса/тапа. Каждый НОВЫЙ тап
    # создаёт новую сессию (SessionLocal()) - значит кэш каждый раз
    # создавался заново, и bulk-запрос всех настроек происходил на КАЖДЫЙ
    # тап заново, просто один раз внутри него вместо многих. Реальный
    # замер подтвердил: "SELECT clicker_settings..." (весь список разом)
    # всё равно появлялся в списке запросов каждого следующего тапа.
    # Теперь кэш - на уровне модуля (переживает между запросами, как и
    # get_setting() в database.py для бота), с коротким TTL - админ,
    # поменявший настройку, увидит эффект в течение 30 секунд, а не сразу
    # на следующем тапе кого угодно - разумный компромисс, раз изменения
    # настроек происходят на порядки реже, чем тапы.
    now = time.monotonic()
    if now - _clicker_settings_cache['fetched_at'] > 30:
        _clicker_settings_cache['data'] = {row.key: row.value for row in db.query(ClickerSetting).all()}
        _clicker_settings_cache['fetched_at'] = now
    cache = _clicker_settings_cache['data']
    return cache[k] if k in cache else str(d)

_clicker_settings_cache = {'data': {}, 'fetched_at': 0.0}

def setting_float(db,k,d):
    """Как setting(), но безопасно парсит дробные числа - если админ ввёл
    0,1 через запятую (обычная русская запись), а не 0.1 через точку,
    Python float() иначе просто упадёт с ошибкой на КАЖДОМ тапе/запросе
    состояния у ВСЕХ игроков сразу."""
    raw=setting(db,k,d)
    try:
        return float(raw)
    except (TypeError,ValueError):
        try:
            return float(str(raw).replace(',', '.'))
        except (TypeError,ValueError):
            return float(d)
def configured_tap_reward(db):
    """Global reward per tap in hundredths of E (0.01 .. 1000 E).

    This setting is independent from a player's purchased click upgrades.
    """
    # Read the committed value directly: different web workers may otherwise
    # continue using a 30-second stale process-local settings cache.
    row=db.query(ClickerSetting).filter_by(key='tap_reward').first()
    raw=row.value if row else '1'
    try:
        value=Decimal(str(raw).strip().replace(',', '.'))
        if not value.is_finite() or value < Decimal('0.01') or value > Decimal('1000'):
            raise ValueError("Награда за тап должна быть от 0,01 до 1000 Е")
        if value != value.quantize(Decimal('0.01')):
            raise ValueError("Награда за тап поддерживает максимум два знака после запятой")
        return float(value)
    except (InvalidOperation, TypeError):
        raise ValueError("Некорректная награда за тап")


def upgrade_effect(db, kind, catalog_value, decimal_override=None):
    """Effect configured by admin; only click bonus uses decimal E/tap."""
    value=decimal_override if kind=='click' and decimal_override is not None else catalog_value
    try:
        amount=Decimal(str(value).strip().replace(',', '.'))
        if not amount.is_finite() or amount<=0:
            raise ValueError()
        if kind=='click':
            if amount>Decimal('1000') or amount!=amount.quantize(Decimal('0.01')):
                raise ValueError()
            return float(amount)
        if amount!=amount.to_integral_value() or amount>Decimal('10000000'):
            raise ValueError()
        return int(amount)
    except (ValueError,InvalidOperation,TypeError):
        raise ValueError('Эффект клика: 0,01–1000 Е до сотых; остальные улучшения: целое число')


def click_catalog_inherits_base(catalog):
    """Legacy untouched +1 click entry was a placeholder, not an admin choice.

    Once an admin explicitly saves an effect, value_decimal is populated (even
    for +1) and it ALWAYS wins. This avoids hidden +1 when tap base is 0.5.
    """
    return (catalog.kind=='click' and catalog.value_decimal is None and
            int(catalog.value or 0)==1 and
            str(catalog.description or '').strip()=='+1 E за тап')


def catalog_upgrade_effect(db,catalog):
    if click_catalog_inherits_base(catalog):
        return configured_tap_reward(db)
    return upgrade_effect(db,catalog.kind,catalog.value,catalog.value_decimal)


def purchased_upgrade_effect(db, user_id, kind, levels=None):
    """Sum the CURRENT configured effects for each purchased level exactly once."""
    if levels is None:
        owned=db.query(ClickerUpgrade).filter_by(user_id=user_id,kind=kind).first()
        levels=max(0,int(owned.level or 0)) if owned else 0
    if levels<=0:
        return 0.0 if kind=='click' else 0
    if kind=='auto':
        # The permanent auto-tapper is a yes/no entitlement. Legacy level-2+
        # accounts keep the feature but it runs only one tap/second.
        return 1
    catalog=db.query(ClickerUpgradeCatalog).filter_by(kind=kind).first()
    if catalog is None:
        return levels*configured_tap_reward(db) if kind=='click' else levels
    overrides=db.query(ClickerUpgradeLevel).filter(
        ClickerUpgradeLevel.kind==kind,
        ClickerUpgradeLevel.level<=levels).all()
    base=catalog_upgrade_effect(db,catalog)
    if kind=='click':
        base_cents=int(Decimal(str(base))*100)
        total=levels*base_cents
        for level in overrides:
            extra=int(Decimal(str(upgrade_effect(
                db,kind,level.value,level.value_decimal)))*100)
            total+=extra-base_cents
        return total/100
    return levels*base+sum(
        upgrade_effect(db,kind,x.value,x.value_decimal)-base
        for x in overrides)


def effective_tap_reward(db, account_row, multiplier=1):
    """Base E/tap + admin-configured level bonuses, never +1 per level."""
    owned=db.query(ClickerUpgrade).filter_by(
        user_id=account_row.user_id,kind='click').first()
    if owned and int(owned.level or 0)>0:
        bonus=purchased_upgrade_effect(db,account_row.user_id,'click',int(owned.level))
    else:
        # Keep legacy direct click-power grants when no purchased levels exist.
        bonus=max(0.0,float(account_row.click_power or 1)-1.0)
    return round((configured_tap_reward(db)+bonus)*max(1,int(multiplier)),2)


def daily_cap_setting(db,k,d):
    """Дневной лимит E: 0 (или пусто) в настройке = БЕЗ ЛИМИТА, а не "лимит
    равен нулю" - иначе админ, пытаясь снять ограничение через 0, на самом
    деле полностью блокировал бы заработок (постоянная жалоба "выставляю -
    один хрен лимит")."""
    raw=setting(db,k,d)
    try:
        val=int(raw)
    except (TypeError,ValueError):
        val=int(d)
    return val if val>0 else 10**9
def _bot_admin_ids(db):
    # БАГ, который это чинит: dynamic_admin_ids - настройка ОБЩАЯ с самим
    # ботом (тот же ключ, что читает utils.is_admin() в handlers.py) -
    # значит она обязана читаться из базы БОТА, а не локальной базы
    # кликера. is_admin() вызывается здесь буквально на каждую админ-
    # проверку по всему файлу, поэтому кэшируем на короткое время - той же
    # логикой, что уже применена для самого бота в utils.py.
    now = time.monotonic()
    if now - _bot_admin_ids_cache['fetched_at'] > 60:
        session = _bot_db()
        try:
            ids=set(ROOT_ADMINS)
            row=session.query(Settings).filter_by(key='dynamic_admin_ids').first()
            if row and row.value:
                ids.update(int(x.strip()) for x in str(row.value).split(',') if x.strip().lstrip('-').isdigit())
            _bot_admin_ids_cache['ids'] = ids
            _bot_admin_ids_cache['fetched_at'] = now
        finally:
            session.close()
    return _bot_admin_ids_cache['ids']

_bot_admin_ids_cache = {'ids': set(ROOT_ADMINS), 'fetched_at': 0.0}

def is_super_admin(db,uid): return uid in ROOT_ADMINS
def is_admin(db,uid): return uid in _bot_admin_ids(db)

def hidden_staff_ids(db):
    """IDs that must stay out of public Clicker lists/ratings.
    Admins/moderators remain manageable from the admin panel, but are not
    visible to ordinary players.
    """
    ids=set(_bot_admin_ids(db))
    try:
        session=_bot_db()
        try:
            ids.update(int(x.user_id) for x in session.query(SalariedAdmin.user_id).all())
        finally:
            session.close()
    except Exception:
        pass
    return ids

ADMIN_PERMS={'users','achievements','payments','security','settings','tours'}
def _admin_roles(db):
    # clicker_admin_roles - своя, чисто клиkерная настройка (роли модераторов
    # ВНУТРИ кликера, не связана с ботом напрямую) - но исторически хранится
    # в общей таблице Settings бота вместе с dynamic_admin_ids, поэтому тоже
    # читаем оттуда же, через базу бота, с тем же кэшем.
    now = time.monotonic()
    if now - _admin_roles_cache['fetched_at'] > 60:
        session = _bot_db()
        try:
            row=session.query(Settings).filter_by(key='clicker_admin_roles').first()
            try:_admin_roles_cache['roles'] = json.loads(row.value) if row and row.value else {}
            except Exception:_admin_roles_cache['roles'] = {}
            _admin_roles_cache['fetched_at'] = now
        finally:
            session.close()
    return _admin_roles_cache['roles']

_admin_roles_cache = {'roles': {}, 'fetched_at': 0.0}

def _save_admin_roles(db,roles):
    session = _bot_db()
    try:
        row=session.query(Settings).filter_by(key='clicker_admin_roles').first();val=json.dumps(roles)
        if row:row.value=val
        else:session.add(Settings(key='clicker_admin_roles',value=val))
        session.commit()
    finally:
        session.close()
    _admin_roles_cache['fetched_at'] = 0.0  # сбрасываем кэш - следующий read увидит новые роли сразу
def get_role_info(db,uid):
    """Возвращает (роль, набор_прав). 'super' - из ROOT_ADMINS (.env), всегда
    полный доступ. 'admin' - полный доступ ко всем разделам панели.
    'moderator' - доступ только к разделам из perms (см. ADMIN_PERMS).

    БАГ, который это чинит: раньше человек, добавленный через бота в
    dynamic_admin_ids, но без явной записи в clicker_admin_roles, считался
    ПОЛНЫМ админом "для обратной совместимости" - то есть любой модератор,
    добавленный через бота и ни разу не настроенный тут через
    /api/admin/users (роль + права), автоматически получал доступ вообще
    ко всем разделам панели, включая Достижения, Финансы, Security и т.д.,
    хотя никто ему такие права явно не давал. Теперь такой человек по
    умолчанию - модератор БЕЗ единого права: попадает в панель (видит
    только пустую главную), но ничего не видит и не может, пока
    супер-админ явно не включит нужные разделы через /api/admin/users."""
    if uid in ROOT_ADMINS:return 'super',set(ADMIN_PERMS)
    # A saved local role is not an authorization grant on its own.
    # Revoking Telegram admin membership must revoke every Clicker permission.
    if uid not in _bot_admin_ids(db):return None,set()
    roles=_admin_roles(db);entry=roles.get(str(uid))
    if entry:
        role=entry.get('role','moderator')
        if role=='admin':return 'admin',set(ADMIN_PERMS)
        return 'moderator',set(entry.get('perms') or [])
    if uid in _bot_admin_ids(db):return 'moderator',set()
    return None,set()
def has_perm(db,uid,perm):
    role,perms=get_role_info(db,uid)
    return role is not None and perm in perms
def log_action(db,uid,action,status='ok',detail=''): db.add(ClickerSecurityLog(user_id=uid,action=action,status=status,detail=str(detail)[:2000]))

def valid_init(s):
    if not s or not BOT_TOKEN or len(s) > 16384: return None
    try:
        pairs = urllib.parse.parse_qsl(s, keep_blank_values=True)
        if len(pairs) > 64 or len({key for key, _ in pairs}) != len(pairs):
            return None
        d = dict(pairs)
        received = d.pop('hash', None)
        if not received or len(received) != 64: return None
        check = '\n'.join(f'{k}={d[k]}' for k in sorted(d))
        secret = hmac.new(b'WebAppData', BOT_TOKEN.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, received): return None
        age = int(time.time()) - int(d.get('auth_date', '0'))
        if not -300 <= age <= 86400: return None
        u = json.loads(d.get('user', '{}'))
        if not isinstance(u, dict) or type(u.get('id')) is not int or u['id'] <= 0:
            return None
        return u
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None

def _session_token(uid, issued=None):
    issued=int(issued or time.time())
    payload=f'{int(uid)}:{issued}'
    secret=hmac.new(BOT_TOKEN.encode(), b'SCM_CLICKER_SESSION', hashlib.sha256).digest()
    sig=hmac.new(secret, payload.encode(), hashlib.sha256).hexdigest()
    return f'{payload}:{sig}'

def _session_user(req):
    raw=req.cookies.get(SESSION_COOKIE,'')
    if not raw:
        authz=req.headers.get('Authorization','')
        if authz.lower().startswith('bearer '): raw=authz[7:].strip()
    try:
        uid_s,issued_s,sig=raw.split(':',2); uid=int(uid_s); issued=int(issued_s)
        if uid<=0 or issued<=0 or not -300 <= time.time()-issued <= SESSION_TTL or not BOT_TOKEN:return None
        expected=_session_token(uid,issued).rsplit(':',1)[1]
        if not hmac.compare_digest(sig,expected):return None
        return uid
    except Exception:
        return None

async def client_error(req):
    try:
        d=await req.json()
    except Exception:
        d={}
    # Cross-origin JS without CORS intentionally has no stack or line number.
    # Preserve a warning for diagnostics, not a false-positive runtime error.
    level=log.warning if d.get('kind')=='opaque-script' else log.error
    level('CLICKER_CLIENT_ERROR kind=%s message=%s stack=%s ua=%s',
          str(d.get('kind',''))[:40],str(d.get('message',''))[:500],
          str(d.get('stack',''))[:1500],str(d.get('ua',''))[:300])
    return j({'ok':True})

async def auth_session(req):
    from game_profile_access import require_primary_game_profile
    u=valid_init(req.headers.get('X-Telegram-Init-Data',''))
    if not u:
        uid=_session_user(req)
        if uid:
            require_primary_game_profile(uid)
            return j({'ok':True,'user_id':uid,'from':'session'})
        raise web.HTTPUnauthorized(text=json.dumps({'error':'Telegram authorization required'}),content_type='application/json')
    uid=int(u['id'])
    require_primary_game_profile(uid)
    resp=j({'ok':True,'user_id':uid,'from':'telegram'})
    resp.set_cookie(SESSION_COOKIE,_session_token(uid),max_age=SESSION_TTL,httponly=True,secure=True,samesite='None',path='/')
    return resp

def auth(req):
    from game_profile_access import require_primary_game_profile
    u=valid_init(req.headers.get('X-Telegram-Init-Data',''))
    if u:
        uid=int(u['id'])
    else:
        uid=_session_user(req)
        if not uid:
            raise web.HTTPUnauthorized(text=json.dumps({'error':'Telegram authorization required'}),content_type='application/json')
        u={'id':uid}
    # Prevent playing through already-open WebViews and direct API calls.
    # Web administration remains available to authorized staff regardless of
    # the nickname profile selected in SCM Bot.
    if not str(getattr(req,'path','/api/me')).startswith('/api/admin/'):
        require_primary_game_profile(uid)
    else:
        from game_profile_access import require_unblocked_game_account
        require_unblocked_game_account(uid)
    return uid,u

def _bot_db():
    """Открывает отдельное подключение именно к базе БОТА (PostgreSQL), а не
    к локальной базе кликера. Нужно для операций с общим балансом "Е"
    (таблица PlusPoint) и настройками бота - они должны попадать в ту же
    базу, что видит сам бот, даже когда весь остальной кликер работает на
    своей отдельной (локальной, быстрой) базе. Каждый вызов ниже без
    явно переданной bot_db - короткое самостоятельное подключение, которое
    сразу закрывается: эти функции, в отличие от тапов, вызываются
    относительно нечасто (см. refresh_external_balance - основной путь
    вообще не трогает PlusPoint при каждом действии), так что цена такого
    похода по сети оправдана."""
    return BotSessionLocal()

def core_chat_id(bot_db=None):
    # Единый источник истины для E-баллов — настройки основного SCM Party Bot.
    # В V6 кликер читал собственную таблицу clicker_settings, поэтому мог
    # писать PlusPoint в другой chat_id и профиль бота видел другой баланс.
    own_session = bot_db is None
    session = bot_db or _bot_db()
    try:
        # Fetch both wallet settings in one DB round-trip. Preserve priority:
        # plus_points_chat_id first, welcome_chat_id as the fallback.
        rows = session.query(Settings).filter(
            Settings.key.in_(('plus_points_chat_id', 'welcome_chat_id'))
        ).all()
        values = {item.key: item.value for item in rows}
        for key in ('plus_points_chat_id', 'welcome_chat_id'):
            raw = values.get(key)
            if raw and str(raw).strip().lstrip('-').isdigit():
                return int(raw)
        return int(os.getenv('REQUIRED_CHAT_ID','0') or 0)
    finally:
        if own_session: session.close()

def core_balance(bot_db,uid):
    # ПРИМЕЧАНИЕ: первый параметр исторически назывался "db" - его больше
    # НЕ используют для запроса (раньше это была та же сессия, что и у
    # остального кликера; теперь PlusPoint живёт в отдельной базе бота).
    # Сигнатура сохранена, чтобы не трогать 25+ мест вызова по всему файлу.
    session = _bot_db()
    try:
        cid=core_chat_id(session)
        q=session.query(PlusPoint).filter(PlusPoint.receiver_id==uid)
        if cid: q=q.filter(PlusPoint.chat_id==cid)
        return max(0,sum(int(x.amount or 0) for x in q.all()))
    finally:
        session.close()

def core_delta(db,uid,amount,giver=None,reason='clicker',bot_db=None):
    """bot_db: явно передать открытую сессию к базе БОТА, если эта
    конкретная операция должна закоммититься вместе с ДРУГИМ core_delta
    атомарно (например перевод баллов - списание у одного и зачисление
    другому обязаны либо оба пройти, либо ни один). Без bot_db - каждый
    вызов открывает, коммитит и закрывает своё собственное подключение
    (безопасно для одиночных начислений, но НЕ атомарно при нескольких
    подряд идущих вызовах - для таких мест передавайте общую bot_db)."""
    if not amount:return
    own_session = bot_db is None
    session = bot_db or _bot_db()
    try:
        from models import BotUserBlock
        from party_android_recovery_barrier import guard_writes
        guard_writes(session.connection(), int(uid))
        if session.get_bind().dialect.name == "postgresql":
            session.execute(__import__("sqlalchemy").text("SELECT pg_advisory_xact_lock(:uid)"), {"uid": int(uid)})
        elif session.get_bind().dialect.name == "sqlite":
            if not session.connection().connection.driver_connection.in_transaction:
                session.execute(text("BEGIN IMMEDIATE"))
        blocked = session.query(BotUserBlock.admin_id).filter_by(user_id=int(uid)).first()
        pending = session.query(Settings.id).filter_by(key=f"manual_sanction_pending:{uid}").first()
        if pending or (blocked and blocked[0] > 0):
            raise ValueError("Аккаунт SCM заблокирован: операции с Е недоступны")
        session.add(PlusPoint(chat_id=core_chat_id(session),giver_id=int(giver or uid),receiver_id=uid,amount=int(amount),reason=reason))
        if own_session: session.commit()
    finally:
        if own_session: session.close()

# ===== ЛОКАЛЬНЫЙ БАЛАНС + ПЕРИОДИЧЕСКАЯ СИНХРОНИЗАЦИЯ С БОТОМ =====
# ПРОБЛЕМА: раньше на КАЖДЫЙ тап ходили в PlusPoint (таблица бота, теперь
# на отдельном сетевом PostgreSQL) - и через core_delta() (запись), и через
# core_balance() (чтение, причём ПЕРЕСЧИТЫВАЯ ВСЮ ИСТОРИЮ заново каждый
# раз - запрос, который растёт и дорожает с каждым днём игры). При ~90 мс
# на один сетевой запрос это и давало те самые 3-4 секунды на 5 тапов.
#
# РЕШЕНИЕ (по предложению Ивана): баллы от тапов копятся МГНОВЕННО и
# ЛОКАЛЬНО (в самой БД кликера, без обращения к боту вообще), а в общий
# счёт бота уходят одним запросом, когда накопится заметная сумма - не на
# каждый тап. Внешние изменения баланса (перевод от другого игрока, ручной
# подарок "+Е" в группе) подтягиваются ДЁШЕВО - проверяем только то, что
# появилось С МОМЕНТА последней сверки, а не всю историю заново. По
# просьбе Ивана - перевод в общий счёт бота НЕ автоматический по порогу, а
# только сразу отражаются в общем E-балансе SCM Party Bot.

def refresh_external_balance(db, a):
    """Дешёвая проверка - что нового прилетело в общий счёт бота СНАРУЖИ
    (перевод от другого игрока, ручной подарок в группе) с момента
    последней сверки. НЕ пересчитывает всю историю - только то, что
    добавилось с last_synced_at, поэтому запрос остаётся быстрым и
    одинаково дешёвым независимо от того, сколько игрок играет.

    ПРИМЕЧАНИЕ: параметр db (локальная база кликера) здесь больше не
    используется для запроса самого баланса - PlusPoint живёт в отдельной
    базе бота, открываем под неё своё подключение."""
    # Fix the end of the window before any remote query. Otherwise a transfer
    # committed between SELECT and the later utcnow() can be skipped forever.
    watermark = datetime.utcnow()
    if a.last_synced_at is None:
        # Совсем новый аккаунт - разово вычисляем полный баланс из истории
        # (иначе не увидели бы баллы, начисленные ДО того, как человек
        # вообще открыл кликер - например ручные подарки в группе раньше).
        a.e_balance = core_balance(None, a.user_id)
        a.last_synced_at = watermark
        return
    session = _bot_db()
    try:
        cid = core_chat_id(session)
        q = session.query(func.coalesce(func.sum(PlusPoint.amount), 0)).filter(
            PlusPoint.receiver_id == a.user_id,
            PlusPoint.created_at > a.last_synced_at,
            PlusPoint.created_at <= watermark,
            PlusPoint.reason.notin_((
                'clicker_tap', 'clicker_auto_credit',
                'clicker_bonus_credit', 'clicker_task_credit',
            )),  # локальные начисления не учитываются второй раз
        )
        if cid: q = q.filter(PlusPoint.chat_id == cid)
        external_delta = q.scalar() or 0
    finally:
        session.close()
    if external_delta:
        a.e_balance = max(0, a.e_balance + int(external_delta))
    a.last_synced_at = watermark

def profile(db,uid):
    # БАГ, который это чинит: Participant (имя, ник, роль в боте) - таблица
    # БОТА, а не кликера - вызывается на каждый тап через account(), значит
    # обязана идти в отдельную сетевую базу на КАЖДОЕ действие, если не
    # кэшировать. Имя/роль игрока меняются очень редко - кэшируем на
    # короткое время. session.expunge() "отвязывает" объект от закрытой
    # сессии, но оставляет уже загруженные поля читаемыми - весь код по
    # файлу только ЧИТАЕТ profile(), не пишет обратно, так что это безопасно.
    now = time.monotonic()
    with _profile_cache_lock:
        cached = _profile_cache.get(uid)
        if cached and now - cached[1] < _PROFILE_CACHE_TTL:
            _profile_cache.move_to_end(uid)
            return cached[0]
        _profile_cache.pop(uid, None)
    session = _bot_db()
    try:
        p = session.query(Participant).filter_by(user_id=uid).first()
        if p is not None:
            session.expunge(p)
        with _profile_cache_lock:
            _profile_cache[uid] = (p, now)
            _profile_cache.move_to_end(uid)
            while len(_profile_cache) > _PROFILE_CACHE_MAX:
                _profile_cache.popitem(last=False)
        return p
    finally:
        session.close()

from collections import OrderedDict
from threading import Lock as _ProfileCacheLock
_profile_cache = OrderedDict()  # user_id -> (Participant | None, fetched_at)
_profile_cache_lock = _ProfileCacheLock()
_PROFILE_CACHE_MAX = 2048
_PROFILE_CACHE_TTL = 60  # секунд

def account(db,uid,user=None):
    a=db.query(ClickerAccount).filter_by(user_id=uid).first()
    p=profile(db,uid)
    if not a:
        # refresh_external_balance below initializes the authoritative wallet
        # once. Reading it here too duplicated the cold-start BOT DB scan.
        maxe=int(setting(db,'max_energy',1000)); a=ClickerAccount(user_id=uid,e_balance=0,max_energy=maxe,energy=maxe,click_power=1.0)
        db.add(a)
        try:
            db.flush()
        except IntegrityError:
            # БАГ, который это чинит: при переносе обработчиков в отдельные
            # потоки (см. _offload выше) стало возможно, что НЕСКОЛЬКО
            # запросов одновременно проверяют "есть ли аккаунт у этого
            # user_id?" ДО того, как кто-то из них успел его создать -
            # раньше, пока всё было последовательным на одном потоке, такая
            # гонка была физически невозможна. Итог был бы: у нового
            # пользователя первый же тап (или любое другое действие) падает
            # с IntegrityError, если ровно в этот момент кто-то ещё впервые
            # взаимодействует с кликером. Проверено нагрузочным тестом - без
            # этой правки ошибка воспроизводится стабильно под нагрузкой.
            # Проигравший поток просто откатывает свою неудачную вставку и
            # читает запись, которую уже успел создать другой поток.
            db.rollback()
            a=db.query(ClickerAccount).filter_by(user_id=uid).first()
    if user:
        # БАГ, который это чинит: раньше эти три поля переприсваивались НА
        # КАЖДЫЙ вызов account() (в том числе при простом чтении профиля
        # через GET /api/me), даже когда значения не менялись - SQLAlchemy
        # всё равно помечает объект "грязным" и на commit() шлёт настоящий
        # UPDATE в SQLite. При активном опросе /api/me фронтендом это
        # означало постоянную лишнюю конкуренцию за единственный "писатель"
        # SQLite - даже чтение профиля незаметно писало в базу. Теперь
        # присваиваем, только если значение реально отличается.
        new_display_name = (p.game_nickname if p and p.game_nickname else (p.name if p else user.get('first_name','Игрок')))
        new_username = (p.username if p else user.get('username','')) or ''
        new_game_tag = (p.game_tag if p else '') or f'SCM#{uid%10000:04d}'
        if a.display_name != new_display_name: a.display_name = new_display_name
        if a.username != new_username: a.username = new_username
        if a.game_tag != new_game_tag: a.game_tag = new_game_tag
    # БАГ, который это чинит: раньше здесь на КАЖДЫЙ вызов account()
    # (то есть буквально на каждое открытие профиля, каждый тап) полностью
    # пересчитывался баланс через core_balance() - суммируя ВСЮ историю
    # начислений заново, запросом к отдельному сетевому PostgreSQL. Теперь
    # локальный баланс поддерживается инкрементально (см. click() и
    # sync_pending_to_core), а сюда - только дешёвая проверка "не прилетело
    # ли что-то новое ИЗВНЕ" (перевод, ручной подарок в группе).
    refresh_external_balance(db, a)
    return a

def banned_error(a):
    """Единая проверка бана для всех действий, где игрок что-то делает
    (тап, чат, подарки, переводы) - используется вместе с account(). Чтение
    (GET /api/me и т.п.) для забаненных НЕ блокируем - иначе игрок даже не
    поймёт, что произошло, просто увидит "всё сломалось"."""
    if getattr(a,'banned',False):
        return j({'error':'Ваш аккаунт заблокирован администратором в SCM Clicker'},403)
    return None

def auto_daily_limit(db):
    """Daily cap on count, not on E. Reset at midnight UTC for all players."""
    try:
        val=int(setting(db,'daily_auto_taps_limit',1000))
    except (ValueError,TypeError):
        val=1000
    return max(1,min(100000,val))


def auto_tap_rate(db,a):
    # Grant once to all who already purchased, even at legacy multi-level.
    row=db.query(ClickerUpgrade).filter_by(user_id=a.user_id,kind='auto').first()
    return int(bool((row and (row.level or 0)>0) or (a.auto_per_sec or 0)>0))


def regen(db,a):
    now=datetime.utcnow()
    if getattr(a,'banned',False):
        a.last_energy_at=now; a.last_income_at=now
        return
    interval=max(1,int(setting(db,'energy_regen_seconds',60)))
    last=min(now,a.last_energy_at or now)
    start=min(now,a.last_income_at or now)
    rate=auto_tap_rate(db,a)
    if rate>0 and setting(db,'auto_enabled','true')!='false':
        from auto_tap import settle
        from roulette_features import clicker_boost_periods
        periods=clicker_boost_periods(a.user_id,start,now)
        result=settle(start=start,end=now,energy=a.energy,maximum=a.max_energy,
            energy_at=last,interval=interval,rate=rate,
            base_reward=effective_tap_reward(db,a,1),multiplier=max(1,int(a.multiplier or 1)),
            multiplier_until=a.multiplier_expires_at,boosts=periods,
            cap=daily_cap_setting(db,'daily_e_cap_auto',0),
            earned_date=a.auto_earned_date,earned_today=a.auto_earned_today,
            tap_limit=auto_daily_limit(db),taps_today=a.auto_taps_today)
        a.energy=result['energy']; a.last_energy_at=result['energy_at']
        a.last_income_at=result['settled_at']
        a.auto_earned_date=result['earned_date']; a.auto_earned_today=result['earned_today']
        a.auto_taps_today=result['taps_today']
        a.auto_taps_total=int(a.auto_taps_total or 0)+result['taps']
        gain=result['gain']
        if gain>0:
            accumulated=round(float(a.tap_fraction or 0)+gain,2)
            credited=int(accumulated+1e-9)
            a.tap_fraction=round(accumulated-credited,2)
            a.e_balance=int(a.e_balance or 0)+credited
            a.lifetime_clicker_earned=int(a.lifetime_clicker_earned or 0)+credited
            a.xp=float(a.xp or 0)+gain
            level_up(a)
            if credited:
                db.add(ClickerTapOutbox(user_id=a.user_id,event_key=uuid.uuid4().hex,
                                       amount=credited,reason='clicker_auto_credit'))
            _LEADERBOARD_CACHE.clear()
        return
    # No automatic taps while disabled; no back-pay on a later purchase.
    a.last_income_at=now
    seconds=max(0,int((now-last).total_seconds()))
    if a.energy>=a.max_energy:
        a.last_energy_at=now
    elif seconds>=interval:
        ticks=seconds//interval
        a.energy=min(a.max_energy,a.energy+ticks)
        a.last_energy_at=now if a.energy>=a.max_energy else last+timedelta(seconds=ticks*interval)
    elif a.last_energy_at is None:
        a.last_energy_at=now


def passive_timing(a, interval):
    """Remaining time comes from persisted clocks, never from opening the UI."""
    import math
    now=datetime.utcnow()
    elapsed=max(0.0,(now-(a.last_energy_at or now)).total_seconds())
    return {
        'energy_seconds_to_next':0 if a.energy>=a.max_energy else
            max(0,math.ceil(interval-elapsed)),
        'auto_cycle_progress':max(0.0,(now-(a.last_income_at or now)).total_seconds()) % 1,
    }


def level_up(a):
    while a.xp>=a.level*5000:a.xp-=a.level*5000;a.level+=1

def current_tap_reward(db, account_row):
    """Use the same timed roulette bonus for state refreshes and tap credits."""
    reward = effective_tap_reward(db, account_row, active_clicker_multiplier(db, account_row))
    try:
        from roulette_features import active_clicker_bonus_multiplier
        reward *= active_clicker_bonus_multiplier(account_row.user_id)
    except Exception:
        log.exception("Roulette tap boost unavailable; falling back to normal earnings")
    return round(reward, 2)


def active_clicker_multiplier(db, a):
    """Возвращает временный множитель кликов. Каждая покупка действует 1 час.
    При окончании срока временный множитель автоматически сбрасывается до x1.
    """
    now = datetime.utcnow()
    expires = a.multiplier_expires_at
    if not expires:
        return max(1, int(a.multiplier or 1))
    if expires <= now:
        if (a.multiplier or 1) != 1:
            a.multiplier = 1
        a.multiplier_expires_at = None
        return 1
    return max(1, int(a.multiplier or 1))

def payload(db,uid,user=None):
    a=account(db,uid,user);regen(db,a);p=profile(db,uid)
    # Older auto-tap settlements could leave enough XP for a level without
    # advancing it. Repair that state on the next profile refresh.
    if not a.banned:
        level_up(a)
    db.commit()
    online=db.query(func.count(func.distinct(ClickerTap.user_id))).filter(ClickerTap.created_at>=datetime.utcnow()-timedelta(minutes=5)).scalar() or 0
    regen_interval=max(1,int(setting(db,'energy_regen_seconds',60)))
    auto_enabled=setting(db,'auto_enabled','true')!='false'
    vip_multiplier=1  # VIP-система убрана по просьбе Ивана - см. историю правок
    click_multiplier=active_clicker_multiplier(db, a)
    today_start=datetime.utcnow().replace(hour=0,minute=0,second=0,microsecond=0)
    earned_today=float(db.query(func.coalesce(func.sum(ClickerTap.gain),0)).filter(ClickerTap.user_id==uid,ClickerTap.created_at>=today_start).scalar() or 0)
    # Сколько E игрок реально заработал именно внутри Clicker (тапы + автодобыча).
    # Это отдельная статистика профиля и НЕ XP: раньше карточка "Заработано"
    # показывала a.xp и ошибочно подписывала его как E.
    earned_total=game_earned(a)
    daily_cap=daily_cap_setting(db,'daily_e_cap_tap',4)
    real_tap_reward=current_tap_reward(db,a)*vip_multiplier
    available_tap_reward=round(max(0,min(real_tap_reward,daily_cap-earned_today)),2)
    bot_role=(p.role.value if p and getattr(p,'role',None) else 'pending')
    admin_role,admin_perms_set=get_role_info(db,uid)
    admin=admin_role is not None
    # Профиль Clicker отображает тот же профиль, что и SCM Party Bot.
    # Технические права администратора не подменяют пользовательский статус
    # участника (например, ADMIN не должен превращать 'Ожидает выбора роли'
    # в 'ADMIN').
    role_labels={'pending':'','donat':'💳 Донатер','ruby':'💎 Спонсор','guest':'🎲 Приглашенный гость'}
    role_status = role_labels.get(bot_role, bot_role.upper())
    second = profile(db, -uid)
    # БАГ, который это чинит: тот же самый запрос выполнялся ДВАЖДЫ подряд
    # для одного и того же значения - на локальном SQLite разница была
    # незаметна, но на сетевой PostgreSQL (после переезда на bothost)
    # каждый лишний запрос - это отдельный round-trip по сети.
    bot_session = _bot_db()
    try:
        active_profile_setting = bot_session.query(Settings).filter_by(key=f'active_profile_{uid}').first()
        active_profile_value = active_profile_setting.value if active_profile_setting else None
    finally:
        bot_session.close()
    active_slot = '2' if second and active_profile_value == '2' else '1'
    # Профильная статистика (тапы всего, друзья, место в рейтинге,
    # достижения) - для карточек в стиле "Тапов / Заработано / Друзей /
    # Рейтинг" на странице профиля.
    total_taps=(db.query(func.coalesce(func.sum(ClickerTap.tap_count),0)).filter_by(user_id=uid).scalar() or 0)+int(a.auto_taps_total or 0)
    # Public ranking excludes staff before calculating positions.
    earned=func.coalesce(ClickerAccount.lifetime_clicker_earned,0)+func.coalesce(ClickerAccount.tap_fraction,0)
    ranked=db.query(ClickerAccount.user_id,func.row_number().over(
        order_by=(earned.desc(),ClickerAccount.user_id.asc())).label('rn')
        ).filter(ClickerAccount.banned.is_(False), ClickerAccount.user_id.notin_(hidden_staff_ids(db))).subquery()
    rank=int(db.query(ranked.c.rn).filter(ranked.c.user_id==uid).scalar() or 0)
    # Тот же класс бага, что и с active_slot выше - убираем повторный
    # запрос той же самой строки.
    auto_upgrade_row = db.query(ClickerUpgrade).filter_by(user_id=uid,kind='auto').first()
    auto_per_sec_display = int(bool(
        (auto_upgrade_row and (auto_upgrade_row.level or 0)>0)
        or (a.auto_per_sec or 0)>0))
    auto_limit=auto_daily_limit(db)
    auto_today=int(a.auto_taps_today or 0) if a.auto_earned_date==datetime.utcnow().date().isoformat() else 0
    return {
      'user_id':uid,'name':a.display_name,'tag':a.game_tag,'username':a.username,'banned':bool(a.banned),
      'e':a.e_balance,'tap_fraction':round(float(a.tap_fraction or 0),2),'xp':a.xp,'level':a.level,'xp_next':a.level*5000,'energy':a.energy,'max_energy':a.max_energy,
      'click_power':1+purchased_upgrade_effect(db,uid,'click'),'auto_per_sec':auto_per_sec_display,
       'auto_taps_today':auto_today,'daily_auto_taps_limit':auto_limit,
       'auto_taps_remaining':max(0,auto_limit-auto_today),
       'multiplier':click_multiplier,'multiplier_expires_at':a.multiplier_expires_at.isoformat() if a.multiplier_expires_at else None,'multiplier_seconds_left':max(0,int((a.multiplier_expires_at-datetime.utcnow()).total_seconds())) if a.multiplier_expires_at else 0,'auto_enabled':auto_enabled,
      'total_taps':int(total_taps),'rank':int(rank),
      'energy_regen_seconds':regen_interval,'energy_regen_progress':0 if a.energy<a.max_energy else regen_interval,
      **passive_timing(a,regen_interval),
      'auto_cycle_seconds':1,'is_admin':admin,'is_super_admin':is_super_admin(db,uid),'transfer_commission_percent':max(0,min(100,int(setting(db,'transfer_commission_percent',30)))),
      'is_moderator':admin_role=='moderator','admin_role':admin_role,'admin_perms':sorted(admin_perms_set),'bot_role':bot_role,
      'bot_profile':{
        'name':p.name if p else (a.display_name or 'Игрок'),
        'nickname':p.game_nickname if p and p.game_nickname else '',
        'tag':p.game_tag if p and p.game_tag else '',
        'username':p.username if p and p.username else (a.username or ''),
        'status':role_status,'role':bot_role,'paid':bool(p.paid) if p else False,
        'tickets':int(p.tickets or 0) if p else 0,'ruby_amount':int(p.ruby_amount or 0) if p else 0,
        'total_price':int(p.total_price or 0) if p else 0,'active_slot':active_slot,'has_second_profile':bool(second)
      },
      'tap_reward':round(real_tap_reward,2),
      'tap_base':configured_tap_reward(db),
      'tap_upgrade_bonus':purchased_upgrade_effect(db,uid,'click'),
      'tap_available':available_tap_reward,'daily_tap_cap':daily_cap,
      'earned_today':round(earned_today,2),'earned_total':earned_total,'online':int(online)
    }

async def me(req):
    uid,u=auth(req);db=SessionLocal()
    try:
        # A user may stop clicking after a temporary BOT DB outage. Recover
        # persisted tap awards when the player next opens their profile, too.
        # The outbox event key prevents repeat E postings across DB restarts.
        sync_pending = False
        try:
            result = dispatch_pending_tap_credits(db,int(uid),max_events=50)
            sync_pending = bool(result["remaining"])
        except Exception:
            db.rollback()
            sync_pending = True
            log.exception('Deferred tap recovery from /api/me for uid=%s',uid)
        purchase_sync_pending=False
        try:
            reconcile_bot_purchases(db,int(uid))
        except Exception:
            db.rollback()
            purchase_sync_pending=True
            log.exception('Deferred BOT purchase recovery in /api/me for uid=%s',uid)
        # Build the profile AFTER replay so the current balance reflects
        # newly recovered E credits instead of showing a stale snapshot.
        state = payload(db,uid,u)
        # Never respond with JSON null / incomplete state and HTTP 200.
        # The Mini App must not treat an absent balance as zero or unlock taps.
        if (not isinstance(state, dict) or state.get("e") is None
                or state.get("user_id") != int(uid)
                or state.get("energy") is None
                or state.get("max_energy") is None):
            log.error("CLICKER_INVALID_PROFILE uid=%s missing_or_null_state", uid)
            return j({"error": "Не удалось получить профиль SCM Clicker. Повторите открытие игры."}, 503)
        # payload()->regen() can create auto-income awards in the local DB.
        # Deliver those newly committed events on this same profile request.
        try:
            latest=dispatch_pending_tap_credits(db,int(uid),max_events=50)
            sync_pending=sync_pending or bool(latest["remaining"])
        except Exception:
            db.rollback();sync_pending=True
            log.exception('Deferred auto-income credit on profile for uid=%s',uid)
        if isinstance(state,dict):
            state["sync_pending"] = sync_pending
            state["purchase_sync_pending"] = purchase_sync_pending
        response=j(state)
        # The first signed profile GET also establishes the existing WebView
        # session. Avoid a separate startup request and duplicate BOT access
        # lookup while preserving the same signature/profile/ban checks.
        if valid_init(getattr(req,'headers',{}).get('X-Telegram-Init-Data','')):
            response.set_cookie(SESSION_COOKIE,_session_token(uid),max_age=SESSION_TTL,
                                httponly=True,secure=True,samesite='None',path='/')
        return response
    finally:db.close()
def dispatch_pending_tap_credits(db, user_id, *, max_events=100):
    """Deliver committed local award intents exactly once to the BOT ledger.

    A failure leaves the outbox entry pending. Never reverse already-committed
    clicks; a retry will use the same event key. Called AFTER the local click
    transaction commits. Return counts for status and diagnostics.
    """
    from tap_credit_ledger import post_tap_credit_once
    if type(user_id) is not int or user_id <= 0:
        raise ValueError("Invalid user ID")
    if type(max_events) is not int or not 1 <= max_events <= 1000:
        raise ValueError("Invalid batch limit")
    from party_android_recovery_barrier import guard_writes
    guard_writes(db.connection(), user_id, wait=False)
    pending = (db.query(ClickerTapOutbox)
               .filter_by(user_id=user_id, delivered_at=None)
               .order_by(ClickerTapOutbox.id)
               .limit(max_events).all())
    delivered = 0
    for row in pending:
        guard_writes(db.connection(), user_id, wait=False)
        bot_session = _bot_db()
        try:
            chat_id = core_chat_id(bot_session)
            post_tap_credit_once(
                bot_session, user_id=row.user_id, event_key=row.event_key,
                amount=row.amount, chat_id=chat_id,
                reason=getattr(row,'reason',None) or 'clicker_tap',
                created_at=row.created_at,
            )
        finally:
            bot_session.close()
        # Posting to BOT is authoritative; a local commit failure is safe:
        # the next retry sees the BOT receipt and cannot credit twice.
        row.delivered_at = datetime.utcnow()
        db.commit()
        delivered += 1
    return {"delivered": delivered, "remaining": (
        db.query(ClickerTapOutbox).filter_by(user_id=user_id, delivered_at=None).count()
    )}


def parse_click_count(data):
    """Validate a click batch before touching balances, energy or database."""
    if not isinstance(data, dict):
        raise ValueError("Некорректный запрос нажатий")
    raw = data.get("count", 1)
    if type(raw) is int:
        count = raw
    elif isinstance(raw, str) and raw.isascii() and raw.isdecimal() and len(raw) <= 3:
        count = int(raw)
    else:
        raise ValueError("Количество нажатий должно быть целым числом")
    if count <= 0:
        raise ValueError("Количество нажатий должно быть положительным")
    return min(count, 20)


async def click(req):
    uid,u=auth(req)
    try:
        data=await req.json()
    except (ValueError, TypeError):
        return j({'error':'Некорректный JSON'},400)
    try:
        count=parse_click_count(data)
    except ValueError as exc:
        return j({'error':str(exc)},400)
    db=SessionLocal()
    try:
        a=account(db,uid,u);ban=banned_error(a)
        if ban:return ban
        regen(db,a)
        if a.energy<=0:
            db.commit()  # Keep completed automatic taps even when the manual tap is rejected.
            return j({'error':'Недостаточно энергии'},409)
        count=min(count,int(a.energy))
        today_start=datetime.utcnow().replace(hour=0,minute=0,second=0,microsecond=0)
        earned_today=float(db.query(func.coalesce(func.sum(ClickerTap.gain),0)).filter(ClickerTap.user_id==uid,ClickerTap.created_at>=today_start).scalar() or 0)
        daily_cap=daily_cap_setting(db,'daily_e_cap_tap',4)
        gain_each=current_tap_reward(db,a)
        remaining=max(0,float(daily_cap)-earned_today)
        total_display=round(min(gain_each*count,remaining),2)
        a.energy-=count;a.xp+=gain_each*count
        credited=0
        if total_display>0:
            accumulated=round(float(a.tap_fraction or 0.0)+total_display,2)
            credited=int(accumulated+1e-9)
            a.tap_fraction=round(accumulated-credited,2)
            if credited>0:
                a.e_balance=(a.e_balance or 0)+credited
                # Persist the award intent atomically with the click and
                # local balance. Never credit the BOT before this transaction.
                db.add(ClickerTapOutbox(
                    user_id=uid, event_key=uuid.uuid4().hex, amount=credited
                ))
                a.pending_sync_e=0
                a.last_synced_at=datetime.utcnow()
                a.lifetime_clicker_earned=(a.lifetime_clicker_earned or 0)+credited
        # Одна агрегированная запись на пачку тапов резко уменьшает число INSERT/commit.
        # gain хранит заработок; число тапов для UI возвращается отдельно.
        _LEADERBOARD_CACHE.clear()
        db.add(ClickerTap(user_id=uid,gain=total_display,tap_count=count))
        level_up(a);log_action(db,uid,'click',detail=f'x{count}');db.commit()
        # Local click is durable. BOT may be temporarily unavailable; never
        # return a 500 that encourages resubmitting the already-applied click.
        sync_pending = False
        try:
            result = dispatch_pending_tap_credits(db, int(uid))
            sync_pending = bool(result["remaining"])
        except Exception:
            db.rollback()
            sync_pending = True
            log.exception('Tap award sync deferred for uid=%s', uid)
        regen_interval=max(1,int(setting(db,'energy_regen_seconds',60)))
        compact={'e':int(a.e_balance or 0),'tap_fraction':round(float(a.tap_fraction or 0.0),2),'xp':int(a.xp or 0),'level':int(a.level or 1),'xp_next':int((a.level or 1)*5000),'energy':int(a.energy or 0),'max_energy':int(a.max_energy or 1000),'click_power':float(a.click_power or 1),'tap_reward':round(float(gain_each),2),'tap_base':configured_tap_reward(db),'tap_upgrade_bonus':purchased_upgrade_effect(db,uid,'click'),'tap_available':round(max(0,min(gain_each,float(daily_cap)-(earned_today+total_display))),2),'daily_tap_cap':daily_cap,'earned_today':round(earned_today+total_display,2),'earned_total':game_earned(a),'energy_regen_seconds':regen_interval,'energy_seconds_to_next':0 if a.energy>=a.max_energy else max(0,regen_interval-int((datetime.utcnow()-(a.last_energy_at or datetime.utcnow())).total_seconds()))}
        compact.update(passive_timing(a,regen_interval))
        return j({'ok':True,'count':count,'gain':round(total_display,2),'credited':credited,'sync_pending':sync_pending,'capped':total_display < gain_each*count,'state':compact})
    except Exception as e:
        db.rollback();log.exception('click failed for uid=%s',uid);return j({'error':'Внутренняя ошибка сервера'},500)
    finally:db.close()

def _purchase_request_key(data):
    """Only authenticated user requests; keys are deduplicated by BOT ledger."""
    supplied=data.get('request_key')
    if supplied is None:
        # Compatibility with an old cached Mini App; modern UI sends stable keys.
        return uuid.uuid4().hex
    if not isinstance(supplied,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',supplied):
        raise ValueError('Некорректный ключ покупки')
    return supplied


def _purchase_sanction_cutoff(session, user_id):
    """Keep old purchase receipts for audit, but never restore confiscated goods."""
    from models import BotUserBlock
    if (session.query(BotUserBlock.id).filter_by(user_id=user_id).first() or
            session.query(Settings.id).filter_by(key=f"manual_sanction_pending:{user_id}").first()):
        raise ValueError("Аккаунт SCM заблокирован: покупки недоступны")
    stamp = session.query(Settings.value).filter_by(key=f"manual_sanction_at:{user_id}").scalar()
    return datetime.utcfromtimestamp(float(stamp)) if stamp is not None else None


def _bot_purchase_receipts(user_id):
    """BOT is the authority: discover even debits whose local commit crashed."""
    session=_bot_db()
    try:
        cutoff=_purchase_sanction_cutoff(session,user_id)
        query=session.query(ClickerPurchaseReceipt).filter_by(user_id=user_id)
        if cutoff is not None:
            query=query.filter(ClickerPurchaseReceipt.created_at>cutoff)
        receipts=query.order_by(ClickerPurchaseReceipt.id).all()
        for receipt in receipts:
            session.expunge(receipt)
        return receipts
    finally:
        session.close()


def _reserve_bot_purchase(db, user_id, request_key, kind, item_key, price, value,
                          target_level=0, tour_capacity=None):
    """Atomic BOT debit + durable receipt, never debit Clicker local balance.

    Same sender advisory/writer lock as manual E changes and other paid actions.
    Tour capacity uses a separate BOT lock and counts in-flight purchases,
    including purchases not yet projected to the local Clicker DB.
    """
    if kind not in ('upgrade','tour') or type(user_id) is not int or user_id<=0:
        raise ValueError('Некорректная покупка')
    if (not isinstance(request_key,str) or
            not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',request_key)):
        raise ValueError('Некорректный ключ покупки')
    # New click bonuses use negative hundredths in the existing integer
    # receipt column. Positive receipts from older installations still
    # represent whole units; no migration of SCM Bot payment history.
    valid_effect=(type(value) is int and
                  (0<value<=10000000 or
                   (kind=='upgrade' and item_key=='click' and -100000<=value<0)))
    if (type(price) is not int or not 0<price<=(1<<31)-1 or
            not valid_effect or
            type(target_level) is not int or target_level<0):
        raise ValueError('Некорректная стоимость/эффект покупки')
    if kind=='upgrade' and item_key=='auto' and target_level!=1:
        raise ValueError('Автотап покупается только один раз')
    if kind=='upgrade' and item_key not in ('click','energy','auto','multiplier'):
        raise ValueError('Неподдерживаемое улучшение')
    bot=_bot_db()
    try:
        balance=locked_transfer_balance(bot,user_id)
        cutoff=_purchase_sanction_cutoff(bot,user_id)
        previous=(bot.query(ClickerPurchaseReceipt)
                  .filter_by(user_id=user_id,request_key=request_key).first())
        if previous is not None:
            if cutoff is not None and previous.created_at<=cutoff:
                raise ValueError('Эта покупка аннулирована при блокировке. Создайте новый запрос.')
            if previous.kind!=kind or previous.item_key!=str(item_key):
                raise ValueError('Ключ уже используется для другой покупки')
            bot.expunge(previous)
            return previous

        if kind=='upgrade':
            # Do not charge two concurrent requests for the same level.
            # Historical, locally applied receipts are NOT a reason to block
            # rebuying level 1 after an administrator resets upgrades.
            # Unapplied BOT receipts remain a hard stop until replay succeeds.
            candidates_query=(bot.query(ClickerPurchaseReceipt)
                        .filter_by(user_id=user_id,kind='upgrade',
                                   item_key=str(item_key))
                        .filter(ClickerPurchaseReceipt.target_level>=target_level))
            if cutoff is not None:
                candidates_query=candidates_query.filter(ClickerPurchaseReceipt.created_at>cutoff)
            candidates=candidates_query.all()
            if candidates:
                local_level_row=(db.query(ClickerUpgrade)
                                 .filter_by(user_id=user_id,kind=str(item_key)).first())
                local_level=int(local_level_row.level or 0) if local_level_row else 0
                for prior in candidates:
                    applied=(db.query(ClickerPurchaseApplied)
                             .filter_by(user_id=user_id,
                                        request_key=prior.request_key).first())
                    if applied is None or local_level>=target_level:
                        return 'stale_level'

        if kind=='tour':
            tour_id=int(item_key)
            if tour_id<=0 or type(tour_capacity) is not int or tour_capacity<=0:
                raise ValueError('Некорректная вместимость тура')
            if bot.get_bind().dialect.name=='postgresql':
                # Negative advisory key: disjoint from valid Telegram IDs.
                bot.execute(text('SELECT pg_advisory_xact_lock(:key)'),
                            {'key': -tour_id})
            reservations=(bot.query(ClickerPurchaseReceipt)
                          .filter_by(kind='tour',item_key=str(tour_id)).all())
            # A revoked tour place must not consume capacity after reset.
            keys={f"manual_sanction_at:{r.user_id}" for r in reservations}
            sanctions={}
            keys=list(keys)
            for i in range(0,len(keys),400):
                sanctions.update(dict(bot.query(Settings.key,Settings.value)
                    .filter(Settings.key.in_(keys[i:i+400])).all()))
            reservations=[r for r in reservations
                if f"manual_sanction_at:{r.user_id}" not in sanctions or
                r.created_at>datetime.utcfromtimestamp(float(sanctions[f"manual_sanction_at:{r.user_id}"]))]
            if any(r.user_id==user_id for r in reservations):
                # An earlier purchase used a different request key. Reconcile,
                # do not charge for a second place in the same tour.
                for r in reservations:
                    if r.user_id==user_id:
                        bot.expunge(r)
                        return r
            # Existing pre-upgrade Clicker entries count once, without
            # double-counting BOT-funded reservations already projected.
            legacy=(db.query(ClickerTourParticipant.user_id)
                    .filter_by(tour_id=tour_id).all())
            occupied=len({r.user_id for r in reservations} |
                         {int(uid) for (uid,) in legacy})
            if occupied>=tour_capacity:
                return 'full'

        if balance<price:
            return None
        receipt=ClickerPurchaseReceipt(
            user_id=user_id,request_key=request_key,kind=kind,
            item_key=str(item_key),price_e=price,value=value,
            target_level=target_level)
        bot.add(receipt)
        from models import BankPurchaseDetail
        charge = PlusPoint(chat_id=core_chat_id(bot), giver_id=user_id,
                           receiver_id=user_id, amount=-price,
                           reason='clicker_upgrade' if kind=='upgrade' else 'tour_join')
        bot.add(charge)
        bot.flush()
        name = {'click':'Сила клика','energy':'Энергия','auto':'Автоклик','multiplier':'Множитель'}
        item = (f'Кликер · {name.get(item_key, item_key)} · уровень {target_level}'
                if kind == 'upgrade' else f'Кликер · участие в туре №{item_key}')
        bot.add(BankPurchaseDetail(plus_point_id=charge.id, user_id=user_id, item=item))
        bot.commit()
        bot.refresh(receipt)
        bot.expunge(receipt)
        return receipt
    except Exception:
        bot.rollback()
        raise
    finally:
        bot.close()


def _apply_bot_purchase(db, user_id, receipt):
    """Commit marker and entitlement together locally, or neither.

    BOT debit/receipt survives a Clicker crash; replay can be called again
    without granting duplicate levels, currency, or tour seats.
    """
    if receipt.user_id!=user_id:
        raise ValueError('Покупка другого пользователя')
    with _bot_db() as bot:
        cutoff=_purchase_sanction_cutoff(bot,user_id)
        if cutoff is not None and receipt.created_at<=cutoff:
            return False
    if (db.query(ClickerPurchaseApplied)
          .filter_by(user_id=user_id,request_key=receipt.request_key).first()):
        return False
    try:
        db.add(ClickerPurchaseApplied(user_id=user_id,
                                     request_key=receipt.request_key))
        # Reserve unique key before applying any effect. On concurrency conflict
        # the losing transaction rolls back its entire entitlement.
        db.flush()
        if receipt.kind=='upgrade':
            current=(db.query(ClickerUpgrade)
                     .filter_by(user_id=user_id,kind=receipt.item_key).first())
            level=int(current.level or 0) if current else 0
            target=int(receipt.target_level)
            if level<target-1:
                raise RuntimeError('Нужна предыдущая покупка улучшения')
            if level==target-1:
                a=db.query(ClickerAccount).filter_by(user_id=user_id).first()
                if a is None:
                    a=account(db,user_id)
                regen(db,a)
                if current is None:
                    current=ClickerUpgrade(user_id=user_id,
                                           kind=receipt.item_key,level=0)
                    db.add(current)
                current.level=target
                effect=(abs(int(receipt.value))/100
                        if receipt.item_key=='click' and receipt.value<0
                        else int(receipt.value))
                if receipt.item_key=='click':
                    a.click_power=round(float(a.click_power or 1)+effect,2)
                elif receipt.item_key=='energy':
                    a.max_energy+=effect
                    a.energy=min(a.max_energy,a.energy+effect)
                elif receipt.item_key=='auto':
                    a.auto_per_sec=1  # lifetime entitlement, no stacked speed levels
                elif receipt.item_key=='multiplier':
                    now=datetime.utcnow()
                    if a.multiplier_expires_at and a.multiplier_expires_at>now:
                        a.multiplier=max(1,int(a.multiplier or 1))+effect
                        a.multiplier_expires_at+=timedelta(hours=1)
                    else:
                        a.multiplier=1+effect
                        a.multiplier_expires_at=now+timedelta(hours=1)
                log_action(db,user_id,'upgrade_purchase',
                           detail=f'{receipt.item_key}:{receipt.request_key}')
            # level >= target: projection was already present in a restored
            # database; record delivery, NEVER double-grant its effect.
        elif receipt.kind=='tour':
            tour_id=int(receipt.item_key)
            if not db.query(ClickerTourParticipant).filter_by(
                    tour_id=tour_id,user_id=user_id).first():
                db.add(ClickerTourParticipant(
                    tour_id=tour_id,user_id=user_id,paid_e=receipt.price_e))
        else:
            raise ValueError('Неизвестный вид покупки')
        db.commit()
        return True
    except Exception:
        db.rollback()
        raise


def reconcile_bot_purchases(db,user_id):
    """Replay BOT-authorized purchases; intentionally NOT called on each tap."""
    receipts=_bot_purchase_receipts(int(user_id))
    delivered=0
    for receipt in receipts:
        if _apply_bot_purchase(db,int(user_id),receipt):
            delivered+=1
    return delivered


def resolve_upgrade_level(db,c,level):
    """Цена/эффект для покупки уровня (level+1) улучшения c. Если админ
    настроил конкретный уровень в ClickerUpgradeLevel - берём его, иначе
    старая формула (совместимость с уже существующими прокачками)."""
    if c.kind=='auto':
        return int(c.base_price),1
    row=db.query(ClickerUpgradeLevel).filter_by(kind=c.kind,level=level+1).first()
    if row:return int(row.price),upgrade_effect(db,c.kind,row.value,row.value_decimal)
    return int(c.base_price*(level+1)),catalog_upgrade_effect(db,c)
async def upgrades(req):
    uid,u=auth(req);db=SessionLocal()
    try:
        # Price and owned level must reflect every already-paid BOT receipt.
        try:
            reconcile_bot_purchases(db,int(uid))
        except Exception:
            log.exception('Cannot reconcile purchased upgrades for uid=%s',uid)
            return j({'error':'Операции покупки временно недоступны. Повторите вход.'},503)
        a=account(db,uid,u);regen(db,a);out=[]
        for c in db.query(ClickerUpgradeCatalog).filter_by(active=True).order_by(ClickerUpgradeCatalog.id):
            r=db.query(ClickerUpgrade).filter_by(user_id=uid,kind=c.kind).first()
            lvl=r.level if r else 0
            if c.kind=='auto':
                lvl=auto_tap_rate(db,a)
            price,value=resolve_upgrade_level(db,c,lvl)
            upcoming=(round(configured_tap_reward(db)+
                purchased_upgrade_effect(db,uid,'click',lvl)+value,2)
                if c.kind=='click' else None)
            out.append({'key':c.kind,'title':c.title,'description':c.description,
                        'level':lvl,'price':price,'value':value,
                        'max_level':1 if c.kind=='auto' else None,
                        'purchased':bool(lvl) if c.kind=='auto' else False,
                        'next_tap_reward_base':upcoming,
                        'inherits_base':click_catalog_inherits_base(c)})
        db.commit();return j({'upgrades':out})
    finally:db.close()


async def upgrade(req):
    uid,u=auth(req);d=await req.json();db=SessionLocal()
    try:
        try:request_key=_purchase_request_key(d)
        except ValueError as exc:return j({'error':str(exc)},400)
        # Prior BOT-authorized purchases must be issued before another charge.
        try:
            reconcile_bot_purchases(db,int(uid))
        except Exception:
            log.exception('Pending upgrade receipt replay failed for uid=%s',uid)
            return j({'error':'Предыдущая покупка восстанавливается. Е не списываются повторно.'},503)
        c=db.query(ClickerUpgradeCatalog).filter_by(kind=str(d.get('kind')),active=True).first()
        if not c:return j({'error':'Улучшение недоступно'},404)
        a=account(db,uid,u);ban=banned_error(a)
        if ban:return ban
        regen(db,a)
        r=db.query(ClickerUpgrade).filter_by(user_id=uid,kind=c.kind).first()
        level=int(r.level or 0) if r else 0
        if c.kind=='auto':
            if auto_tap_rate(db,a):
                return j({'error':'Автотап уже куплен навсегда. Повторная покупка не нужна; Е не списаны.'},409)
            price,value=int(c.base_price),1
        else:
            price,value=resolve_upgrade_level(db,c,level)
        try:
            receipt=_reserve_bot_purchase(
                db,int(uid),request_key,'upgrade',c.kind,int(price),
                (-int(Decimal(str(value))*100) if c.kind=='click'
                 else int(value)),level+1)
        except ValueError as exc:
            return j({'error':str(exc)},409)
        except Exception:
            log.exception('BOT upgrade reservation failed for uid=%s',uid)
            return j({'error':'Покупка временно недоступна. Проверьте баланс SCM Bot.'},503)
        if receipt is None:
            return j({'error':'Недостаточно Е на основном балансе SCM Bot'},409)
        if receipt=='stale_level':
            return j({'error':'Уровень уже приобретён в другом запросе. Обновите улучшения; Е повторно не списаны.'},409)
        try:
            _apply_bot_purchase(db,int(uid),receipt)
        except Exception:
            log.exception('Upgrade is paid but Clicker projection pending uid=%s key=%s',
                          uid,request_key)
            return j({'error':'Покупка записана в SCM Bot. Улучшение будет выдано автоматически при следующем входе. Повторно Е не списываются.',
                      'purchase_pending':True,'request_key':request_key},503)
        return j({'ok':True,'price':receipt.price_e,'state':payload(db,uid,u)})
    finally:db.close()


async def players(req):
    """Public players and staff; expose game earnings, never shared wallet totals."""
    uid,_=auth(req); db=SessionLocal()
    try:
        try: page=max(1,int(req.query.get('page','1')))
        except Exception: page=1
        try: limit=max(10,min(50,int(req.query.get('limit','25'))))
        except Exception: limit=25
        qtext=str(req.query.get('q') or '').strip()[:100]
        q=db.query(ClickerAccount).filter(ClickerAccount.banned.is_(False))
        if qtext:
            like=f'%{qtext}%'
            cond=[ClickerAccount.display_name.ilike(like),ClickerAccount.username.ilike(like),ClickerAccount.game_tag.ilike(like)]
            if qtext.lstrip('-').isdigit(): cond.append(ClickerAccount.user_id==int(qtext))
            q=q.filter(or_(*cond))
        total=q.count()
        rows=q.order_by(ClickerAccount.display_name.asc(),ClickerAccount.user_id.asc()).offset((page-1)*limit).limit(limit).all()
        out=[{'user_id':a.user_id,'name':a.display_name or 'Игрок','username':a.username or '',
              'tag':a.game_tag or '','level':int(a.level or 1),'e':game_earned(a)} for a in rows]
        return j({'users':out,'page':page,'limit':limit,'total':total,'pages':max(1,(total+limit-1)//limit)})
    finally: db.close()
async def player_profile(req):
    """Player stats: no friendship, achievements or gift data."""
    uid,_=auth(req)
    try:other=int(req.query.get('user_id') or 0)
    except (TypeError,ValueError):return j({'error':'Некорректный пользователь'},400)
    if other<=0:return j({'error':'Некорректный пользователь'},400)
    db=SessionLocal()
    try:
        a=db.query(ClickerAccount).filter_by(user_id=other).first()
        if not a or a.banned:return j({'error':'Игрок не найден'},404)
        taps=db.query(func.coalesce(func.sum(ClickerTap.tap_count),0)).filter_by(user_id=other).scalar() or 0
        earned=func.coalesce(ClickerAccount.lifetime_clicker_earned,0)+func.coalesce(ClickerAccount.tap_fraction,0)
        rank_row=db.query(ClickerAccount.user_id,func.row_number().over(
            order_by=(earned.desc(),ClickerAccount.user_id.asc())).label('rn')).filter(ClickerAccount.banned.is_(False)).subquery()
        rank=db.query(rank_row.c.rn).filter(rank_row.c.user_id==other).scalar() or 0
        return j({'user_id':other,'name':a.display_name or f'User {other}',
                  'username':a.username or '', 'tag':a.game_tag or '', 'level':a.level, 'xp':a.xp,
                  'total_taps':int(taps)+int(a.auto_taps_total or 0), 'earned_total':game_earned(a), 'rank':int(rank)})
    finally:db.close()

def parse_transfer_input(d):
    """Validate transfer fields before any database access or balance mutation."""
    if not isinstance(d, dict):
        raise ValueError("Invalid transfer request")
    amount_raw = d.get("amount", 0)
    recipient_raw = d.get("recipient_id", 0)
    if recipient_raw is None or recipient_raw == "":
        recipient_raw = 0
    # int(float) silently truncates values (e.g. 1.9 -> 1). Transfers must
    # accept integers only: JSON integer or an ASCII decimal digit string.
    def decimal_integer(value):
        if type(value) is int:
            return value
        if (isinstance(value, str) and 1 <= len(value) <= 19 and
                value.isascii() and value.isdecimal()):
            return int(value)
        raise ValueError("Invalid numeric fields")
    amount = decimal_integer(amount_raw)
    recipient_id = decimal_integer(recipient_raw)
    # Existing PlusPoint.amount and ClickerTransferReceipt.debit_amount are
    # SQLAlchemy Integer (signed 32-bit on PostgreSQL), unlike Telegram IDs.
    # Reject larger amounts *before* modifying either balance.
    if not 0 < amount <= (1 << 31) - 1 or not 0 <= recipient_id <= (1 << 63) - 1:
        raise ValueError("Invalid amount or recipient ID")
    target = str(d.get("recipient") or "").lstrip("@")
    if len(target) > 64:
        raise ValueError("Recipient username is too long")
    return amount, recipient_id, target


def parse_transfer_request_key(data):
    """Optional client-generated idempotency key (same key on network retry)."""
    if not isinstance(data, dict):
        raise ValueError("Некорректный запрос перевода")
    key = data.get("request_id")
    if key is None:
        raise ValueError("Для перевода требуется request_id; обновите страницу кликера")
    if not isinstance(key, str) or not 8 <= len(key) <= 80:
        raise ValueError("Некорректный идентификатор операции")
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", key):
        raise ValueError("Некорректный идентификатор операции")
    return key


def find_transfer_receipt(session, sender_id, key, receiver_id, amount):
    """Reject key reuse with different transfer details, never debit twice."""
    if key is None:
        return None
    receipt = session.query(ClickerTransferReceipt).filter_by(
        sender_id=sender_id, request_key=key
    ).first()
    if receipt is not None and (
        receipt.receiver_id != receiver_id or receipt.debit_amount != amount
    ):
        raise ValueError("Идентификатор операции уже использован для другого перевода")
    return receipt


def mirror_committed_transfer(db, sender_id, request_key, receipt):
    """Repair/create local history from an authoritative committed BOT receipt.

    This operation is a single local transaction. A retry may safely call it
    again after the BOT transfer succeeded but the local commit failed.
    """
    if not request_key:
        raise ValueError("Зеркалирование доступно только переводам с request_id")
    if receipt.sender_id != sender_id or receipt.request_key != request_key:
        raise ValueError("Неверная квитанция перевода")
    prior = db.query(ClickerTransferAudit).filter_by(
        sender_id=sender_id, request_key=request_key
    ).first()
    if prior is not None:
        if (prior.receiver_id != receipt.receiver_id or
                prior.amount != receipt.credited_amount or
                prior.commission != receipt.commission_amount):
            raise ValueError("История перевода не соответствует основной базе")
        return False
    db.add(ClickerTransfer(
        sender_id=sender_id, receiver_id=receipt.receiver_id,
        amount=receipt.credited_amount, commission=receipt.commission_amount
    ))
    db.add(ClickerTransferAudit(
        sender_id=sender_id, request_key=request_key,
        receiver_id=receipt.receiver_id, amount=receipt.credited_amount,
        commission=receipt.commission_amount
    ))
    db.commit()
    return True


def locked_transfer_balance(bot_session, user_id: int) -> int:
    """Lock the sender's transfer lane, then read E inside that transaction.

    PostgreSQL uses a per-sender transaction advisory lock. SQLite uses a
    writer transaction because SELECT FOR UPDATE is ignored by SQLite.
    Only transfers following this protocol are serialized; other types of
    balance mutation need separate review.
    """
    if type(user_id) is not int or not 0 < user_id < (1 << 63):
        raise ValueError("Некорректный Telegram ID")
    dialect = bot_session.get_bind().dialect.name
    if dialect not in ('postgresql', 'sqlite'):
        raise RuntimeError("Неподдерживаемая база данных для безопасных переводов E")
    from party_android_recovery_barrier import guard_writes
    guard_writes(bot_session.connection(), user_id)
    if dialect == "postgresql":
        bot_session.execute(text("SELECT pg_advisory_xact_lock(:uid)"), {"uid": user_id})
    elif dialect == "sqlite":
        if not bot_session.connection().connection.driver_connection.in_transaction:
            bot_session.execute(text("BEGIN IMMEDIATE"))
    else:
        raise RuntimeError("Неподдерживаемая база данных для безопасных переводов E")
    chat_id = core_chat_id(bot_session)
    query = bot_session.query(func.coalesce(func.sum(PlusPoint.amount), 0)).filter(
        PlusPoint.receiver_id == user_id
    )
    if chat_id:
        query = query.filter(PlusPoint.chat_id == chat_id)
    return max(0, int(query.scalar() or 0))



def set_core_balance_atomic(target_id, target_amount, actor_id):
    """Set shared BOT E balance under the same per-user lock as transfers."""
    if (type(target_id) is not int or not 0 < target_id < (1 << 63)
            or type(actor_id) is not int or actor_id <= 0
            or type(target_amount) is not int or not 0 <= target_amount <= (1 << 31)-1):
        raise ValueError("Некорректные параметры баланса")
    bot_session = _bot_db()
    try:
        available = locked_transfer_balance(bot_session, target_id)
        delta = target_amount - available
        if not -(1 << 31) < delta < (1 << 31):
            raise ValueError("Слишком большая корректировка баланса")
        if delta:
            core_delta(None, target_id, delta, giver=actor_id,
                       reason='admin_adjust', bot_db=bot_session)
        bot_session.commit()
        return delta
    except Exception:
        bot_session.rollback()
        raise
    finally:
        bot_session.close()


def debit_core_balance_atomic(user_id, price, reason):
    """Serialize all paid Clicker actions with BOT transfers.

    Returns False for insufficient E; never permits the balance to go negative.
    BOT debit is authoritative. Local purchase reconciliation after an outage
    remains a separate cross-database recovery concern.
    """
    if type(user_id) is not int or not 0 < user_id < (1 << 63):
        raise ValueError("Некорректный Telegram ID")
    if type(price) is not int or not 0 < price <= (1 << 31)-1:
        raise ValueError("Некорректная цена в каталоге")
    bot_session = _bot_db()
    try:
        balance = locked_transfer_balance(bot_session, user_id)
        if balance < price:
            bot_session.rollback()
            return False
        core_delta(None, user_id, -price, giver=user_id,
                   reason=reason, bot_db=bot_session)
        bot_session.commit()
        return True
    except Exception:
        bot_session.rollback()
        raise
    finally:
        bot_session.close()


async def sync_to_main_bot(req):
    """Retry durable, existing tap credits. The BOT balance is already shared.

    This is NOT a withdrawal, transfer or mint operation. Each outbox event has
    a unique BOT receipt; repeating this endpoint cannot award the same tap twice.
    """
    uid, user = auth(req)
    db = SessionLocal()
    try:
        a = account(db, uid, user)
        if banned_error(a):
            return banned_error(a)
        try:
            result = dispatch_pending_tap_credits(db, int(uid), max_events=500)
            # The authoritative E balance lives in SCM Bot, not a new wallet.
            balance = core_balance(None, int(uid))
            state = payload(db, uid, user)
        except Exception:
            db.rollback()
            log.exception("Clicker sync-to-main-bot deferred for uid=%s", uid)
            return j({"error": "Синхронизация временно недоступна. Начисления сохранены для повторной отправки."}, 503)
        return j({"ok": True, "already_shared": True,
                  "delivered": result["delivered"],
                  "remaining": result["remaining"], "bot_balance": balance,
                  "state": state})
    finally:
        db.close()


async def peer_transfers_disabled(req):
    auth(req)
    return j({"error": "Переводы Е-баллов между игроками отключены. Баланс уже общий с SCM Bot."}, 410)


async def transfer(req):
    uid,u=auth(req)
    try:
        d=await req.json()
    except (ValueError, TypeError):
        return j({'error':'Некорректный JSON'},400)
    try:
        amount,recipient_id,target=parse_transfer_input(d)
        request_key=parse_transfer_request_key(d)
    except ValueError:
        return j({'error':'Некорректный получатель или сумма'},400)
    db=SessionLocal()
    try:
        if recipient_id:
            p=profile(db,recipient_id)
        else:
            bot_session=_bot_db()
            try:
                p=bot_session.query(Participant).filter(Participant.username.ilike(target)).first()
                if p is not None: bot_session.expunge(p)
            finally:
                bot_session.close()
        if amount<=0 or not p:return j({'error':'Некорректный получатель или сумма'},400)
        if p.user_id==uid:return j({'error':'Нельзя отправить самому себе'},400)
        a=account(db,uid,u);ban=banned_error(a)
        if ban:return ban
        # A retry may arrive after the previous transfer lowered the balance.
        # Check the receipt under lock instead of rejecting from stale balance.
        # По просьбе: лимита на СУММУ/частоту переводов внутри кликера нет
        # (можно переводить сколько угодно, было бы на балансе), но берётся
        # заметная комиссия - именно она, а не потолок, защищает экономику
        # от злоупотребления неограниченными переводами. Комиссия "сгорает"
        # (никому не начисляется), получатель видит меньше, чем отправитель
        # заплатил - размер % настраивается через админку (Настройки).
        commission_percent=max(0,min(100,int(setting(db,'transfer_commission_percent',30))))
        commission=amount*commission_percent//100
        received=amount-commission
        # Списание и зачисление должны пройти ОБА или НИ ОДНО - передаём
        # одну и ту же сессию к базе бота в оба core_delta, чтобы они
        # закоммитились одной атомарной транзакцией (по умолчанию каждый
        # core_delta коммитит сам за себя, что небезопасно при паре
        # взаимосвязанных списание+зачисление).
        transfer_bot_session=_bot_db()
        try:
            # Lock both accounts together in a stable order before the sender
            # balance lane, so a frozen recipient cannot receive a transfer.
            from party_android_recovery_barrier import guard_writes
            guard_writes(transfer_bot_session.connection(), int(uid), int(p.user_id))
            # Re-check under the same sender lock used by other transfers.
            # A previous balance check alone is vulnerable to overspending
            # when two API requests spend the same E concurrently.
            available = locked_transfer_balance(transfer_bot_session, int(uid))
            try:
                prior = find_transfer_receipt(
                    transfer_bot_session, int(uid), request_key, int(p.user_id), amount
                )
            except ValueError:
                transfer_bot_session.rollback()
                return j({'error':'Идентификатор операции уже использован'},409)
            if prior is not None:
                transfer_bot_session.rollback()
                # Previous request may have committed BOT E but crashed before
                # persisting the history entry to the local Clicker database.
                mirror_committed_transfer(db, int(uid), request_key, prior)
                return j({
                    'ok':True, 'duplicate':True, 'sent':prior.debit_amount,
                    'commission':prior.commission_amount,
                    'received':prior.credited_amount,
                    'state':payload(db,uid,u),
                })
            if available < amount:
                transfer_bot_session.rollback()
                return j({'error':'Недостаточно E-баллов'},409)
            core_delta(db,uid,-amount,giver=uid,reason='clicker_transfer',bot_db=transfer_bot_session)
            core_delta(db,p.user_id,received,giver=uid,reason='clicker_transfer',bot_db=transfer_bot_session)
            if request_key:
                transfer_bot_session.add(ClickerTransferReceipt(
                    sender_id=int(uid), request_key=request_key,
                    receiver_id=int(p.user_id), debit_amount=amount,
                    credited_amount=received, commission_amount=commission,
                ))
            transfer_bot_session.commit()
        except Exception:
            transfer_bot_session.rollback();raise
        finally:
            transfer_bot_session.close()
        if request_key:
            # The BOT receipt is authoritative; repairable local write.
            mirror_committed_transfer(db, int(uid), request_key, ClickerTransferReceipt(
                sender_id=int(uid), request_key=request_key, receiver_id=int(p.user_id),
                debit_amount=amount, credited_amount=received,
                commission_amount=commission,
            ))
        else:
            # Legacy clients without request_id are still supported.
            db.add(ClickerTransfer(sender_id=uid,receiver_id=p.user_id,amount=received,commission=commission))
            log_action(db,uid,'transfer',detail=f'{p.user_id}:{amount}(комиссия {commission})')
            db.commit()
        return j({'ok':True,'sent':amount,'commission':commission,'commission_percent':commission_percent,'received':received,'state':payload(db,uid,u)})
    finally:db.close()
def game_earned(a):
    return round(float(a.lifetime_clicker_earned or 0)+float(a.tap_fraction or 0),2)


async def leaderboard(req):
    uid,_=auth(req)
    db=SessionLocal()
    try:
        earned=func.coalesce(ClickerAccount.lifetime_clicker_earned,0)+func.coalesce(ClickerAccount.tap_fraction,0)
        rows=db.query(ClickerAccount.user_id, ClickerAccount.display_name,
            ClickerAccount.username, ClickerAccount.game_tag, ClickerAccount.level,
            ClickerAccount.xp, ClickerAccount.lifetime_clicker_earned,
            ClickerAccount.tap_fraction).filter(ClickerAccount.banned.is_(False),
            ClickerAccount.user_id.notin_(hidden_staff_ids(db))).order_by(
            earned.desc(),ClickerAccount.user_id.asc()).limit(100).all()
        out=[{'position':i,'user_id':a.user_id,'name':a.display_name or 'Игрок',
              'username':a.username or '', 'tag':a.game_tag or '',
              'level':int(a.level or 1),'xp':int(a.xp or 0),'e':game_earned(a)}
             for i,a in enumerate(rows,1)]
        me_row=next((dict(x,is_me=True) for x in out if x['user_id']==uid),None)
        return j({'rows':out,'me':me_row,'cached_for_seconds':0,
                  'metric':'earned_by_taps_and_auto'})
    finally: db.close()

def lock_clicker_reward_claim(db,user_id):
    """Serialize bonus and task claims in the Clicker DB before reading state.

    Protects users from concurrent reward submissions: a second request sees
    the first committed claim, rather than minting a separate award intent.
    """
    dialect=db.get_bind().dialect.name
    if dialect=='sqlite':
        db.execute(text('BEGIN IMMEDIATE'))
    elif dialect=='postgresql':
        db.execute(text('SELECT pg_advisory_xact_lock(:uid)'),
                   {'uid':int(user_id)})
    else:
        raise RuntimeError('Неподдерживаемая база для выдачи Е-бонусов')


async def daily_bonus(req):
    uid,u=auth(req);db=SessionLocal()
    try:
        lock_clicker_reward_claim(db,uid)
        a=account(db,uid,u);ban=banned_error(a)
        if ban:return ban
        now=datetime.utcnow();r=db.query(ClickerDailyClaim).filter_by(user_id=uid).first()
        if not r:
            r=ClickerDailyClaim(user_id=uid,streak=0);db.add(r)
            try:
                db.flush()
            except IntegrityError:
                # Та же гонка, что и в account() - двойной клик по кнопке
                # бонуса (или повтор запроса при нестабильной сети) мог
                # создать два параллельных потока, оба видящих "записи ещё
                # нет". Откатываем проигравшую попытку, читаем то, что
                # успел создать другой поток.
                db.rollback()
                r=db.query(ClickerDailyClaim).filter_by(user_id=uid).first()
        if r.last_claim and (now-r.last_claim).total_seconds()<86400:return j({'error':'Бонус уже получен','next_in':int(86400-(now-r.last_claim).total_seconds())},409)
        r.streak=r.streak+1 if r.last_claim and (now-r.last_claim).total_seconds()<172800 else 1
        base=int(setting(db,'daily_bonus_base',1))
        cap=int(setting(db,'daily_bonus_cap',30))
        reward=min(cap,base*r.streak)
        if reward>0:
            db.add(ClickerTapOutbox(
                user_id=uid,event_key=uuid.uuid4().hex,amount=int(reward),
                reason='clicker_bonus_credit'))
            a.e_balance=(a.e_balance or 0)+int(reward)
        a.xp+=reward;level_up(a);r.last_claim=now
        log_activity(db,uid,'🎁',f'Собрал ежедневный бонус +{int(reward)} E (серия {r.streak})')
        db.commit()
        pending=False
        try:
            pending=bool(dispatch_pending_tap_credits(db,int(uid))['remaining'])
        except Exception:
            db.rollback();pending=True
            log.exception('Deferred daily bonus credit for uid=%s',uid)
        return j({'ok':True,'reward':reward,'streak':r.streak,
                  'sync_pending':pending,'state':payload(db,uid,u)})
    finally:db.close()

async def activity_feed(req):
    uid,_=auth(req);db=SessionLocal()
    try:
        rows=db.query(ClickerActivityLog).filter_by(user_id=uid).order_by(ClickerActivityLog.id.desc()).limit(15).all()
        return j({'activity':[{'icon':x.icon,'text':x.text,'created_at':x.created_at.isoformat()} for x in rows]})
    finally:db.close()
async def tasks(req):
    uid,u=auth(req);db=SessionLocal()
    try:
        a=account(db,uid,u);today=datetime.utcnow().strftime('%Y-%m-%d');taps=int(db.query(func.coalesce(func.sum(ClickerTap.tap_count),0)).filter_by(user_id=uid).filter(ClickerTap.created_at>=datetime.utcnow()-timedelta(days=1)).scalar() or 0);gain=db.query(func.coalesce(func.sum(ClickerTap.gain),0)).filter(ClickerTap.user_id==uid,ClickerTap.created_at>=datetime.utcnow()-timedelta(days=1)).scalar() or 0;out=[]
        for t in db.query(ClickerTask).filter_by(active=True).filter(ClickerTask.kind != 'gifts_sent').all():
            val={'taps':taps,'tap_gain':int(gain)}.get(t.kind,0);period=today if t.period=='daily' else 'once';claimed=bool(db.query(ClickerTaskClaim).filter_by(task_id=t.id,user_id=uid,period_key=period).first());out.append({'id':t.id,'title':t.title,'description':t.description,'progress':val,'target':t.target,'reward_e':t.reward_e,'claimed':claimed})
        return j({'tasks':out})
    finally:db.close()
async def task_claim(req):
    uid,u=auth(req);d=await req.json();db=SessionLocal()
    try:
        lock_clicker_reward_claim(db,uid)
        t=db.query(ClickerTask).filter_by(id=int(d.get('task_id')),active=True).first();
        if not t:return j({'error':'Задание не найдено'},404)
        if t.kind=='gifts_sent':return j({'error':'Задание с подарками больше не доступно'},410)
        a=account(db,uid,u);ban=banned_error(a)
        if ban:return ban
        period=datetime.utcnow().strftime('%Y-%m-%d') if t.period=='daily' else 'once'
        if db.query(ClickerTaskClaim).filter_by(task_id=t.id,user_id=uid,period_key=period).first():return j({'error':'Уже получено'},409)
        if t.kind=='taps':val=int(db.query(func.coalesce(func.sum(ClickerTap.tap_count),0)).filter_by(user_id=uid).filter(ClickerTap.created_at>=datetime.utcnow()-timedelta(days=1)).scalar() or 0)
        elif t.kind=='tap_gain':val=db.query(func.coalesce(func.sum(ClickerTap.gain),0)).filter(ClickerTap.user_id==uid,ClickerTap.created_at>=datetime.utcnow()-timedelta(days=1)).scalar() or 0
        else:return j({'error':'Условие задания отключено'},410)
        if val<t.target:return j({'error':'Задание ещё не выполнено'},409)
        # This claim and the credit intent belong to the same local transaction.
        # The unique index prevents duplicates even when a new request bypasses
        # the normal Telegram UI and races another process.
        db.add(ClickerTaskClaim(task_id=t.id,user_id=uid,period_key=period))
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            return j({'error':'Награда уже получена'},409)
        if t.reward_e:
            db.add(ClickerTapOutbox(
                user_id=uid,event_key=uuid.uuid4().hex,amount=int(t.reward_e),
                reason='clicker_task_credit'))
            a.e_balance=(a.e_balance or 0)+int(t.reward_e)
            a.xp+=t.reward_e
        level_up(a)
        log_activity(db,uid,'✅',f'Выполнил задание «{t.title}»')
        db.commit()
        pending=False
        try:
            pending=bool(dispatch_pending_tap_credits(db,int(uid))['remaining'])
        except Exception:
            db.rollback();pending=True
            log.exception('Deferred task credit for uid=%s',uid)
        return j({'ok':True,'sync_pending':pending,'state':payload(db,uid,u)})
    finally:db.close()
async def tours(req):
    uid,_=auth(req);db=SessionLocal()
    try:
        out=[]
        for t in db.query(ClickerTour).filter_by(active=True).order_by(ClickerTour.id):
            n=db.query(ClickerTourParticipant).filter_by(tour_id=t.id).count();joined=bool(db.query(ClickerTourParticipant).filter_by(tour_id=t.id,user_id=uid).first());out.append({'id':t.id,'city':t.city,'title':t.title,'venue':t.venue,'price':t.price,'capacity':t.capacity,'participants':n,'status':t.status,'start_at':t.start_at.isoformat() if t.start_at else None,'description':t.description,'joined':joined})
        return j({'tours':out})
    finally:db.close()
async def tour_join(req):
    uid,u=auth(req);d=await req.json();db=SessionLocal()
    try:
        try:request_key=_purchase_request_key(d)
        except ValueError as exc:return j({'error':str(exc)},400)
        try:
            reconcile_bot_purchases(db,int(uid))
        except Exception:
            log.exception('Cannot replay paid tour receipts for uid=%s',uid)
            return j({'error':'Ранее оплаченные покупки восстанавливаются.'},503)
        try:tour_id=int(d.get('tour_id') or 0)
        except (TypeError,ValueError):return j({'error':'Некорректный тур'},400)
        t=db.query(ClickerTour).filter_by(id=tour_id,active=True,status='open').first()
        if not t:return j({'error':'Тур недоступен'},404)
        if db.query(ClickerTourParticipant).filter_by(tour_id=t.id,user_id=uid).first():
            return j({'ok':True,'joined':True})
        a=account(db,uid,u);ban=banned_error(a)
        if ban:return ban
        try:
            receipt=_reserve_bot_purchase(
                db,int(uid),request_key,'tour',str(t.id),int(t.price),1,
                tour_capacity=int(t.capacity))
        except ValueError as exc:return j({'error':str(exc)},409)
        except Exception:
            log.exception('BOT tour reservation failed for uid=%s',uid)
            return j({'error':'Оплата тура временно недоступна.'},503)
        if receipt=='full':return j({'error':'Мест больше нет'},409)
        if receipt is None:return j({'error':'Недостаточно Е на основном балансе SCM Bot'},409)
        try:
            _apply_bot_purchase(db,int(uid),receipt)
        except Exception:
            log.exception('Tour paid but local projection pending uid=%s key=%s',uid,request_key)
            return j({'error':'Место оплачено в SCM Bot, запись восстановится при следующем входе. Е повторно не списываются.',
                      'purchase_pending':True,'request_key':request_key},503)
        return j({'ok':True,'joined':True,'state':payload(db,uid,u)})
    finally:db.close()


def admin_guard(req):
    return auth(req)
MAX_UPLOAD_BYTES=25*1024*1024  # 25 MB for uploads
# Cache public Telegram profile pictures on Bothost's persistent data volume.
AVATAR_CACHE_DIR=os.path.join(
    os.getenv('DATA_DIR') or os.path.join(os.path.dirname(__file__), 'data'),
    'avatars',
)
AVATAR_CACHE_SECONDS=7*24*60*60
AVATAR_MISS_CACHE_SECONDS=5*60
# Ignore files cached by the old partial-stream downloader.
AVATAR_FILE_VERSION='v4'
_AVATAR_FORMATS={
    'jpg':'image/jpeg',
    'png':'image/png',
    'webp':'image/webp',
    'gif':'image/gif',
}
_AVATAR_SIZE_LIMIT=5*1024*1024


def _avatar_image_format(content: bytes):
    """Identify browser-safe image types by signature, not a guessed .jpg suffix.

    JPEG EOI bytes need not be the literal final bytes: some otherwise
    renderable Telegram files have trailing metadata/padding. The fully read
    HTTP body is staged and atomically published before any client sees it.
    """
    if len(content)<64 or len(content)>_AVATAR_SIZE_LIMIT:
        return None
    if content.startswith(bytes((255, 216, 255))):
        return 'jpg'
    if content.startswith(bytes((137, 80, 78, 71, 13, 10, 26, 10))):
        return 'png'
    if content[:4]==b'RIFF' and content[8:12]==b'WEBP':
        return 'webp'
    if content.startswith((b'GIF87a', b'GIF89a')):
        return 'gif'
    return None


def _avatar_cached_response(path, fmt):
    return web.FileResponse(path, headers={
        'Content-Type':_AVATAR_FORMATS[fmt],
        'Cache-Control':'public, max-age=3600',
    })


async def avatar(req):
    """Serve cached Telegram profile photos with a checked image MIME type.

    True photo absence returns 404 for a short interval. Telegram failures
    and unsupported binary data return 503, never a permanent negative cache.
    No credentials or Telegram download URL are recorded in logs.
    """
    try:
        target=int(req.match_info.get('user_id', 0))
    except (TypeError, ValueError):
        return web.Response(status=404)
    if not 0<target<(1<<63) or not BOT_TOKEN:
        return web.Response(status=404)
    try:
        os.makedirs(AVATAR_CACHE_DIR, exist_ok=True)
        miss_path=os.path.join(AVATAR_CACHE_DIR, f'{target}.miss-{AVATAR_FILE_VERSION}')
        for ext in _AVATAR_FORMATS:
            candidate=os.path.join(AVATAR_CACHE_DIR, f'{target}.{AVATAR_FILE_VERSION}.{ext}')
            if not os.path.exists(candidate):
                continue
            try:
                with open(candidate, 'rb') as existing:
                    head=existing.read(16)
                    size=os.fstat(existing.fileno()).st_size
                valid=size>=64 and _avatar_image_format(head + b'\x00'*64)==ext
                fresh=time.time()-os.path.getmtime(candidate)<AVATAR_CACHE_SECONDS
                if valid and fresh:
                    return _avatar_cached_response(candidate, ext)
                os.remove(candidate)
            except FileNotFoundError:
                pass
        # Versioned name bypasses stale .miss files created by previous builds.
        if (os.path.exists(miss_path)
                and time.time()-os.path.getmtime(miss_path)<AVATAR_MISS_CACHE_SECONDS):
            return web.Response(status=404)
        import aiohttp as _aiohttp
        timeout=_aiohttp.ClientTimeout(total=12, connect=4)
        async with _aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(
                f'https://api.telegram.org/bot{BOT_TOKEN}/getUserProfilePhotos',
                params={'user_id':target,'limit':1},
            ) as response:
                if response.status!=200:
                    raise RuntimeError('telegram_photo_lookup_status')
                data=await response.json()
            if not data.get('ok'):
                raise RuntimeError('telegram_photo_lookup_failure')
            photos=(data.get('result') or {}).get('photos') or []
            if not photos:
                with open(miss_path, 'wb'):
                    pass
                return web.Response(status=404)
            file_id=photos[0][-1]['file_id']
            async with session.get(
                f'https://api.telegram.org/bot{BOT_TOKEN}/getFile',
                params={'file_id':file_id},
            ) as response:
                if response.status!=200:
                    raise RuntimeError('telegram_getfile_status')
                file_data=await response.json()
            if not file_data.get('ok'):
                raise RuntimeError('telegram_getfile_failure')
            file_path=(file_data.get('result') or {}).get('file_path')
            if not file_path:
                raise RuntimeError('telegram_getfile_missing_path')
            async with session.get(
                f'https://api.telegram.org/file/bot{BOT_TOKEN}/{file_path}',
            ) as response:
                if response.status!=200:
                    raise RuntimeError('telegram_download_status')
                upstream_mime=response.headers.get('Content-Type', '').split(';',1)[0].lower()
                # aiohttp StreamReader.read(n) is NOT guaranteed to reach
                # EOF. A single read used to save only the first image chunk,
                # causing the truncated-photo strips and rejected JPEG EOI.
                # Drain every chunk until EOF while enforcing a hard size cap.
                content=bytearray()
                async for chunk in response.content.iter_chunked(64*1024):
                    if len(content)+len(chunk)>_AVATAR_SIZE_LIMIT:
                        raise ValueError('Telegram avatar download exceeds size limit')
                    content.extend(chunk)
        fmt=_avatar_image_format(content)
        if not fmt:
            # Safe diagnostic: never log Telegram URLs, file_ids or bot tokens.
            log.warning(
                'avatar invalid image user=%s bytes=%s mime=%s magic=%s',
                target, len(content), upstream_mime[:45], content[:12].hex(),
            )
            return web.Response(status=503, headers={'Retry-After':'60'})
        import tempfile as _tempfile
        dest=os.path.join(AVATAR_CACHE_DIR, f'{target}.{AVATAR_FILE_VERSION}.{fmt}')
        tmp_path=None
        try:
            with _tempfile.NamedTemporaryFile(
                mode='wb', prefix=f'.avatar-{target}-', suffix='.tmp',
                dir=AVATAR_CACHE_DIR, delete=False,
            ) as out:
                tmp_path=out.name
                out.write(content)
            os.replace(tmp_path, dest)
        finally:
            if tmp_path and os.path.exists(tmp_path):
                os.remove(tmp_path)
        try:
            os.remove(miss_path)
        except FileNotFoundError:
            pass
        return _avatar_cached_response(dest, fmt)
    except Exception as exc:
        log.warning('avatar fetch failed for %s (%s)', target, type(exc).__name__)
        return web.Response(status=503, headers={'Retry-After':'60'})


async def admin_dashboard(req):
    uid,_=admin_guard(req);db=SessionLocal()
    try:
        if not is_admin(db,uid):return j({'error':'Forbidden'},403)
        account_ids=[int(x[0]) for x in db.query(ClickerAccount.user_id).all()]
        total_e=0
        bot_session=_bot_db()
        try:
            if account_ids:
                cid=core_chat_id(bot_session)
                bq=bot_session.query(func.coalesce(func.sum(PlusPoint.amount),0)).filter(PlusPoint.receiver_id.in_(account_ids))
                if cid:bq=bq.filter(PlusPoint.chat_id==cid)
                total_e=max(0,int(bq.scalar() or 0))
            bot_ids={int(x[0]) for x in bot_session.query(Participant.user_id).all()} | {int(x[0]) for x in bot_session.query(ChatMember.user_id).distinct().all()}
        finally: bot_session.close()
        today=datetime.utcnow().replace(hour=0,minute=0,second=0,microsecond=0);days=[]
        for i in range(6,-1,-1):
            a=today-timedelta(days=i);b=a+timedelta(days=1);days.append(int(db.query(func.coalesce(func.sum(ClickerTap.tap_count),0)).filter(ClickerTap.created_at>=a,ClickerTap.created_at<b).scalar() or 0))
        all_ids=bot_ids | set(_bot_admin_ids(db)) | set(account_ids)
        clicks_today=int(db.query(func.coalesce(func.sum(ClickerTap.tap_count),0)).filter(ClickerTap.created_at>=today).scalar() or 0)
        return j({'players':len(all_ids),'e_total':total_e,'clicks_today':clicks_today,'tours':db.query(ClickerTour).filter_by(active=True,status='open').count(),'transfers':db.query(ClickerTransfer).count(),'messages':0,'chart':days})
    finally:db.close()
async def admin_users(req):
    """Server-side paginated/searchable user list for the admin panel.

    Only one page is loaded at a time; balances and 30-day activity are
    aggregated for that page instead of scanning every SCM Party user.
    """
    uid,_=admin_guard(req); db=SessionLocal()
    try:
        if not has_perm(db,uid,'users'): return j({'error':'Forbidden'},403)
        try: page=max(1,int(req.query.get('page','1')))
        except Exception: page=1
        try: limit=max(10,min(100,int(req.query.get('limit','25'))))
        except Exception: limit=25
        search=(req.query.get('q') or '').strip()[:100]
        bot_session=_bot_db()
        try:
            q=bot_session.query(Participant)
            if search:
                like=f'%{search}%'
                cond=[Participant.name.ilike(like),Participant.username.ilike(like),Participant.game_nickname.ilike(like),Participant.game_tag.ilike(like)]
                if search.lstrip('-').isdigit(): cond.append(Participant.user_id==int(search))
                q=q.filter(or_(*cond))
            base_total=q.count()
            participants=q.order_by(Participant.id.desc()).offset((page-1)*limit).limit(limit).all()
            participant_ids={int(x.user_id) for x in participants}
            admin_ids=set(_bot_admin_ids(db))
            missing_admin_ids=[]
            if page==1 and admin_ids:
                existing_all={int(x[0]) for x in bot_session.query(Participant.user_id).filter(Participant.user_id.in_(admin_ids)).all()}
                missing_admin_ids=sorted(admin_ids-existing_all)
                if search:
                    like=f'%{search}%'
                    mq=bot_session.query(ChatMember).filter(ChatMember.user_id.in_(missing_admin_ids))
                    cond=[ChatMember.full_name.ilike(like),ChatMember.username.ilike(like)]
                    if search.lstrip('-').isdigit():cond.append(ChatMember.user_id==int(search))
                    matched={int(x.user_id) for x in mq.filter(or_(*cond)).all()}
                    missing_admin_ids=[x for x in missing_admin_ids if x in matched or str(x)==search]
                missing_admin_ids=missing_admin_ids[:max(0,limit-len(participants))]
            ids=[int(x.user_id) for x in participants]+missing_admin_ids
            total=base_total + (len(missing_admin_ids) if page==1 else 0)
            members={}
            if ids:
                for m in bot_session.query(ChatMember).filter(ChatMember.user_id.in_(ids)).order_by(ChatMember.last_seen.desc()).all():
                    members.setdefault(int(m.user_id),m)
            cutoff=(datetime.utcnow()-timedelta(days=30)).strftime('%Y-%m-%d')
            activity=dict(bot_session.query(ChatActivityDaily.user_id,func.coalesce(func.sum(ChatActivityDaily.message_count),0)).filter(ChatActivityDaily.user_id.in_(ids),ChatActivityDaily.date>=cutoff).group_by(ChatActivityDaily.user_id).all()) if ids else {}
            cid=core_chat_id(bot_session)
            bq=bot_session.query(PlusPoint.receiver_id,func.coalesce(func.sum(PlusPoint.amount),0)).filter(PlusPoint.receiver_id.in_(ids)) if ids else None
            if bq is not None and cid: bq=bq.filter(PlusPoint.chat_id==cid)
            balances=dict(bq.group_by(PlusPoint.receiver_id).all()) if bq is not None else {}
            out=[]
            participant_map={int(p.user_id):p for p in participants}
            clicker_accounts={int(a.user_id):a for a in db.query(ClickerAccount).filter(ClickerAccount.user_id.in_(ids)).all()} if ids else {}
            for user_id in ids:
                p=participant_map.get(user_id); m=members.get(user_id); a=clicker_accounts.get(user_id)
                role,perms=get_role_info(db,user_id)
                out.append({'user_id':user_id,'name':(p.name if p else '') or (m.full_name if m else '') or 'Администратор','username':(p.username if p else '') or (m.username if m else '') or '',
                    'tag':(p.game_tag if p else '') or '','e':max(0,int(balances.get(user_id,0) or 0)),'level':int(a.level or 1) if a else 1,
                    'auto':int(a.auto_per_sec or 0) if a else 0,'bot_role':(p.role.value if p is not None and getattr(p,'role',None) else 'user'),'is_admin':is_admin(db,user_id),
                    'is_moderator':role=='moderator','is_super_admin':is_super_admin(db,user_id),'admin_role':role,'admin_perms':sorted(perms) if role=='moderator' else [],
                    'banned':bool(getattr(a,'banned',False)) if a else False,'last_seen':m.last_seen.isoformat() if m and m.last_seen else None,'messages_30d':int(activity.get(user_id,0) or 0)})
            return j({'rows':out,'page':page,'limit':limit,'total':total,'pages':max(1,(total+limit-1)//limit)})
        finally: bot_session.close()
    finally: db.close()
def parse_clicker_admin_integer(value):
    """Accept only an actual JSON integer or a bounded ASCII decimal string."""
    if type(value) is int:
        return value
    if type(value) is str and 1 <= len(value) <= 19 and re.fullmatch(r'[0-9]+', value):
        return int(value)
    raise ValueError("Некорректное целое число")


CLICKER_RESETTABLE_UPGRADES=('click','energy','auto','multiplier')


def reset_clicker_upgrades_for_user(db, target_id, kind='all'):
    """Uninstall only upgrades, never balances, taps, XP or purchases' history."""
    if type(target_id) is not int or not 0<target_id<(1<<63):
        raise ValueError("Некорректный Telegram ID")
    if kind!='all' and kind not in CLICKER_RESETTABLE_UPGRADES:
        raise ValueError("Неизвестный тип улучшения")
    a=db.query(ClickerAccount).filter_by(user_id=target_id).first()
    if a is None:
        raise ValueError("Пользователь ещё не запускал кликер")
    kinds=CLICKER_RESETTABLE_UPGRADES if kind=='all' else (kind,)
    for selected in kinds:
        db.query(ClickerUpgrade).filter_by(user_id=target_id,kind=selected).delete(synchronize_session=False)
        if selected=='click':
            a.click_power=1.0
        elif selected=='energy':
            base=int(setting(db,'max_energy',1000))
            a.max_energy=base
            a.energy=min(max(0,int(a.energy or 0)),base)
        elif selected=='auto':
            a.auto_per_sec=0
            # Prevent backpay from the removed passive generator.
            a.last_income_at=datetime.utcnow()
        elif selected=='multiplier':
            a.multiplier=1
            a.multiplier_expires_at=None
    return {'kinds':list(kinds),'user_id':target_id}


async def admin_user_reset_upgrades(req):
    actor,_=admin_guard(req)
    db=SessionLocal()
    try:
        # The user can never reset their own upgrades through player APIs;
        # administrators may target themselves if they have BOTH rights.
        if not (has_perm(db,actor,'users') and has_perm(db,actor,'settings')):
            return j({'error':'Недостаточно прав для сброса улучшений'},403)
        data=await req.json()
        if not isinstance(data,dict):
            return j({'error':'Некорректные параметры'},400)
        try:
            target=parse_clicker_admin_integer(data.get('user_id'))
            kind=data.get('kind','all')
            if type(kind) is not str:
                raise ValueError('Некорректный тип улучшения')
            result=reset_clicker_upgrades_for_user(db,target,kind)
        except ValueError as exc:
            return j({'error':str(exc)},400)
        log_action(db,actor,'admin_reset_upgrades',
                   detail=f"{target}:{kind}")
        db.commit()
        return j({'ok':True,**result})
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


async def admin_user_adjust(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        # User moderation must not confer authority to mint or withdraw E.
        field=str(d.get('field'))
        permission='payments' if field=='e_balance' else 'users'
        if not has_perm(db,uid,permission):return j({'error':'Forbidden'},403)
        try:
            target=parse_clicker_admin_integer(d.get('user_id'))
            value=parse_clicker_admin_integer(d.get('value'))
        except ValueError:
            return j({'error':'Некорректный ID или значение'},400)
        if not 0 < target < (1 << 63) or not 0 <= value <= (1 << 31)-1:
            return j({'error':'Значение вне допустимого диапазона'},400)
        if field not in {'e_balance','energy','xp'}:return j({'error':'Поле недоступно'},400)
        a=account(db,target)
        if field=='e_balance':
            set_core_balance_atomic(target,value,uid)
            # A subsequent account() sync observes the authoritative BOT adjustment.
        else:
            setattr(a,field,value)
        if field=='xp':level_up(a)
        log_action(db,uid,'admin_user_adjust',detail=f'{target}:{field}={value}');db.commit();return j({'ok':True})
    finally:db.close()
async def admin_user_set_banned(req):
    """Бан/разбан игрока в SCM Clicker - блокирует тапы, чат, личные
    сообщения, подарки и переводы (но не мешает читать своё состояние -
    иначе человек просто увидит "всё сломалось" без объяснений)."""
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'users'):return j({'error':'Forbidden'},403)
        target=int(d.get('user_id'));banned=bool(d.get('banned'))
        if target in ROOT_ADMINS:return j({'error':'Супер-администратора нельзя забанить'},400)
        from models import BotUserBlock
        with _bot_db() as bot_db:
            if bot_db.query(BotUserBlock.id).filter_by(user_id=target).first():
                return j({'error':'Блокировку SCM снимает только её автор в SCM Bot'},403)
        a=account(db,target)
        if bool(a.banned)!=banned:
            if not a.banned:
                regen(db,a)
            # Never pay automatic income for the time spent blocked.
            a.last_energy_at=datetime.utcnow();a.last_income_at=a.last_energy_at
        a.banned=banned
        log_action(db,uid,'admin_user_ban' if banned else 'admin_user_unban',detail=str(target));db.commit()
        return j({'ok':True,'banned':banned})
    finally:db.close()
async def admin_user_set_admin(req):
    """Назначить/снять права администратора или модератора кликера.
    role: 'admin' (полный доступ), 'moderator' (доступ только к perms),
    null/None (снять права полностью). Хранится в Settings.clicker_admin_roles
    (JSON) + человек добавляется/убирается из dynamic_admin_ids, чтобы общий
    гейт is_admin (видимость самой панели) продолжал работать так же, как
    для админов, добавленных через бота. Только супер-админ (ROOT_ADMINS)
    может назначать/снимать - обычный админ или модератор не может менять
    права других (и тем более свои)."""
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not is_super_admin(db,uid):return j({'error':'Только супер-администратор может менять права'},403)
        target=int(d.get('user_id'));role=d.get('role')  # 'admin' | 'moderator' | None
        if target in ROOT_ADMINS:return j({'error':'Супер-администраторов нельзя менять здесь - они заданы в настройках сервера'},400)
        roles=_admin_roles(db)
        bot_session=_bot_db()
        try:
            row=bot_session.query(Settings).filter_by(key='dynamic_admin_ids').first()
            ids={int(x.strip()) for x in (row.value if row and row.value else '').split(',') if x.strip().lstrip('-').isdigit()}
            if role in ('admin','moderator'):
                ids.add(target)
                entry={'role':role}
                if role=='moderator':
                    perms=[p for p in (d.get('perms') or []) if p in ADMIN_PERMS]
                    entry['perms']=perms
                roles[str(target)]=entry
            else:
                ids.discard(target);roles.pop(str(target),None)
            value=','.join(str(x) for x in sorted(ids))
            if row:row.value=value
            else:bot_session.add(Settings(key='dynamic_admin_ids',value=value))
            bot_session.commit()
        except Exception:
            bot_session.rollback();raise
        finally:
            bot_session.close()
        _bot_admin_ids_cache['fetched_at']=0.0  # сбрасываем кэш - изменение прав видно сразу, не через минуту
        _save_admin_roles(db,roles)
        log_action(db,uid,'admin_set_role',detail=f'{target}:{role}');db.commit()
        return j({'ok':True,'role':role})
    finally:db.close()
async def admin_catalog(req):
    uid,_=admin_guard(req);db=SessionLocal()
    try:
        if not is_admin(db,uid):return j({'error':'Forbidden'},403)
        ups=[{'id':x.id,'kind':x.kind,'title':x.title,'base_price':x.base_price,'value':catalog_upgrade_effect(db,x),'inherits_base':click_catalog_inherits_base(x),'description':x.description,'active':x.active} for x in db.query(ClickerUpgradeCatalog).all()];tasks=[{'id':x.id,'title':x.title,'description':x.description,'kind':x.kind,'target':x.target,'reward_e':x.reward_e,'period':x.period,'active':x.active} for x in db.query(ClickerTask).filter(ClickerTask.kind != 'gifts_sent').all()];return j({'upgrades':ups,'tasks':tasks})
    finally:db.close()
async def admin_upgrades(req):
    uid,_=admin_guard(req);db=SessionLocal()
    try:
        if not has_perm(db,uid,'settings'):return j({'error':'Forbidden'},403)
        return j({'upgrades':[{'id':x.id,'kind':x.kind,'title':x.title,'base_price':x.base_price,'value':catalog_upgrade_effect(db,x),'inherits_base':click_catalog_inherits_base(x),'description':x.description,'active':x.active} for x in db.query(ClickerUpgradeCatalog).order_by(ClickerUpgradeCatalog.id)]})
    finally:db.close()
def validated_upgrade_setting(kind,raw):
    """Legacy integer column plus precise decimal click-effect override."""
    effect=upgrade_effect(None,kind,raw)
    if kind=='click':
        amount=Decimal(str(effect))
        return int(amount.to_integral_value(rounding=ROUND_CEILING)),format(amount,'f')
    return int(effect),None


async def admin_upgrade_save(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'settings'):return j({'error':'Forbidden'},403)
        kind=str(d.get('kind','')).strip()
        if kind not in ('click','energy','auto','multiplier'):
            return j({'error':'Неизвестный тип улучшения'},400)
        try:
            price=int(d.get('base_price'))
            if not 1<=price<=10**9:raise ValueError()
            value,decimal_value=validated_upgrade_setting(kind,d.get('value'))
        except (TypeError,ValueError,InvalidOperation):
            return j({'error':'Цена: целое число; эффект клика: 0,01–1000 Е с точностью до сотых, другие эффекты — целые'},400)
        x=db.query(ClickerUpgradeCatalog).filter_by(id=int(d.get('id') or 0)).first()
        if x is None:
            x=ClickerUpgradeCatalog(kind=kind)
            db.add(x)
        elif x.kind!=kind:
            return j({'error':'Нельзя менять тип улучшения'},400)
        x.title=str(d.get('title',''))[:120]
        x.base_price=price
        x.value=1 if kind=='auto' else value
        x.value_decimal=None if kind=='auto' else decimal_value
        x.description=('Одна покупка навсегда: 1 автотап/сек, энергия не расходуется'
                       if kind=='auto' else str(d.get('description',''))[:255])
        x.active=bool(d.get('active',x.active if x.id else True))
        db.commit()
        return j({'ok':True})
    finally:db.close()

async def admin_upgrade_toggle(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'settings'):return j({'error':'Forbidden'},403)
        x=db.query(ClickerUpgradeCatalog).filter_by(id=int(d.get('id'))).first();x.active=not x.active;db.commit();return j({'ok':True,'active':x.active})
    finally:db.close()
async def admin_upgrade_levels(req):
    uid,_=admin_guard(req);kind=req.query.get('kind','');db=SessionLocal()
    try:
        if not has_perm(db,uid,'settings'):return j({'error':'Forbidden'},403)
        rows=db.query(ClickerUpgradeLevel).filter_by(kind=kind).order_by(ClickerUpgradeLevel.level).all()
        return j({'levels':[{'id':x.id,'level':x.level,'price':x.price,'value':upgrade_effect(db,x.kind,x.value,x.value_decimal)} for x in rows]})
    finally:db.close()
async def admin_upgrade_level_save(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'settings'):return j({'error':'Forbidden'},403)
        kind=str(d.get('kind','')).strip()
        if kind not in ('click','energy','auto','multiplier'):
            return j({'error':'Неизвестный тип улучшения'},400)
        try:
            level=int(d.get('level'));price=int(d.get('price'))
            if not 1<=level<=10000 or not 1<=price<=10**9:raise ValueError()
            value,decimal_value=validated_upgrade_setting(kind,d.get('value'))
        except (TypeError,ValueError,InvalidOperation):
            return j({'error':'Проверьте уровень, цену и эффект: клик до сотых Е, остальные целые'},400)
        if kind=='auto':
            return j({'error':'Для автотапа уровни отключены. Можно изменить только стоимость покупки.'},400)
        x=db.query(ClickerUpgradeLevel).filter_by(kind=kind,level=level).first()
        if x is None:
            x=ClickerUpgradeLevel(kind=kind,level=level)
            db.add(x)
        x.price=price
        x.value=value
        x.value_decimal=decimal_value
        db.commit()
        return j({'ok':True})
    finally:db.close()

async def admin_upgrade_level_delete(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'settings'):return j({'error':'Forbidden'},403)
        x=db.query(ClickerUpgradeLevel).filter_by(id=int(d.get('id'))).first()
        if x and x.kind=='auto':
            return j({'error':'У автотапа нет редактируемых уровней'},400)
        if x:db.delete(x);db.commit()
        return j({'ok':True})
    finally:db.close()
CLICKER_EDITABLE_SETTINGS={
    'tap_reward','max_energy','daily_bonus_base','daily_bonus_cap','auto_enabled',
    'energy_regen_seconds','daily_e_cap_tap','daily_e_cap_auto','daily_auto_taps_limit','transfer_commission_percent'
}

async def admin_settings(req):
    uid,_=admin_guard(req);db=SessionLocal()
    try:
        if not has_perm(db,uid,'settings'): return j({'error':'Forbidden'},403)
        # Показываем только реальные настройки Clicker. Исторические/технические
        # ключи (mafia_config, assistant_*, achievement_config и т.п.) могут
        # оставаться в старой БД, но больше не торчат в админке и не могут
        # случайно быть испорчены с этого экрана.
        rows=db.query(ClickerSetting).filter(ClickerSetting.key.in_(CLICKER_EDITABLE_SETTINGS)).all()
        return j({'settings':{x.key:x.value for x in rows}})
    finally:db.close()
async def admin_settings_save(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        forbidden_keys={'github_repo','github_token'}
        incoming=d.get('settings',{}) or {}
        if any(str(k) in forbidden_keys for k in incoming): return j({'error':'Эти настройки недоступны через панель'},400)
        keys=set(incoming.keys())
        payment_keys={'ecash_pay_link','ecash_pay_link_comment','ecash_pay_phone','ecash_pay_bank','ecash_pay_phone_comment','ecash_price_per_unit','ecash_min_amount','ecash_manual_presets','ecash_payment_details'}
        # Экран "Прописка оплаты" тоже сохраняет через этот же эндпоинт - модератору
        # достаточно прав 'payments' для ЭТИХ ключей, полный 'settings' не нужен.
        only_payment_keys=keys and keys.issubset(payment_keys)
        normal_keys=keys and keys.issubset(CLICKER_EDITABLE_SETTINGS)
        allowed=(normal_keys and has_perm(db,uid,'settings')) or (only_payment_keys and has_perm(db,uid,'payments'))
        if not allowed:return j({'error':'Недоступные или технические настройки'},403)
        values={str(k):str(v).strip() for k,v in incoming.items()}
        if 'tap_reward' in values:
            try:
                amount=Decimal(values['tap_reward'].replace(',', '.'))
                if (not amount.is_finite() or amount<Decimal('0.01')
                        or amount>Decimal('1000')
                        or amount!=amount.quantize(Decimal('0.01'))):
                    raise ValueError()
                values['tap_reward']=format(amount, 'f')
            except (ValueError,InvalidOperation):
                return j({'error':'Награда за тап: число от 0,01 до 1000 с точностью до сотых'},400)
        if 'max_energy' in values:
            try:
                m=int(values['max_energy'])
                if not 1<=m<=10000000:raise ValueError()
            except (ValueError,TypeError):
                return j({'error':'Некорректный лимит энергии'},400)
        if 'daily_auto_taps_limit' in values:
            try:
                cap=int(values['daily_auto_taps_limit'])
                if str(cap)!=values['daily_auto_taps_limit'] or not 1<=cap<=100000:
                    raise ValueError()
            except (TypeError,ValueError):
                return j({'error':'Дневной лимит автотапов: целое число от 1 до 100 000'},400)
        for k,v in values.items():
            row=db.query(ClickerSetting).filter_by(key=k).first()
            if not row:db.add(ClickerSetting(key=k,value=v))
            else:row.value=v
        if 'max_energy' in values:
            # Preserve purchased energy upgrades instead of erasing them.
            for a in db.query(ClickerAccount):
                bonus=purchased_upgrade_effect(db,a.user_id,'energy')
                a.max_energy=m+bonus
                a.energy=min(a.energy,a.max_energy)
        db.commit()
        # Сбрасываем кэш настроек СРАЗУ - иначе админ увидит эффект своего
        # изменения только через 30 секунд (время жизни кэша setting()).
        _clicker_settings_cache['fetched_at'] = 0.0
        return j({'ok':True})
    finally:db.close()

async def admin_tours(req):
    uid,_=admin_guard(req);db=SessionLocal()
    try:
        if not has_perm(db,uid,'tours'): return j({'error':'Forbidden'},403)
        return j({'tours':[{'id':x.id,'city':x.city,'title':x.title,'venue':x.venue,'price':x.price,'capacity':x.capacity,'participants':db.query(ClickerTourParticipant).filter_by(tour_id=x.id).count(),'status':x.status,'active':x.active,'description':x.description} for x in db.query(ClickerTour).order_by(ClickerTour.id.desc())]})
    finally:db.close()
async def admin_tour_save(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'tours'):return j({'error':'Forbidden'},403)
        x=db.query(ClickerTour).filter_by(id=int(d.get('id') or 0)).first();kwargs={'city':str(d.get('city')),'title':str(d.get('title')),'venue':str(d.get('venue','')),'price':max(0,int(d.get('price',100))),'capacity':max(1,int(d.get('capacity',100))),'status':str(d.get('status','open')),'description':str(d.get('description',''))}
        if not x:x=ClickerTour(**kwargs);db.add(x)
        else:
            for k,v in kwargs.items():setattr(x,k,v)
        db.commit();return j({'ok':True})
    finally:db.close()
async def admin_tour_toggle(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'tours'): return j({'error':'Forbidden'},403)
        x=db.query(ClickerTour).filter_by(id=int(d.get('id'))).first();x.active=not x.active;db.commit();return j({'ok':True,'active':x.active})
    finally:db.close()
async def admin_tasks(req):
    uid,_=admin_guard(req);db=SessionLocal()
    try:
        if not has_perm(db,uid,'achievements'): return j({'error':'Forbidden'},403)
        return j({'tasks':[{'id':x.id,'title':x.title,'description':x.description,'kind':x.kind,'target':x.target,'reward_e':x.reward_e,'period':x.period,'active':x.active} for x in db.query(ClickerTask).filter(ClickerTask.kind != 'gifts_sent').order_by(ClickerTask.id)]})
    finally:db.close()
async def admin_task_save(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'achievements'):return j({'error':'Forbidden'},403)
        if str(d.get('kind',''))=='gifts_sent':return j({'error':'Задания с подарками отключены'},410)
        task_id=int(d.get('id') or 0);title=str(d.get('title') or '').strip();kind=str(d.get('kind') or 'taps');period=str(d.get('period') or 'daily')
        if not title:return j({'error':'Укажите название задания'},400)
        if kind not in {'taps','tap_gain'}:return j({'error':'Неизвестное условие задания'},400)
        if period not in {'daily','once'}:return j({'error':'Неизвестный период задания'},400)
        x=db.query(ClickerTask).filter_by(id=task_id).first() if task_id else None
        if task_id and not x:return j({'error':'Задание не найдено'},404)
        kwargs={'title':title,'description':str(d.get('description','')),'kind':kind,'target':max(1,int(d.get('target',1))),'reward_e':max(0,int(d.get('reward_e',0))),'period':period}
        if not x:x=ClickerTask(**kwargs);db.add(x)
        else:
            for k,v in kwargs.items():setattr(x,k,v)
        db.commit();return j({'ok':True})
    finally:db.close()
async def admin_task_toggle(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'achievements'): return j({'error':'Forbidden'},403)
        x=db.query(ClickerTask).filter_by(id=int(d.get('id') or 0)).first()
        if not x:return j({'error':'Задание не найдено'},404)
        if x.kind=='gifts_sent':return j({'error':'Задания с подарками отключены'},410)
        x.active=not bool(x.active);db.commit();return j({'ok':True,'active':x.active})
    finally:db.close()
async def admin_security(req):
    uid,_=admin_guard(req);db=SessionLocal()
    try:
        if not has_perm(db,uid,'security'): return j({'error':'Forbidden'},403)
        logs=db.query(ClickerSecurityLog).order_by(ClickerSecurityLog.id.desc()).limit(200).all();return j({'auth':'ON' if BOT_TOKEN else 'NOT_CONFIGURED','operations':db.query(ClickerSecurityLog).count(),'rejected':db.query(ClickerSecurityLog).filter_by(status='rejected').count(),'logs':[{'id':x.id,'user_id':x.user_id,'action':x.action,'status':x.status,'detail':x.detail,'created_at':x.created_at.isoformat()} for x in logs]})
    finally:db.close()
def allowed_miniapp_origins():
    """Only explicitly configured Mini App/API browser origins get credentialed CORS."""
    configured = [
        os.getenv("MINIAPP_URL", ""),
        os.getenv("MINIAPP_API_URL", ""),
        os.getenv("BOTHOST_PUBLIC_URL", ""),
    ]
    configured.extend(x.strip() for x in os.getenv("MINIAPP_ALLOWED_ORIGINS", "").split(","))
    # config.MINIAPP_URL can have a fallback when the environment lacks MINIAPP_URL.
    from config import config as _config
    configured.append(_config.MINIAPP_URL)
    origins = set()
    for raw in configured:
        try:
            parsed = urllib.parse.urlsplit(raw.strip())
            host = (parsed.hostname or "").lower()
            if not host or parsed.username or parsed.password:
                continue
            if parsed.scheme != "https" and not (
                    parsed.scheme == "http" and host in ("localhost", "127.0.0.1", "::1")):
                continue
            origins.add(f"{parsed.scheme}://{parsed.netloc.lower()}")
        except (ValueError, AttributeError):
            continue
    return origins


from collections import deque as _deque

_RATE_BUCKETS = {}
_RATE_SWEEP = 0

def check_api_rate_limit(request, now=None):
    """In-process abuse throttle; key by verified Telegram account or peer IP."""
    global _RATE_SWEEP
    now = time.monotonic() if now is None else now
    path = request.path
    if not path.startswith("/api/"):
        return True
    if path.startswith("/api/avatar/"):
        path = "/api/avatar/*"
    signed = valid_init(request.headers.get("X-Telegram-Init-Data", ""))
    uid = signed["id"] if signed else _session_user(request)
    principal = ("user", uid) if uid else ("peer", request.remote or "unknown")
    key = (principal, path)
    limit = 120 if path == "/api/click" else 60 if request.method == "POST" else 180
    if path in ("/api/client-error", "/api/auth/session"):
        limit = 25
    if path == "/api/avatar/*":
        limit = 150
    times = _RATE_BUCKETS.setdefault(key, _deque())
    while times and now - times[0] >= 60:
        times.popleft()
    if len(times) >= limit:
        return False
    times.append(now)
    _RATE_SWEEP += 1
    if _RATE_SWEEP % 512 == 0 or len(_RATE_BUCKETS) > 10000:
        expired = [bucket for bucket, events in _RATE_BUCKETS.items()
                   if not events or now - events[-1] >= 60]
        for bucket in expired:
            _RATE_BUCKETS.pop(bucket, None)
        if len(_RATE_BUCKETS) > 10000:
            # Only keep recent keys so a flood cannot grow the dictionary forever.
            for bucket in list(_RATE_BUCKETS)[:len(_RATE_BUCKETS) - 10000]:
                _RATE_BUCKETS.pop(bucket, None)
    return True

@web.middleware
async def cors_middleware(request, handler):
    """Restrict origin access and cross-site cookie mutations."""
    # No private uploaded file may be served by the public /assets/ static mount.
    if request.path.startswith(("/assets/private/", "/assets/uploads/private/")):
        raise web.HTTPNotFound()
    origin = request.headers.get("Origin")
    if origin and origin not in allowed_miniapp_origins():
        raise web.HTTPForbidden(text="Untrusted request origin")
    if (request.method in ("POST", "PUT", "PATCH", "DELETE")
            and not origin
            and request.cookies.get(SESSION_COOKIE)
            and not request.headers.get("X-Telegram-Init-Data")
            and not request.headers.get("Authorization")):
        raise web.HTTPForbidden(text="Origin or signed authorization required")
    if request.method == "OPTIONS":
        resp = web.Response(status=204)
    else:
        if not check_api_rate_limit(request):
            raise web.HTTPTooManyRequests(text="Rate limit exceeded", headers={"Retry-After": "5"})
        from db_offload import BackgroundDBBusy
        try:
            resp = await handler(request)
        except BackgroundDBBusy:
            # Admission failed before this DB operation was submitted.
            # Do not retry the HTTP request automatically: earlier steps may
            # already have committed changes.
            resp = web.json_response(
                {"error": "database_busy"}, status=503,
                headers={"Retry-After": "5", "Cache-Control": "no-store"},
            )
        except (OperationalError, SQLAlchemyTimeoutError) as exc:
            # The outcome of a write may be unknown after a disconnect.
            # Return a transient service error, never replay the operation.
            log.warning("SCM_DB_REQUEST_UNAVAILABLE type=%s", type(exc).__name__)
            resp = web.json_response(
                {"error": "database_unavailable"}, status=503,
                headers={"Retry-After": "5", "Cache-Control": "no-store"},
            )
    if request.path.startswith("/api/avatar/") and resp.status == 200:
        # Public profile photos may be browser-cached briefly. 404 and 5xx
        # must not be cached, so they can recover after Telegram API errors.
        resp.headers["Cache-Control"] = "public, max-age=3600"
    elif request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    if origin:
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Vary"] = "Origin"
        resp.headers["Access-Control-Allow-Headers"] = (
            "Content-Type, X-Telegram-Init-Data, Authorization"
        )
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        resp.headers["Access-Control-Allow-Credentials"] = "true"
    return resp

# ===== ОФФЛОАД БЛОКИРУЮЩЕЙ РАБОТЫ С БАЗОЙ В ОТДЕЛЬНЫЕ ПОТОКИ =====
# ПРОБЛЕМА: SQLAlchemy здесь используется СИНХРОННО (db=SessionLocal();
# db.query(...) и т.д.) прямо внутри async-хендлеров aiohttp. Всё - бот,
# Алиса и кликер - работает в ОДНОМ процессе на ОДНОМ event loop. Пока идёт
# синхронный запрос к SQLite, этот единственный поток полностью занят - НИ
# ОДИН другой запрос (даже от другого пользователя, даже к бот-командам)
# не может выполняться в этот момент. Проверено нагрузочным тестом: 60
# "пользователей" по 5 тапов одновременно (300 запросов) - все успешны, но
# среднее время ответа 3 секунды, максимум 4.5 - именно то самое "бот
# ляжет", если в группе станет активнее.
#
# РЕШЕНИЕ: выносим фактическое выполнение каждого обработчика в отдельный
# поток через ThreadPoolExecutor - тогда, пока один запрос ждёт SQLite,
# основной event loop свободен принимать и обслуживать остальные (включая
# сообщения бота и вебхук Алисы). SQLite это позволяет безопасно
# (check_same_thread=False уже настроено в models.py, каждый запрос создаёт
# свою отдельную сессию). Обёртка НЕ требует переписывать все ~170
# обработчиков вручную - подключается на уровне регистрации маршрутов.
import asyncio as _asyncio
from concurrent.futures import ThreadPoolExecutor as _ThreadPoolExecutor
import functools as _functools

def _configured_db_workers():
    """Avoid startup crashes or resource exhaustion from a bad hosting ENV value."""
    try:
        configured = int(os.getenv("CLICKER_DB_WORKERS", "16"))
    except (TypeError, ValueError):
        log.warning("Invalid CLICKER_DB_WORKERS value; using 16 workers")
        return 16
    return max(1, min(64, configured))

from threading import BoundedSemaphore as _BoundedSemaphore
from db_offload import BackgroundDBBusy as _BackgroundDBBusy

_CLICKER_WORKERS = _configured_db_workers()
_DB_EXECUTOR = _ThreadPoolExecutor(max_workers=_CLICKER_WORKERS, thread_name_prefix='scm-clicker-db')
_CLICKER_ADMISSION = _BoundedSemaphore(_CLICKER_WORKERS * 8)
_CLICKER_HTTP_ADMISSION = _BoundedSemaphore(_CLICKER_WORKERS * 8)


async def _submit_clicker_db(operation, *args):
    if not _CLICKER_ADMISSION.acquire(blocking=False):
        raise _BackgroundDBBusy("clicker database capacity exhausted")
    try:
        future = _DB_EXECUTOR.submit(operation, *args)
    except BaseException:
        _CLICKER_ADMISSION.release()
        raise
    future.add_done_callback(lambda _: _CLICKER_ADMISSION.release())
    pending = _asyncio.wrap_future(future)
    try:
        return await _asyncio.shield(pending)
    except _asyncio.CancelledError:
        # Keep caller-owned account/bank locks until the actual worker exits.
        # Cancellation must not replay a possibly committed transaction.
        future.cancel()
        while not pending.done():
            try:
                await _asyncio.shield(pending)
            except _asyncio.CancelledError:
                continue
            except Exception:
                break
        if pending.done() and not pending.cancelled():
            pending.exception()
        raise


# Stripe per-account locks bound to the main aiohttp event loop. Serialize
# competing clicks, bonuses, upgrades and transfers within this worker process.
_USER_LOCKS = [_asyncio.Lock() for _ in range(512)]
# Bank ledger operations already require the same database-wide admission
# lock. Acquire one lightweight async gate BEFORE entering worker threads to
# prevent competing directors/employees from exhausting DB connections or
# deadlocking the bank's shared write transaction on SQLite/PostgreSQL.
_BANK_WRITE_LOCK = _asyncio.Lock()
# Rate-limited slow-request diagnostics; successful rapid tap access logs remain off.
_SLOW_HTTP_LAST_LOG = {}


def _pending_tap_user_ids(limit=8):
    """Oldest distinct users with undelivered E; reads local Clicker DB only."""
    db = SessionLocal()
    try:
        return [int(uid) for (uid,) in (
            db.query(ClickerTapOutbox.user_id)
            .filter(ClickerTapOutbox.delivered_at.is_(None))
            .group_by(ClickerTapOutbox.user_id)
            .order_by(func.min(ClickerTapOutbox.id))
            .limit(limit).all()
        )]
    finally:
        db.close()


def _deliver_pending_taps_for_user(uid):
    """Run under the same per-user lock as HTTP clicks/bonus purchases."""
    db = SessionLocal()
    try:
        return dispatch_pending_tap_credits(db, int(uid), max_events=32)
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _auto_tap_user_ids(limit=16):
    with SessionLocal() as db:
        return [int(uid) for uid, in db.query(ClickerAccount.user_id).filter(
            ClickerAccount.auto_per_sec>0,ClickerAccount.banned.is_(False)
            ).order_by(ClickerAccount.last_income_at.asc()).limit(limit).all()]


def _settle_offline_auto_for_user(uid):
    """Uses the same per-user lane as HTTP taps; outbox posting stays idempotent."""
    from game_profile_access import require_primary_game_profile
    from party_android_recovery_barrier import guard_writes, WriteBarrierError
    with SessionLocal() as db:
        try:
            guard_writes(db.connection(), int(uid), wait=False)
        except WriteBarrierError as exc:
            if str(exc) in ('account_frozen', 'identity_busy'):
                return
            raise
        a=db.query(ClickerAccount).filter_by(user_id=uid).first()
        if not a:
            return
        try:
            require_primary_game_profile(uid)
        except (web.HTTPForbidden,web.HTTPUnauthorized):
            a.last_income_at=datetime.utcnow()
            db.commit()
            return
        regen(db,a)
        level_up(a)
        db.commit()
        dispatch_pending_tap_credits(db,uid,max_events=32)


async def pending_tap_credits_watchdog():
    """Automatically retry saved Clicker -> SCM Bot credits, even after app exit.

    Also settle permanent energy-consuming auto taps for closed Mini Apps.
    Both paths use the HTTP user lane and durable outbox keys.
    """
    while True:
        await _asyncio.sleep(30)
        try:
            loop = _asyncio.get_running_loop()
            ids = await _submit_clicker_db(_pending_tap_user_ids)
            from account_sanction import retry_pending
            await _submit_clicker_db(retry_pending)
            auto_ids=await _submit_clicker_db(_auto_tap_user_ids)
            failures = 0
            for uid in auto_ids:
                async with _USER_LOCKS[uid % len(_USER_LOCKS)]:
                    try:
                        await _submit_clicker_db(_settle_offline_auto_for_user,uid)
                    except _asyncio.CancelledError:
                        raise
                    except Exception:
                        log.exception('CLICKER_AUTO_TAP background settlement failed')
            for uid in ids:
                async with _USER_LOCKS[uid % len(_USER_LOCKS)]:
                    try:
                        await _submit_clicker_db(_deliver_pending_taps_for_user, uid
                        )
                    except _asyncio.CancelledError:
                        raise
                    except Exception:
                        failures += 1
            if failures:
                log.warning('CLICKER_AUTO_SYNC retry_pending_users=%s', failures)
        except _asyncio.CancelledError:
            raise
        except Exception:
            log.exception('CLICKER_AUTO_SYNC background reconciliation error')


def _offload(handler):
    """Оборачивает async-хендлер aiohttp так, чтобы его выполнение (включая
    все блокирующие обращения к SQLite внутри) ушло в отдельный поток, не
    занимая общий event loop бота/Алисы/кликера.

    Тело запроса (req.json()) прогревается ЗДЕСЬ, на основном event loop -
    это единственная часть, которую нельзя переносить в другой поток (она
    привязана к соединению). aiohttp кэширует результат после первого
    чтения, поэтому повторный await req.json() ВНУТРИ самого хендлера (в
    отдельном потоке, в своём же mini event loop) просто вернёт уже готовое
    значение, не трогая транспорт. Проверено отдельным тестом на
    корректность (правильные данные на каждый из параллельных запросов) и
    на реальное распараллеливание (20 запросов по 0.1 сек параллельно -
    0.22 сек вместо 2.0 сек при честной последовательной блокировке)."""
    async def _admitted(req):
        # Multipart readers belong to the aiohttp request event loop.
        # Do not consume uploaded content as JSON or move its stream to another loop.
        if req.path == "/api/admin/upload":
            return await handler(req)
        if req.can_read_body and req.content_type == "application/json":
            if req.content_length is not None and req.content_length > 131072:
                raise web.HTTPRequestEntityTooLarge(max_size=131072, actual_size=req.content_length)
            try:
                data = await req.json()
            except web.HTTPRequestEntityTooLarge:
                raise
            except (ValueError, UnicodeError) as exc:
                raise web.HTTPBadRequest(text="Invalid JSON request body") from exc
            # Every JSON endpoint expects a mapping. Reject scalar/list bodies
            # before handlers access .get() and trigger a server error.
            if not isinstance(data, dict):
                raise web.HTTPBadRequest(text="JSON object required")

        def _run_in_own_loop():
            loop = _asyncio.new_event_loop()
            try:
                return loop.run_until_complete(handler(req))
            finally:
                loop.close()

        current_loop = _asyncio.get_running_loop()
        started_at = current_loop.time()
        signed_user = valid_init(req.headers.get("X-Telegram-Init-Data", ""))
        uid = signed_user["id"] if signed_user else _session_user(req)
        try:
            # Bank GET endpoints only read committed snapshots: do not queue
            # them behind a player's rapid Clicker taps/other money writes.
            # POST endpoints keep exactly the existing serialization and
            # independent DB transaction/wallet idempotency guards.
            is_bank = req.path.startswith('/api/bank/')
            is_bank_read = is_bank and req.method == 'GET'
            if is_bank and req.method == 'POST':
                # Preserve original per-user serialisation as well as the
                # database-side idempotency and ledger transaction locks.
                async with _BANK_WRITE_LOCK:
                    if uid:
                        async with _USER_LOCKS[int(uid) % len(_USER_LOCKS)]:
                            return await _submit_clicker_db(_run_in_own_loop)
                    return await _submit_clicker_db(_run_in_own_loop)
            if uid and not is_bank_read:
                async with _USER_LOCKS[int(uid) % len(_USER_LOCKS)]:
                    return await _submit_clicker_db(_run_in_own_loop)
            return await _submit_clicker_db(_run_in_own_loop)
        finally:
            # The bot already records slow Telegram updates. Measure Clicker
            # separately, including worker-queue and per-user lock wait time.
            # Do not log user IDs, parameters, tokens or successful HTTP bodies.
            elapsed_ms = (current_loop.time()-started_at)*1000
            if elapsed_ms >= 1000 and (
                req.path.startswith('/api/bank/') or req.path in (
                    '/api/click','/api/me','/api/upgrade',
                    '/api/upgrades','/api/leaderboard')):
                now = current_loop.time()
                if now-_SLOW_HTTP_LAST_LOG.get(req.path,-1e12)>=60:
                    _SLOW_HTTP_LAST_LOG[req.path]=now
                    log.warning('%s path=%s duration_ms=%.0f',
                                'SLOW_BANK_API' if req.path.startswith('/api/bank/')
                                else 'SLOW_CLICKER_API', req.path, elapsed_ms)
    @_functools.wraps(handler)
    async def _wrapped(req):
        if not _CLICKER_HTTP_ADMISSION.acquire(blocking=False):
            raise _BackgroundDBBusy("clicker HTTP capacity exhausted")
        try:
            return await _admitted(req)
        finally:
            _CLICKER_HTTP_ADMISSION.release()

    return _wrapped

# Публичный псевдоним - тот же самый offload нужен и для вебхука Алисы
# (bot.py регистрирует его отдельно, не через список routes= выше, но он
# делает ТЕ ЖЕ блокирующие обращения к базе и заслуживает ту же защиту).
offload_db_handler = _offload

def make_app():
    from deployment_checks import readiness_payload, require_schema
    require_schema(engine, Base.metadata)
    app=web.Application(middlewares=[cors_middleware], client_max_size=28*1024*1024)
    initialized = {'clicker': True}
    from party_android_auth import enabled as party_android_enabled, install_routes as install_party_android, install_health_route
    install_health_route(app)
    if party_android_enabled():
        install_party_android(app)
    async def readiness(req):
        result = readiness_payload(initialized)
        result['source_fingerprint'] = os.getenv('SCM_DEPLOY_FINGERPRINT','')
        return j(result, 200 if result['ready'] else 503)
    app.router.add_get('/api/readiness', readiness)
    async def empty_options(_request):
        return web.Response(status=204)
    app.router.add_options('/{path:.*}', empty_options)
    # Telegram/Android WebView probes this on app open; reply with no content
    # instead of logging harmless HTTP 405 errors.
    async def empty_favicon(_request):
        return web.Response(status=204)
    app.router.add_get('/favicon.ico', empty_favicon)
    async def health(_request):
        return j({'ok':True,'service':'scm-clicker','build':'scm-clicker','source_fingerprint':os.getenv('SCM_DEPLOY_FINGERPRINT',''),'bot_username':os.getenv('BOT_USERNAME',''),'miniapp_url':os.getenv('MINIAPP_URL',os.getenv('BOTHOST_PUBLIC_URL',''))})
    app.router.add_get('/api/health', health)
    routes=[
      ('GET','/api/avatar/{user_id}',avatar),('POST','/api/client-error',client_error),('GET','/api/auth/session',auth_session),('GET','/api/me',me),('POST','/api/click',click),('GET','/api/upgrades',upgrades),('POST','/api/upgrade',upgrade),('GET','/api/players',players),('GET','/api/players/profile',player_profile),('POST','/api/bot/sync',sync_to_main_bot),('POST','/api/transfer',peer_transfers_disabled),('GET','/api/leaderboard',leaderboard),('POST','/api/daily-bonus',daily_bonus),('GET','/api/activity',activity_feed),('GET','/api/tasks',tasks),('POST','/api/tasks/claim',task_claim),
      ('GET','/api/admin/dashboard',admin_dashboard),('GET','/api/admin/users',admin_users),('POST','/api/admin/users/adjust',admin_user_adjust),('POST','/api/admin/users/reset-upgrades',admin_user_reset_upgrades),('POST','/api/admin/users/set-admin',admin_user_set_admin),('POST','/api/admin/users/set-banned',admin_user_set_banned),('GET','/api/admin/catalog',admin_catalog),('GET','/api/admin/upgrades',admin_upgrades),('POST','/api/admin/upgrades/save',admin_upgrade_save),('POST','/api/admin/upgrades/toggle',admin_upgrade_toggle),('GET','/api/admin/upgrade-levels',admin_upgrade_levels),('POST','/api/admin/upgrade-levels/save',admin_upgrade_level_save),('POST','/api/admin/upgrade-levels/delete',admin_upgrade_level_delete),('GET','/api/admin/settings',admin_settings),('POST','/api/admin/settings',admin_settings_save),('GET','/api/admin/tasks',admin_tasks),('POST','/api/admin/tasks/save',admin_task_save),('POST','/api/admin/tasks/toggle',admin_task_toggle),('GET','/api/admin/security',admin_security),]
    for method,path,fn in routes:
        # Health, readiness and preflight handlers are registered separately;
        # only the remaining coroutine handlers use the DB offload wrapper.
        wrapped_fn = _offload(fn) if _asyncio.iscoroutinefunction(fn) else fn
        getattr(app.router,f'add_{method.lower()}')(path,wrapped_fn)
    root=os.path.dirname(__file__)
    for sub in ('','private'):
        os.makedirs(os.path.join(root,'assets','uploads',sub),exist_ok=True)
    os.makedirs(os.path.join(root,'assets','avatars'),exist_ok=True)
    app.router.add_static('/assets/',os.path.join(root,'assets'),show_index=False)
    async def index(req):return web.FileResponse(os.path.join(root,'index.html'),headers={'Cache-Control':'no-cache, no-store, must-revalidate'})
    app.router.add_get('/',index)
    app.router.add_get('/index.html',index)
    # Independent roulette Mini App and isolated BOT-authoritative API.
    try:
        from roulette import install_routes
        install_routes(app)
        initialized['roulette'] = True
        log.info("ROULETTE_INIT_OK: routes installed for /roulette and /api/roulette")
    except Exception:
        # Never prevent the production Clicker and SCM Bot from booting if
        # the optional roulette tables/routes fail to initialize.
        log.exception('ROULETTE_INIT_FAILED: optional feature disabled, Clicker remains available')
    try:
        from slots import install_routes as install_slots
        install_slots(app)
        initialized['slots'] = True
        log.info("SLOTS_INIT_OK: /slots and /api/slots installed")
    except Exception:
        log.exception("SLOTS_INIT_FAILED: other games remain available")
    try:
        from poker import install_routes as install_poker
        install_poker(app)
        initialized['poker'] = True
        log.info("POKER_INIT_OK: /poker and /api/poker installed")
    except Exception:
        log.exception("POKER_INIT_FAILED: other games remain available")
    try:
        from bank import install_routes as install_bank
        install_bank(app)
        initialized['bank'] = True
        log.info("BANK_INIT_OK: separate /bank and /api/bank installed")
    except Exception:
        log.exception("BANK_INIT_FAILED: SCM Bank unavailable")
    try:
        from game_contributions import install_routes as install_contributions
        install_contributions(app)
        initialized['contributions'] = True
        log.info("CONTRIBUTIONS_INIT_OK: secured /contributions and /api/contributions installed")
    except Exception:
        log.exception("CONTRIBUTIONS_INIT_FAILED: existing apps remain available")
    return app



