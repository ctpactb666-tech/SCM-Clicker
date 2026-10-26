from __future__ import annotations
import os, json, time, hmac, hashlib, urllib.parse, logging, uuid, mimetypes, re
from decimal import Decimal, InvalidOperation
from datetime import datetime, timedelta
from aiohttp import web
from sqlalchemy import create_engine, Column, Integer, BigInteger, String, Boolean, DateTime, Text, Float, func, inspect, text, case, or_
from sqlalchemy.exc import IntegrityError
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
from models import Base as BotBase, engine as bot_engine, SessionLocal as BotSessionLocal, Participant, PlusPoint, UserRatingStats, SalariedAdmin, Giveaway, GiveawayParticipant, Settings, ChatMember, ChatActivityDaily, ClickerTransferReceipt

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

engine = create_engine(
    CLICKER_DATABASE_URL, connect_args=_clicker_connect_args,
    **({'pool_size': 20, 'max_overflow': 30, 'pool_timeout': 30, 'pool_pre_ping': True} if CLICKER_DATABASE_URL.startswith('postgresql') else {})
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
LEADERBOARD_CACHE_SECONDS = 3600
_LEADERBOARD_CACHE = {}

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
    id=Column(Integer, primary_key=True); kind=Column(String(30), unique=True, nullable=False); title=Column(String(120), nullable=False); base_price=Column(Integer, nullable=False); value=Column(Integer, nullable=False); description=Column(String(255), default=''); active=Column(Boolean, default=True)
class ClickerUpgradeLevel(Base):
    """Настройка КАЖДОГО уровня прокачки отдельно (по просьбе - "настройка по
    уровням, сколько для прокачки на первый уровень и т.д."). Если для
    какого-то уровня нет своей строки здесь - используется старая формула
    (base_price*(level+1), value из каталога), так что уже включённые
    прокачки у игроков не ломаются, если админ ничего не настраивал."""
    __tablename__='clicker_upgrade_levels'
    id=Column(Integer, primary_key=True); kind=Column(String(30), nullable=False, index=True); level=Column(Integer, nullable=False); price=Column(Integer, nullable=False); value=Column(Integer, nullable=False)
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
      'clicker_accounts': {'display_name':'TEXT','username':'TEXT','game_tag':'TEXT','tap_fraction':'REAL','banned':'INTEGER','multiplier_expires_at':'DATETIME'},
      'clicker_gift_purchases': {'recipient_id':'INTEGER','status':'TEXT','currency':'TEXT'},
      'clicker_gift_favorites': {},
      'clicker_gift_catalog': {'currency':'TEXT','preview_url':'TEXT','media_url':'TEXT'},
      'clicker_taps': {'tap_count':'INTEGER NOT NULL DEFAULT 1'},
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
    )
    with engine.begin() as conn:
        for stmt in statements:
            try: conn.execute(text(stmt))
            except Exception: log.exception('Could not create performance index: %s', stmt)
ensure_performance_indexes()

GIFTS=[
 ('bronze_coin','Бронзовая монета',100,'🪙','E'),('silver_coin','Серебряная монета',500,'🥈','E'),('gold_coin','Золотая монета',1000,'🟡','E'),('e_bag','Мешок Е-баллов',2000,'💰','E'),('e_chest','Сундук с E',5000,'🧰','E'),
 ('star','Звезда',750,'⭐','E'),('cup','Кубок',1500,'🏆','E'),('top_like','Топовый лайк',500,'👍','E'),('fire','Огонь',750,'🔥','E'),('diamond','Алмаз',2000,'💎','E'),
 ('rose_bouquet','Букет роз',1000,'💐','E'),('panda','Панда',1200,'🐼','E'),('heart','Сердце',800,'❤️','E'),('rocket','Ракета',1500,'🚀','E'),('fireworks','Фейерверк',2000,'🎆','E')
]
UPGRADES=[('click','Сила клика',2300,1,'+1 E за тап'),('energy','Энергия',3200,100,'+100 макс. энергии'),('auto','Автодобыча',4750,1,'+1 E в минуту'),('multiplier','Множитель',6000,1,'+1 к множителю на 1 час')]
TASKS=[('tap_100','100 кликов','Сделайте 100 кликов','taps',100,100,'daily'),('earn_1000','1000 E кликами','Заработайте 1000 E кликами','tap_gain',1000,250,'daily'),('gift_1','Первый подарок','Отправьте один подарок','gifts_sent',1,100,'once')]

def seed():
    db=SessionLocal()
    try:
        for k,n,p,i,currency in GIFTS:
            row=db.query(ClickerGiftCatalog).filter_by(key=k).first()
            if not row:
                db.add(ClickerGiftCatalog(key=k,name=n,price=p,icon=i,currency=currency,active=True))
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
            # ВАЖНО (баг, который это чинит): раньше строка ниже была
            # раскомментирована и на КАЖДОМ старте бота перезаписывала
            # name/price/icon/currency уже существующего подарка обратно на
            # захардкоженные значения из кода - то есть админ настраивал
            # цену через панель, а после следующего обновления/рестарта
            # бота она молча откатывалась назад. Теперь seed() только
            # ДОБАВЛЯЕТ подарки, которых ещё нет (новые из будущих
            # обновлений кода), но никогда не трогает уже существующие -
            # изменения через админку теперь переживают обновления.
            # else:row.name=n;row.price=p;row.icon=i;row.currency=currency;row.active=True
        for k,t,p,v,d in UPGRADES:
            existing_cat=db.query(ClickerUpgradeCatalog).filter_by(kind=k).first()
            if not existing_cat:
                db.add(ClickerUpgradeCatalog(kind=k,title=t,base_price=p,value=v,description=d))
            elif k=='multiplier' and str(existing_cat.description or '').strip() in ('+1 к множителю','+1 к множителю на 1 час'):
                existing_cat.description='+1 к множителю на 1 час'
        for k,t,d,kind,target,re,period in TASKS:
            if not db.query(ClickerTask).filter_by(title=t).first(): db.add(ClickerTask(title=t,description=d,kind=kind,target=target,reward_e=re,period=period))
        defaults={'tap_reward':'1','max_energy':'1000','daily_bonus_base':'1','daily_bonus_cap':'3','auto_enabled':'true','energy_regen_seconds':'60','daily_e_cap_tap':'4','daily_e_cap_auto':'0','transfer_commission_percent':'30'}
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


def effective_tap_reward(db, account_row, multiplier=1):
    """Live admin threshold plus upgrades, without freezing it in the account.

    Old accounts with click_power below 1 were once initialized from the
    global setting itself; use purchased level count as minimum upgrade count.
    """
    stored=max(0.0, float(account_row.click_power or 1))
    purchased=db.query(ClickerUpgrade).filter_by(user_id=account_row.user_id,kind='click').first()
    levels=max(0,int(purchased.level or 0)) if purchased else 0
    bonus=max(0.0, stored-1.0, float(levels))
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

ADMIN_PERMS={'users','gifts','achievements','payments','security','settings','tours'}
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
    log.error('CLICKER_CLIENT_ERROR kind=%s message=%s stack=%s ua=%s', str(d.get('kind',''))[:40], str(d.get('message',''))[:500], str(d.get('stack',''))[:1500], str(d.get('ua',''))[:300])
    return j({'ok':True})

async def auth_session(req):
    u=valid_init(req.headers.get('X-Telegram-Init-Data',''))
    if not u:
        uid=_session_user(req)
        if uid:
            return j({'ok':True,'user_id':uid,'from':'session'})
        raise web.HTTPUnauthorized(text=json.dumps({'error':'Telegram authorization required'}),content_type='application/json')
    uid=int(u['id']); resp=j({'ok':True,'user_id':uid,'from':'telegram'})
    resp.set_cookie(SESSION_COOKIE,_session_token(uid),max_age=SESSION_TTL,httponly=True,secure=True,samesite='None',path='/')
    return resp

def auth(req):
    u=valid_init(req.headers.get('X-Telegram-Init-Data',''))
    if u:
        uid=int(u['id'])
        return uid,u
    uid=_session_user(req)
    if uid:return uid,{'id':uid}
    raise web.HTTPUnauthorized(text=json.dumps({'error':'Telegram authorization required'}),content_type='application/json')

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
        for key in ('plus_points_chat_id','welcome_chat_id'):
            raw=session.query(Settings).filter_by(key=key).first()
            if raw and str(raw.value).strip().lstrip('-').isdigit(): return int(raw.value)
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
            PlusPoint.reason != 'clicker_tap',  # свои же тап-начисления не считаем "внешними" второй раз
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
    cached = _profile_cache.get(uid)
    if cached and now - cached[1] < _PROFILE_CACHE_TTL:
        return cached[0]
    session = _bot_db()
    try:
        p = session.query(Participant).filter_by(user_id=uid).first()
        if p is not None:
            session.expunge(p)
        _profile_cache[uid] = (p, now)
        return p
    finally:
        session.close()

_profile_cache = {}  # user_id -> (Participant | None, fetched_at)
_PROFILE_CACHE_TTL = 60  # секунд

def account(db,uid,user=None):
    a=db.query(ClickerAccount).filter_by(user_id=uid).first()
    p=profile(db,uid)
    if not a:
        maxe=int(setting(db,'max_energy',1000)); a=ClickerAccount(user_id=uid,e_balance=core_balance(db,uid),max_energy=maxe,energy=maxe,click_power=1.0)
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

def regen(db,a):
    # A blocked Clicker player must not earn passive E/XP merely by viewing
    # their profile. Advancing both clocks prevents back-pay after unblocking.
    if getattr(a, 'banned', False):
        now = datetime.utcnow()
        a.last_energy_at = now
        a.last_income_at = now
        return
    now=datetime.utcnow(); last=a.last_energy_at or now; interval=max(1,int(setting(db,'energy_regen_seconds',1)))
    sec=max(0,int((now-last).total_seconds()))
    if a.energy>=a.max_energy:
        # Энергия и так полная - не копим "долг" по времени, обнуляем точку отсчёта.
        a.last_energy_at=now
    elif sec>=interval:
        ticks=sec//interval
        a.energy=min(a.max_energy,a.energy+ticks)
        # ВАЖНО: двигаем last_energy_at только на количество ЗАСЧИТАННЫХ целых
        # интервалов, а не на "now" целиком - иначе при частом опросе
        # /api/me (раз в 5 сек, а интервал регена обычно больше) остаток
        # секунд до следующей единицы энергии терялся бы на каждом опросе и
        # энергия могла вообще не восстанавливаться в реальности.
        a.last_energy_at=last+timedelta(seconds=ticks*interval)
    # иначе (sec<interval) - НЕ трогаем last_energy_at, чтобы не терять прогресс.
    last_income=a.last_income_at or now; inc_sec=max(0,int((now-last_income).total_seconds()))
    # Автодобыча работает раз в минуту: уровень 1 = 1 E/мин, уровень 2 = 2 E/мин и т.д.
    # Используем уровень прокачки как источник истины, чтобы старые аккаунты,
    # где раньше хранилось +5 E/сек на уровень, автоматически перешли на новую шкалу.
    auto_upgrade=db.query(ClickerUpgrade).filter_by(user_id=a.user_id,kind='auto').first()
    auto_level=int(auto_upgrade.level or 0) if auto_upgrade else 0
    auto_rate_per_min=auto_level if auto_level>0 else (1 if a.auto_per_sec>0 else 0)
    if inc_sec>0 and auto_rate_per_min>0 and setting(db,'auto_enabled','true')!='false':
        minutes=inc_sec//60
        if minutes>0:
            gain_full=minutes*auto_rate_per_min
            # 0 = без дневного лимита. Существующий пользовательский лимит,
            # если администратор его специально задал, продолжает работать.
            # БАГ, который это чинит: раньше "сколько заработано автодоходом
            # сегодня" считалось суммированием PlusPoint (таблица бота) - это
            # работало, пока всё было на одной базе, но перестало отражать
            # реальность после перехода на локальный баланс с выводом по
            # общему балансу SCM Party Bot
            # только при одобрении заявки, а не в реальном времени. Дневной
            # лимит автодохода фактически перестал бы работать. Теперь
            # считаем локально, в самой записи аккаунта.
            today_str=datetime.utcnow().strftime('%Y-%m-%d')
            if a.auto_earned_date!=today_str:
                a.auto_earned_today=0;a.auto_earned_date=today_str
            raw_cap=setting(db,'daily_e_cap_auto','0')
            try: daily_cap_auto=int(raw_cap)
            except (TypeError,ValueError): daily_cap_auto=0
            gain=max(0,gain_full if daily_cap_auto<=0 else min(gain_full,daily_cap_auto-a.auto_earned_today))
            if gain>0:
                # По просьбе Ивана: баллы копятся ЛОКАЛЬНО (мгновенно видны
                # игроку), а в общий счёт бота уходят ТОЛЬКО по заявке на
                # вывод, которую подтверждает админ - не автоматически по
                # балансу бота напрямую.
                credited_auto=int(gain)
                a.e_balance=(a.e_balance or 0)+credited_auto
                if credited_auto>0:
                    core_delta(db,a.user_id,credited_auto,reason='clicker_auto')
                    a.pending_sync_e=0
                    a.last_synced_at=datetime.utcnow()
                a.auto_earned_today=(a.auto_earned_today or 0)+gain
                a.lifetime_clicker_earned=(a.lifetime_clicker_earned or 0)+int(gain)
            a.xp+=gain
            a.last_income_at=last_income+timedelta(seconds=minutes*60)
        # Не теряем секунды до следующей полной минуты.

def level_up(a):
    while a.xp>=a.level*5000:a.xp-=a.level*5000;a.level+=1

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
    db.commit()
    online=db.query(func.count(func.distinct(ClickerTap.user_id))).filter(ClickerTap.created_at>=datetime.utcnow()-timedelta(minutes=5)).scalar() or 0
    regen_interval=max(1,int(setting(db,'energy_regen_seconds',1)))
    auto_enabled=setting(db,'auto_enabled','true')!='false'
    vip_multiplier=1  # VIP-система убрана по просьбе Ивана - см. историю правок
    click_multiplier=active_clicker_multiplier(db, a)
    today_start=datetime.utcnow().replace(hour=0,minute=0,second=0,microsecond=0)
    earned_today=float(db.query(func.coalesce(func.sum(ClickerTap.gain),0)).filter(ClickerTap.user_id==uid,ClickerTap.created_at>=today_start).scalar() or 0)
    # Сколько E игрок реально заработал именно внутри Clicker (тапы + автодобыча).
    # Это отдельная статистика профиля и НЕ XP: раньше карточка "Заработано"
    # показывала a.xp и ошибочно подписывала его как E.
    earned_total=int(a.lifetime_clicker_earned or 0)
    daily_cap=daily_cap_setting(db,'daily_e_cap_tap',4)+max(0,a.click_power-1)
    real_tap_reward=effective_tap_reward(db,a,click_multiplier)*vip_multiplier
    available_tap_reward=round(max(0,min(real_tap_reward,daily_cap-earned_today)),2)
    bot_role=(p.role.value if p and getattr(p,'role',None) else 'pending')
    admin_role,admin_perms_set=get_role_info(db,uid)
    admin=admin_role is not None
    # Профиль Clicker отображает тот же профиль, что и SCM Party Bot.
    # Технические права администратора не подменяют пользовательский статус
    # участника (например, ADMIN не должен превращать 'Ожидает выбора роли'
    # в 'ADMIN').
    role_labels={'pending':'⏳ Ожидает выбора роли','donat':'💳 Донатер','ruby':'💎 Спонсор','guest':'🎲 Приглашенный гость'}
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
    total_taps=db.query(func.coalesce(func.sum(ClickerTap.tap_count),0)).filter_by(user_id=uid).scalar() or 0
    friends_count=db.query(func.count(ClickerFriend.id)).filter_by(user_id=uid).scalar() or 0
    ach_defs=achievement_defs(db)
    ach_unlocked=db.query(func.count(ClickerAchievement.id)).filter_by(user_id=uid).scalar() or 0
    rank_row=db.query(ClickerAccount.user_id,func.row_number().over(order_by=ClickerAccount.xp.desc()).label('rn')).subquery()
    rank=db.query(rank_row.c.rn).filter(rank_row.c.user_id==uid).scalar() or 0
    # Тот же класс бага, что и с active_slot выше - убираем повторный
    # запрос той же самой строки.
    auto_upgrade_row = db.query(ClickerUpgrade).filter_by(user_id=uid,kind='auto').first()
    auto_per_sec_display = auto_upgrade_row.level if auto_upgrade_row else (1 if a.auto_per_sec>0 else 0)
    return {
      'user_id':uid,'name':a.display_name,'tag':a.game_tag,'username':a.username,
      'e':a.e_balance,'xp':a.xp,'level':a.level,'xp_next':a.level*5000,'energy':a.energy,'max_energy':a.max_energy,
      'click_power':a.click_power,'auto_per_sec':auto_per_sec_display,'multiplier':click_multiplier,'multiplier_expires_at':a.multiplier_expires_at.isoformat() if a.multiplier_expires_at else None,'multiplier_seconds_left':max(0,int((a.multiplier_expires_at-datetime.utcnow()).total_seconds())) if a.multiplier_expires_at else 0,'auto_enabled':auto_enabled,
      'total_taps':int(total_taps),'friends_count':int(friends_count),'rank':int(rank),
      'achievements_unlocked':int(ach_unlocked),'achievements_total':len(ach_defs),
      'energy_regen_seconds':regen_interval,'energy_regen_progress':0 if a.energy<a.max_energy else regen_interval,
      'energy_seconds_to_next':0 if a.energy>=a.max_energy else max(0,regen_interval-int((datetime.utcnow()-(a.last_energy_at or datetime.utcnow())).total_seconds())),
      'auto_cycle_seconds':60,'auto_cycle_progress':0,'is_admin':admin,'is_super_admin':is_super_admin(db,uid),'transfer_commission_percent':max(0,min(100,int(setting(db,'transfer_commission_percent',30)))),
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
      'tap_reward':round(real_tap_reward,2),'tap_available':available_tap_reward,'daily_tap_cap':daily_cap,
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
        # Build the profile AFTER replay so the current balance reflects
        # newly recovered E credits instead of showing a stale snapshot.
        state = payload(db,uid,u)
        if isinstance(state,dict):
            state["sync_pending"] = sync_pending
        return j(state)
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
    pending = (db.query(ClickerTapOutbox)
               .filter_by(user_id=user_id, delivered_at=None)
               .order_by(ClickerTapOutbox.id)
               .limit(max_events).all())
    delivered = 0
    for row in pending:
        bot_session = _bot_db()
        try:
            chat_id = core_chat_id(bot_session)
            post_tap_credit_once(
                bot_session, user_id=row.user_id, event_key=row.event_key,
                amount=row.amount, chat_id=chat_id,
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
        if a.energy<=0:return j({'error':'Недостаточно энергии'},409)
        count=min(count,int(a.energy))
        today_start=datetime.utcnow().replace(hour=0,minute=0,second=0,microsecond=0)
        earned_today=float(db.query(func.coalesce(func.sum(ClickerTap.gain),0)).filter(ClickerTap.user_id==uid,ClickerTap.created_at>=today_start).scalar() or 0)
        daily_cap=daily_cap_setting(db,'daily_e_cap_tap',4)+max(0,a.click_power-1)
        gain_each=effective_tap_reward(db,a,active_clicker_multiplier(db,a))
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
        compact={'e':int(a.e_balance or 0),'xp':int(a.xp or 0),'level':int(a.level or 1),'xp_next':int((a.level or 1)*5000),'energy':int(a.energy or 0),'max_energy':int(a.max_energy or 1000),'click_power':float(a.click_power or 1),'tap_reward':round(float(gain_each),2),'tap_available':round(max(0,min(gain_each,float(daily_cap)-(earned_today+total_display))),2),'daily_tap_cap':daily_cap,'earned_today':round(earned_today+total_display,2),'earned_total':int(a.lifetime_clicker_earned or 0),'energy_regen_seconds':regen_interval,'energy_seconds_to_next':0 if a.energy>=a.max_energy else max(0,regen_interval-int((datetime.utcnow()-(a.last_energy_at or datetime.utcnow())).total_seconds()))}
        return j({'ok':True,'count':count,'gain':round(total_display,2),'credited':credited,'sync_pending':sync_pending,'capped':total_display < gain_each*count,'state':compact})
    except Exception as e:
        db.rollback();log.exception('click failed for uid=%s',uid);return j({'error':'Внутренняя ошибка сервера'},500)
    finally:db.close()

def resolve_upgrade_level(db,c,level):
    """Цена/эффект для покупки уровня (level+1) улучшения c. Если админ
    настроил конкретный уровень в ClickerUpgradeLevel - берём его, иначе
    старая формула (совместимость с уже существующими прокачками)."""
    row=db.query(ClickerUpgradeLevel).filter_by(kind=c.kind,level=level+1).first()
    if row:return int(row.price),int(row.value)
    return int(c.base_price*(level+1)),int(c.value)
async def upgrades(req):
    uid,u=auth(req);db=SessionLocal()
    try:
        a=account(db,uid,u);regen(db,a);out=[]
        for c in db.query(ClickerUpgradeCatalog).filter_by(active=True).order_by(ClickerUpgradeCatalog.id):
            r=db.query(ClickerUpgrade).filter_by(user_id=uid,kind=c.kind).first();lvl=r.level if r else 0
            price,value=resolve_upgrade_level(db,c,lvl)
            out.append({'key':c.kind,'title':c.title,'description':c.description,'level':lvl,'price':price,'value':value})
        db.commit();return j({'upgrades':out})
    finally:db.close()
async def upgrade(req):
    uid,u=auth(req);d=await req.json();db=SessionLocal()
    try:
        c=db.query(ClickerUpgradeCatalog).filter_by(kind=str(d.get('kind')),active=True).first()
        if not c:return j({'error':'Улучшение недоступно'},404)
        a=account(db,uid,u);ban=banned_error(a)
        if ban:return ban
        regen(db,a);r=db.query(ClickerUpgrade).filter_by(user_id=uid,kind=c.kind).first();level=r.level if r else 0
        price,value=resolve_upgrade_level(db,c,level)
        if not debit_core_balance_atomic(int(uid),price,'clicker_upgrade'):
            return j({'error':'Недостаточно E'},409)
        if not r:r=ClickerUpgrade(user_id=uid,kind=c.kind,level=0);db.add(r)
        r.level+=1
        if c.kind=='click':a.click_power+=value
        elif c.kind=='energy':a.max_energy+=value;a.energy=min(a.max_energy,a.energy+value)
        elif c.kind=='auto':a.auto_per_sec+=value
        elif c.kind=='multiplier':
            # Множитель — временный буст. Каждая покупка даёт +value к
            # множителю на 1 час. Если буст уже активен, новая покупка
            # увеличивает множитель и добавляет ещё один час к сроку.
            now=datetime.utcnow()
            if a.multiplier_expires_at and a.multiplier_expires_at>now:
                a.multiplier=max(1,int(a.multiplier or 1))+value
                a.multiplier_expires_at=a.multiplier_expires_at+timedelta(hours=1)
            else:
                a.multiplier=1+value
                a.multiplier_expires_at=now+timedelta(hours=1)
        log_action(db,uid,'upgrade_purchase',detail=c.kind);db.commit();return j({'ok':True,'price':price,'state':payload(db,uid,u)})
    finally:db.close()
async def gifts(req):
    uid,u=auth(req);db=SessionLocal()
    try:
        # По просьбе Ивана: премиум-подарки (за E) убраны - показываем
        # игрокам только обычные подарки за баллы "Е". Сами строки премиум-
        # подарков в базе не трогаем (старая история покупок должна
        # остаться читаемой), просто не показываем их для новой покупки.
        account(db,uid,u);rows=db.query(ClickerGiftCatalog).filter_by(active=True,currency='E').order_by(ClickerGiftCatalog.id).all()
        friend_ids=[x.friend_id for x in db.query(ClickerFriend).filter_by(user_id=uid,status='accepted').all()]
        fav=[x.gift_key for x in db.query(ClickerGiftFavorite).filter_by(user_id=uid).all()]
        friend_gifts=[x.gift_key for x in db.query(ClickerGiftPurchase).filter(ClickerGiftPurchase.user_id==uid,ClickerGiftPurchase.recipient_id.in_(friend_ids)).distinct().all()] if friend_ids else []
        return j({'e_balance':core_balance(db,uid),'gifts':[{'key':x.key,'name':x.name,'price':x.price,'icon':x.icon,'currency':'E','type':'ordinary','preview_url':x.preview_url or ''} for x in rows],'friends':friend_ids,'favorites':fav,'friend_gifts':friend_gifts})
    finally:db.close()
async def gift_favorite(req):
    uid,_=auth(req);d=await req.json();key=str(d.get('key','')).strip();db=SessionLocal()
    try:
        if not db.query(ClickerGiftCatalog).filter_by(key=key,active=True).first():return j({'error':'Подарок не найден'},404)
        x=db.query(ClickerGiftFavorite).filter_by(user_id=uid,gift_key=key).first()
        if x: db.delete(x);active=False
        else: db.add(ClickerGiftFavorite(user_id=uid,gift_key=key));active=True
        db.commit();return j({'ok':True,'favorite':active,'favorites':[v.gift_key for v in db.query(ClickerGiftFavorite).filter_by(user_id=uid).all()]})
    finally:db.close()
async def gift_buy(req):
    uid,u=auth(req);d=await req.json();db=SessionLocal()
    try:
        g=db.query(ClickerGiftCatalog).filter_by(key=str(d.get('key')),active=True).first();
        if not g:return j({'error':'Подарок не найден'},404)
        recipient=int(d.get('recipient_id') or 0);ruser=profile(db,recipient) if recipient else None
        if not ruser:return j({'error':'Укажите реального получателя'},400)
        if recipient==uid:return j({'error':'Нельзя подарить самому себе'},400)
        a=account(db,uid,u);ban=banned_error(a)
        if ban:return ban
        currency=g.currency or 'E'
        # По просьбе Ивана: премиум-подарки (за E) убраны - валюты,
        # кроме "Е", больше не поддерживаются на покупку (даже если старая
        # запись подарка в каталоге как-то ещё помечена E).
        if currency!='E':return j({'error':'Этот подарок больше недоступен'},410)
        if not debit_core_balance_atomic(int(uid),int(g.price),'gift_purchase'):
            return j({'error':'Недостаточно E-баллов'},409)
        db.add(ClickerGiftPurchase(user_id=uid,recipient_id=recipient,gift_key=g.key,price=g.price,currency=currency));
        log_activity(db,recipient,'🎁',f'Получил «{g.name}» от {a.display_name or "игрока"}')
        log_activity(db,uid,'🎁',f'Отправил «{g.name}»')
        db.commit()
        return j({'ok':True,'e_balance':core_balance(db,uid),'currency':currency,'state':payload(db,uid,u)})
    finally:db.close()
async def gift_history(req):
    uid,_=auth(req);db=SessionLocal()
    try:
        rows=db.query(ClickerGiftPurchase).filter(ClickerGiftPurchase.currency=='E').filter((ClickerGiftPurchase.user_id==uid)|(ClickerGiftPurchase.recipient_id==uid)).order_by(ClickerGiftPurchase.id.desc()).limit(100).all()
        keys={x.gift_key for x in rows}; currencies={}
        if keys: currencies={x.key:x.currency for x in db.query(ClickerGiftCatalog).filter(ClickerGiftCatalog.key.in_(keys)).all()}
        return j({'rows':[{'id':x.id,'sender':x.user_id,'recipient':x.recipient_id,'gift_key':x.gift_key,'price':x.price,'currency':getattr(x,'currency',None) or 'E','created_at':x.created_at.isoformat()} for x in rows]})
    finally:db.close()
async def friends(req):
    uid,_=auth(req);db=SessionLocal()
    try:
        rows=db.query(ClickerFriend).filter_by(user_id=uid,status='accepted').all();out=[]
        for x in rows:
            p=profile(db,x.friend_id);out.append({'user_id':x.friend_id,'name':p.name if p else str(x.friend_id),'username':p.username if p else ''})
        return j({'friends':out})
    finally:db.close()

async def players(req):
    """Paginated public player directory. Admins/moderators are deliberately
    excluded from all public Clicker lists. Search is server-side, so mobile
    clients never download the entire user base.
    """
    uid,_=auth(req); db=SessionLocal()
    try:
        try: page=max(1,int(req.query.get('page','1')))
        except Exception: page=1
        try: limit=max(10,min(50,int(req.query.get('limit','25'))))
        except Exception: limit=25
        qtext=str(req.query.get('q') or '').strip()[:100]
        excluded=hidden_staff_ids(db)
        q=db.query(ClickerAccount).filter(ClickerAccount.banned.is_(False))
        if excluded: q=q.filter(~ClickerAccount.user_id.in_(excluded))
        if qtext:
            like=f'%{qtext}%'
            cond=[ClickerAccount.display_name.ilike(like),ClickerAccount.username.ilike(like),ClickerAccount.game_tag.ilike(like)]
            if qtext.lstrip('-').isdigit(): cond.append(ClickerAccount.user_id==int(qtext))
            q=q.filter(or_(*cond))
        total=q.count()
        rows=q.order_by(ClickerAccount.display_name.asc(),ClickerAccount.user_id.asc()).offset((page-1)*limit).limit(limit).all()
        out=[{'user_id':a.user_id,'name':a.display_name or 'Игрок','username':a.username or '',
              'tag':a.game_tag or '','level':int(a.level or 1),'e':int(a.e_balance or 0)} for a in rows]
        return j({'users':out,'page':page,'limit':limit,'total':total,'pages':max(1,(total+limit-1)//limit)})
    finally: db.close()
async def player_profile(req):
    """Публичный профиль другого игрока: уровень, полученные достижения и
    подарки-витрина (последние полученные) - для раздела 'Игроки', плюс
    кнопка 'Написать' там же ведёт в личные сообщения с этим игроком."""
    uid,_=auth(req);other=int(req.query.get('user_id') or 0)
    if not other:return j({'error':'Некорректный пользователь'},400)
    db=SessionLocal()
    try:
        if other in hidden_staff_ids(db): return j({'error':'Игрок не найден'},404)
        a=db.query(ClickerAccount).filter_by(user_id=other).first()
        if not a:return j({'error':'Игрок не найден'},404)
        defs=achievement_defs(db)
        got={x.key for x in db.query(ClickerAchievement).filter_by(user_id=other)}
        ach=[{'key':x['key'],'title':x['title'],'icon':x.get('icon','⭐')} for x in defs if x['key'] in got]
        catalog={c.key:c for c in db.query(ClickerGiftCatalog).all()}
        gift_rows=db.query(ClickerGiftPurchase).filter_by(recipient_id=other,currency='E').order_by(ClickerGiftPurchase.id.desc()).limit(30).all()
        gifts_out=[{'key':g.gift_key,'name':(catalog[g.gift_key].name if g.gift_key in catalog else g.gift_key),'icon':(catalog[g.gift_key].icon if g.gift_key in catalog else '🎁'),'currency':'E','type':'ordinary','preview_url':(catalog[g.gift_key].preview_url or '') if g.gift_key in catalog else '','media_url':(catalog[g.gift_key].media_url or '') if g.gift_key in catalog else ''} for g in gift_rows]
        total_taps=db.query(func.coalesce(func.sum(ClickerTap.tap_count),0)).filter_by(user_id=other).scalar() or 0
        friends_count=db.query(func.count(ClickerFriend.id)).filter_by(user_id=other,status='accepted').scalar() or 0
        rank_row=db.query(ClickerAccount.user_id,func.row_number().over(order_by=ClickerAccount.xp.desc()).label('rn')).subquery()
        rank=db.query(rank_row.c.rn).filter(rank_row.c.user_id==other).scalar() or 0
        is_online=bool(db.query(ClickerTap).filter(ClickerTap.user_id==other,ClickerTap.created_at>=datetime.utcnow()-timedelta(minutes=5)).first())
        # Статус дружбы между смотрящим (uid) и профилем (other): friends -
        # обе строки accepted; pending_out - uid уже отправил заявку, ждёт;
        # pending_in - other отправил uid заявку, надо ответить; none - ничего.
        friend_status='none'
        if other!=uid:
            mine=db.query(ClickerFriend).filter_by(user_id=uid,friend_id=other).first()
            theirs=db.query(ClickerFriend).filter_by(user_id=other,friend_id=uid).first()
            if mine and mine.status=='accepted':friend_status='friends'
            elif mine and mine.status=='pending':friend_status='pending_out'
            elif theirs and theirs.status=='pending':friend_status='pending_in'
        likes=db.query(func.count(ClickerVote.id)).filter_by(target_id=other,value=1).scalar() or 0
        dislikes=db.query(func.count(ClickerVote.id)).filter_by(target_id=other,value=-1).scalar() or 0
        my_vote_row=db.query(ClickerVote).filter_by(voter_id=uid,target_id=other).first()
        subscribers_count=db.query(func.count(ClickerSubscription.id)).filter_by(target_id=other).scalar() or 0
        is_subscribed=bool(db.query(ClickerSubscription).filter_by(subscriber_id=uid,target_id=other).first())
        return j({'user_id':other,'name':a.display_name or f'User {other}','username':a.username or '','tag':a.game_tag or '','level':a.level,'xp':a.xp,'achievements':ach,'gifts':gifts_out,
                  'total_taps':int(total_taps),'friends_count':int(friends_count),'rank':int(rank),'online':is_online,
                  'achievements_unlocked':len(ach),'achievements_total':len(defs),
                  'friend_status':friend_status,'likes':int(likes),'dislikes':int(dislikes),'my_vote':int(my_vote_row.value) if my_vote_row else 0,
                  'subscribers_count':int(subscribers_count),'is_subscribed':is_subscribed})
    finally:db.close()


VOICE_UPLOAD_EXT={'.webm','.ogg','.oga','.mp3','.m4a','.wav'}
VOICE_UPLOAD_DIR=os.path.join(os.path.dirname(__file__),'assets','uploads','voice')
async def voice_upload(req):
    """Голосовое сообщение (запись с микрофона) для общего/личных чатов
    Mini App - по последней просьбе доступно ТОЛЬКО админам."""
    uid,u=auth(req)
    db=SessionLocal()
    try:
        if not is_admin(db,uid):return j({'error':'Голосовые сообщения в чате доступны только администраторам'},403)
    finally:db.close()
    reader=await req.multipart()
    field=await reader.next()
    if field is None or field.name!='file':return j({'error':'Файл не передан'},400)
    ext=os.path.splitext(field.filename or '')[1].lower() or '.webm'
    if ext not in VOICE_UPLOAD_EXT:return j({'error':'Недопустимый формат голосового сообщения'},400)
    os.makedirs(VOICE_UPLOAD_DIR,exist_ok=True)
    fname=f"{uuid.uuid4().hex}{ext}"
    fpath=os.path.join(VOICE_UPLOAD_DIR,fname)
    size=0;MAX=8*1024*1024
    with open(fpath,'wb') as f:
        while True:
            chunk=await field.read_chunk(65536)
            if not chunk:break
            size+=len(chunk)
            if size>MAX:
                f.close();os.remove(fpath)
                return j({'error':'Голосовое слишком длинное (максимум 8 МБ)'},400)
            f.write(chunk)
    return j({'ok':True,'url':f'/assets/uploads/voice/{fname}'})

async def add_friend(req):
    """По просьбе - заявка в друзья, а не мгновенное добавление: создаётся
    ОДНА строка (uid -> target) со status='pending', получателю уходит
    уведомление со ссылкой на профиль отправителя, чтобы он мог принять
    или отклонить. Обе стороны становятся друзьями только после friend_respond."""
    uid,u=auth(req);d=await req.json();target=str(d.get('username','')).lstrip('@');db=SessionLocal()
    try:
        bot_session=_bot_db()
        try:
            p=bot_session.query(Participant).filter(Participant.username.ilike(target)).first()
            if p is not None: bot_session.expunge(p)
        finally:
            bot_session.close()
        if not p or p.user_id==uid:return j({'error':'Пользователь не найден'},404)
        other=p.user_id
        mine=db.query(ClickerFriend).filter_by(user_id=uid,friend_id=other).first()
        if mine and mine.status=='accepted':return j({'error':'Вы уже друзья'},409)
        if mine and mine.status=='pending':return j({'error':'Заявка уже отправлена, ждите ответа'},409)
        theirs=db.query(ClickerFriend).filter_by(user_id=other,friend_id=uid).first()
        if theirs and theirs.status=='pending':
            # У получателя уже висит встречная заявка от нас же - не дублируем,
            # это тот же случай что и "заявка уже отправлена".
            return j({'error':'Заявка уже отправлена, ждите ответа'},409)
        db.add(ClickerFriend(user_id=uid,friend_id=other,status='pending'))
        db.commit();return j({'ok':True,'status':'pending'})
    finally:db.close()
async def friend_pending(req):
    """Входящие заявки в друзья, ожидающие ответа текущего игрока."""
    uid,_=auth(req);db=SessionLocal()
    try:
        rows=db.query(ClickerFriend).filter_by(friend_id=uid,status='pending').order_by(ClickerFriend.id.desc()).all();out=[]
        for x in rows:
            p=profile(db,x.user_id);a=db.query(ClickerAccount).filter_by(user_id=x.user_id).first()
            out.append({'user_id':x.user_id,'name':(a.display_name if a else None) or (p.name if p else str(x.user_id)),'username':(a.username if a else None) or (p.username if p else '')})
        return j({'pending':out})
    finally:db.close()
async def friend_respond(req):
    uid,u=auth(req);d=await req.json();other=int(d.get('user_id') or 0);accept=bool(d.get('accept'))
    if not other:return j({'error':'Некорректный пользователь'},400)
    db=SessionLocal()
    try:
        incoming=db.query(ClickerFriend).filter_by(user_id=other,friend_id=uid,status='pending').first()
        if not incoming:return j({'error':'Заявка не найдена (возможно, уже обработана)'},404)
        if accept:
            incoming.status='accepted'
            reverse=db.query(ClickerFriend).filter_by(user_id=uid,friend_id=other).first()
            if reverse:reverse.status='accepted'
            else:db.add(ClickerFriend(user_id=uid,friend_id=other,status='accepted'))
        else:
            db.delete(incoming)
        db.commit();return j({'ok':True})
    finally:db.close()
async def friend_remove(req):
    """Удалить из друзей ИЛИ отменить свою исходящую заявку - убирает
    записи в обе стороны, каким бы ни был текущий статус."""
    uid,_=auth(req);d=await req.json();other=int(d.get('user_id') or 0)
    if not other:return j({'error':'Некорректный пользователь'},400)
    db=SessionLocal()
    try:
        db.query(ClickerFriend).filter(((ClickerFriend.user_id==uid)&(ClickerFriend.friend_id==other))|((ClickerFriend.user_id==other)&(ClickerFriend.friend_id==uid))).delete(synchronize_session=False)
        db.commit();return j({'ok':True})
    finally:db.close()
async def rate_player(req):
    """Лайк/дизлайк аккаунта - без подтверждения, в отличие от друзей.
    value: 1 (лайк), -1 (дизлайк), 0 (убрать свой голос)."""
    uid,u=auth(req);d=await req.json();other=int(d.get('user_id') or 0);value=int(d.get('value',0))
    if not other or other==uid:return j({'error':'Некорректный пользователь'},400)
    if value not in (1,-1,0):return j({'error':'Некорректное значение'},400)
    db=SessionLocal()
    try:
        row=db.query(ClickerVote).filter_by(voter_id=uid,target_id=other).first()
        if value==0:
            if row:db.delete(row)
        else:
            if row:row.value=value
            else:db.add(ClickerVote(voter_id=uid,target_id=other,value=value))
        db.commit()
        likes=db.query(func.count(ClickerVote.id)).filter_by(target_id=other,value=1).scalar() or 0
        dislikes=db.query(func.count(ClickerVote.id)).filter_by(target_id=other,value=-1).scalar() or 0
        return j({'ok':True,'likes':int(likes),'dislikes':int(dislikes),'my_vote':value})
    finally:db.close()
async def toggle_subscribe(req):
    uid,u=auth(req);d=await req.json();other=int(d.get('user_id') or 0);sub=bool(d.get('subscribe'))
    if not other or other==uid:return j({'error':'Некорректный пользователь'},400)
    db=SessionLocal()
    try:
        row=db.query(ClickerSubscription).filter_by(subscriber_id=uid,target_id=other).first()
        if sub and not row:
            db.add(ClickerSubscription(subscriber_id=uid,target_id=other))
        elif not sub and row:
            db.delete(row)
        db.commit()
        subscribers_count=db.query(func.count(ClickerSubscription.id)).filter_by(target_id=other).scalar() or 0
        return j({'ok':True,'is_subscribed':sub,'subscribers_count':int(subscribers_count)})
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
    if dialect == "postgresql":
        bot_session.execute(text("SELECT pg_advisory_xact_lock(:uid)"), {"uid": user_id})
    elif dialect == "sqlite":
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
async def leaderboard(req):
    uid,_=auth(req)
    period=req.query.get('period','week')
    if period not in ('week','month','all'): period='week'
    now=time.time(); cached=_LEADERBOARD_CACHE.get(period)
    if cached and now-cached['ts'] < LEADERBOARD_CACHE_SECONDS:
        ranked=cached['rows']; me_row=next((dict(x) for x in ranked if x['user_id']==uid),None)
        if me_row: me_row['is_me']=True
        return j({'rows':ranked,'me':me_row,'cached_for_seconds':LEADERBOARD_CACHE_SECONDS})

    db=SessionLocal()
    try:
        excluded=hidden_staff_ids(db)
        vals=[]
        if period=='all':
            rows=db.query(ClickerAccount).filter(ClickerAccount.banned.is_(False)).all()
            rows=[a for a in rows if a.user_id not in excluded]
            ids=[int(a.user_id) for a in rows]
            balances={}
            if ids:
                bot_session=_bot_db()
                try:
                    cid=core_chat_id(bot_session)
                    bq=bot_session.query(PlusPoint.receiver_id,func.coalesce(func.sum(PlusPoint.amount),0)).filter(PlusPoint.receiver_id.in_(ids))
                    if cid: bq=bq.filter(PlusPoint.chat_id==cid)
                    balances={int(k):max(0,int(v or 0)) for k,v in bq.group_by(PlusPoint.receiver_id).all()}
                finally: bot_session.close()
            vals=[(a,int(a.xp or 0),balances.get(int(a.user_id),int(a.e_balance or 0))) for a in rows]
            vals.sort(key=lambda t:(t[2],t[1]),reverse=True)
        else:
            since={'week':datetime.utcnow()-timedelta(days=7),'month':datetime.utcnow()-timedelta(days=30)}[period]
            q=db.query(ClickerTap.user_id,func.sum(ClickerTap.gain)).filter(ClickerTap.created_at>=since).group_by(ClickerTap.user_id).order_by(func.sum(ClickerTap.gain).desc()).limit(150).all()
            ids=[int(u) for u,_ in q if int(u) not in excluded]
            accounts={int(a.user_id):a for a in db.query(ClickerAccount).filter(ClickerAccount.user_id.in_(ids)).all()} if ids else {}
            for u,v in q:
                u=int(u)
                if u in excluded: continue
                a=accounts.get(u)
                if a and not a.banned:
                    period_e=int(v or 0); vals.append((a,period_e,period_e))
        out=[]
        for i,(a,xp,e) in enumerate(vals[:100],1):
            out.append({'position':i,'user_id':a.user_id,'name':a.display_name or 'Игрок','username':a.username or '',
                        'tag':a.game_tag or '','level':int(a.level or 1),'xp':xp,'e':e})
        _LEADERBOARD_CACHE[period]={'ts':now,'rows':out}
        me_row=next((dict(x) for x in out if x['user_id']==uid),None)
        if me_row: me_row['is_me']=True
        # Staff accounts intentionally have no public `me` row either.
        return j({'rows':out,'me':me_row,'cached_for_seconds':LEADERBOARD_CACHE_SECONDS})
    finally: db.close()

async def daily_bonus(req):
    uid,u=auth(req);db=SessionLocal()
    try:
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
        r.streak=r.streak+1 if r.last_claim and (now-r.last_claim).total_seconds()<172800 else 1;base=int(setting(db,'daily_bonus_base',1));cap=int(setting(db,'daily_bonus_cap',30));reward=min(cap,base*r.streak);core_delta(db,uid,reward,reason='daily_bonus');a.xp+=reward;level_up(a);r.last_claim=now
        log_activity(db,uid,'🎁',f'Собрал ежедневный бонус +{int(reward)} E (серия {r.streak})')
        db.commit();return j({'ok':True,'reward':reward,'streak':r.streak,'state':payload(db,uid,u)})
    finally:db.close()

def achievement_defs(db):
    raw=setting(db,'achievement_config','')
    if raw:
        try:
            result=json.loads(raw)
            if isinstance(result,list):return [x for x in result if isinstance(x,dict) and x.get('condition')!='gifts']
        except (ValueError,TypeError):pass
    return [{'key':'guest','title':'Гость без очереди','description':'Привилегия за 100 E','cost':100,'condition':'balance','target':100,'icon':'⭐'},{'key':'click_100k','title':'Король кликов','description':'100 000 E кликами','cost':0,'condition':'tap_gain','target':100000,'icon':'🏆'}]
async def achievements(req):
    uid,u=auth(req);db=SessionLocal()
    try:
        a=account(db,uid,u);tap=db.query(func.coalesce(func.sum(ClickerTap.gain),0)).filter_by(user_id=uid).scalar() or 0;gift=db.query(ClickerGiftPurchase).filter_by(user_id=uid).count();defs=achievement_defs(db);got={x.key for x in db.query(ClickerAchievement).filter_by(user_id=uid)};out=[]
        for x in defs:
            val={'balance':a.e_balance,'tap_gain':int(tap),'gifts':gift}.get(x.get('condition'),0);out.append({**x,'value':val,'received':x['key'] in got})
        return j({'achievements':out})
    finally:db.close()
async def achievement_activate(req):
    uid,u=auth(req);d=await req.json();key=str(d.get('key'));db=SessionLocal()
    try:
        x=next((a for a in achievement_defs(db) if a['key']==key),None)
        if not x:return j({'error':'Достижение не найдено'},404)
        if db.query(ClickerAchievement).filter_by(user_id=uid,key=key).first():return j({'error':'Уже получено'},409)
        a=account(db,uid,u);ban=banned_error(a)
        if ban:return ban
        tap=db.query(func.coalesce(func.sum(ClickerTap.gain),0)).filter_by(user_id=uid).scalar() or 0;gift=db.query(ClickerGiftPurchase).filter_by(user_id=uid).count();val={'balance':a.e_balance,'tap_gain':int(tap),'gifts':gift}.get(x['condition'],0)
        if val<int(x['target']):return j({'error':'Условие не выполнено'},409)
        cost=int(x.get('cost',0))
        if cost:
            if not debit_core_balance_atomic(int(uid),cost,'achievement_activate'):
                return j({'error':'Недостаточно E'},409)
        db.add(ClickerAchievement(user_id=uid,key=key))
        log_activity(db,uid,x.get('icon','⭐'),f'Открыл достижение «{x["title"]}»')
        if key=='guest':
            # "Гость без очереди" - реальное назначение роли/списание мест
            # происходит ТОЛЬКО в самом боте (там же, где и обычная запись
            # гостем за баллы) - тут мы просто направляем игрока туда, чтобы
            # не дублировать проверку лимита мест в двух местах и не
            # разойтись с ней. Достижение сбрасывается заново при каждом
            # новом открытии сбора - см. mark_collection_opened в handlers.py.
            pass
        db.commit();return j({'ok':True,'state':payload(db,uid,u)})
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
        a=account(db,uid,u);today=datetime.utcnow().strftime('%Y-%m-%d');taps=int(db.query(func.coalesce(func.sum(ClickerTap.tap_count),0)).filter_by(user_id=uid).filter(ClickerTap.created_at>=datetime.utcnow()-timedelta(days=1)).scalar() or 0);gifts=db.query(ClickerGiftPurchase).filter_by(user_id=uid).filter(ClickerGiftPurchase.created_at>=datetime.utcnow()-timedelta(days=1)).count();gain=db.query(func.coalesce(func.sum(ClickerTap.gain),0)).filter(ClickerTap.user_id==uid,ClickerTap.created_at>=datetime.utcnow()-timedelta(days=1)).scalar() or 0;out=[]
        for t in db.query(ClickerTask).filter_by(active=True).filter(ClickerTask.kind != 'gifts_sent').all():
            val={'taps':taps,'tap_gain':int(gain),'gifts_sent':gifts}.get(t.kind,0);period=today if t.period=='daily' else 'once';claimed=bool(db.query(ClickerTaskClaim).filter_by(task_id=t.id,user_id=uid,period_key=period).first());out.append({'id':t.id,'title':t.title,'description':t.description,'progress':val,'target':t.target,'reward_e':t.reward_e,'claimed':claimed})
        return j({'tasks':out})
    finally:db.close()
async def task_claim(req):
    uid,u=auth(req);d=await req.json();db=SessionLocal()
    try:
        t=db.query(ClickerTask).filter_by(id=int(d.get('task_id')),active=True).first();
        if not t:return j({'error':'Задание не найдено'},404)
        if t.kind=='gifts_sent':return j({'error':'Задание с подарками больше не доступно'},410)
        a=account(db,uid,u);ban=banned_error(a)
        if ban:return ban
        period=datetime.utcnow().strftime('%Y-%m-%d') if t.period=='daily' else 'once'
        if db.query(ClickerTaskClaim).filter_by(task_id=t.id,user_id=uid,period_key=period).first():return j({'error':'Уже получено'},409)
        if t.kind=='taps':val=int(db.query(func.coalesce(func.sum(ClickerTap.tap_count),0)).filter_by(user_id=uid).filter(ClickerTap.created_at>=datetime.utcnow()-timedelta(days=1)).scalar() or 0)
        elif t.kind=='tap_gain':val=db.query(func.coalesce(func.sum(ClickerTap.gain),0)).filter(ClickerTap.user_id==uid,ClickerTap.created_at>=datetime.utcnow()-timedelta(days=1)).scalar() or 0
        else:val=db.query(ClickerGiftPurchase).filter_by(user_id=uid).count()
        if val<t.target:return j({'error':'Задание ещё не выполнено'},409)
        if t.reward_e:core_delta(db,uid,t.reward_e,reason='task_reward');a.xp+=t.reward_e
        db.add(ClickerTaskClaim(task_id=t.id,user_id=uid,period_key=period));level_up(a)
        log_activity(db,uid,'✅',f'Выполнил задание «{t.title}»')
        db.commit();return j({'ok':True,'state':payload(db,uid,u)})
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
        t=db.query(ClickerTour).filter_by(id=int(d.get('tour_id')),active=True,status='open').first();
        if not t:return j({'error':'Тур недоступен'},404)
        if db.query(ClickerTourParticipant).filter_by(tour_id=t.id,user_id=uid).first():return j({'ok':True,'joined':True})
        if db.query(ClickerTourParticipant).filter_by(tour_id=t.id).count()>=t.capacity:return j({'error':'Мест больше нет'},409)
        a=account(db,uid,u);ban=banned_error(a)
        if ban:return ban
        if not debit_core_balance_atomic(int(uid),int(t.price),'tour_join'):
            return j({'error':'Недостаточно E-баллов'},409)
        db.add(ClickerTourParticipant(tour_id=t.id,user_id=uid,paid_e=t.price))
        db.commit()
        return j({'ok':True,'joined':True,'state':payload(db,uid,u)})
    finally:db.close()

def admin_guard(req):
    return auth(req)

UPLOAD_DIR=os.path.join(os.path.dirname(__file__),'assets','uploads')
ALLOWED_UPLOAD_EXT={'.jpg','.jpeg','.png','.gif','.webp','.mp4','.webm','.mov','.m4v'}
ALLOWED_UPLOAD_FOLDERS={'gifts/E'}

# "Библиотека подарков" - постоянные папки ВНУТРИ самого бота (не runtime-
# аплоады, которые многие хостинги стирают при перезапуске/обновлении).
# Админ сам кидает файлы в эти папки (через файловый менеджер хостинга/FTP,
# или добавляя их в архив при следующей выкладке бота) - структура ровно
# такая, как просили: "обычные" (E-баллы) и "премиум" (E), в каждой
# отдельно PNG (заставка ДО покупки) и медиа (GIF/WebM/MP4 - ПОСЛЕ покупки).
GIFT_LIBRARY_ROOT=os.path.join(os.path.dirname(__file__),'gift_library')
GIFT_LIBRARY_CATEGORIES={'ordinary'}
GIFT_LIBRARY_KINDS={'png':{'.png','.jpg','.jpeg','.webp'},'media':{'.gif','.webm','.mp4','.mov','.m4v'}}
def _ensure_gift_library():
    for cat in GIFT_LIBRARY_CATEGORIES:
        for kind in GIFT_LIBRARY_KINDS:
            os.makedirs(os.path.join(GIFT_LIBRARY_ROOT,cat,kind),exist_ok=True)
_ensure_gift_library()
async def admin_gift_library(req):
    """Список файлов, которые админ уже положил в gift_library/<category>/<kind>/
    - для выбора в форме подарка вместо загрузки через браузер (та загрузка
    писала в runtime-папку, которую хостинг может стирать при рестарте)."""
    uid,_=admin_guard(req);db=SessionLocal()
    try:
        if not has_perm(db,uid,'gifts'):return j({'error':'Forbidden'},403)
    finally:db.close()
    category=req.query.get('category','ordinary')
    kind=req.query.get('kind','png')
    if category not in GIFT_LIBRARY_CATEGORIES or kind not in GIFT_LIBRARY_KINDS:
        return j({'error':'Некорректные параметры'},400)
    folder=os.path.join(GIFT_LIBRARY_ROOT,category,kind)
    exts=GIFT_LIBRARY_KINDS[kind]
    files=[]
    if os.path.isdir(folder):
        for fname in sorted(os.listdir(folder)):
            if os.path.splitext(fname)[1].lower() in exts:
                files.append({'name':fname,'url':f'/gift_library/{category}/{kind}/{fname}'})
    return j({'files':files})
MAX_UPLOAD_BYTES=25*1024*1024  # 25 МБ - с запасом хватает на фото и короткое видео с телефона
AVATAR_CACHE_DIR=os.path.join(os.path.dirname(__file__),'assets','avatars')
AVATAR_CACHE_SECONDS=7*24*60*60  # аватар хранится локально неделю; обновление не требует Telegram API на каждом открытии
async def avatar(req):
    """Фото профиля Telegram через Bot API (getUserProfilePhotos + getFile),
    с кешем на диске. Клиентский JS Telegram Mini App не может получить ЧУЖОЕ
    фото напрямую - Telegram отдаёт photo_url только для самого текущего
    пользователя. А вот у бота есть доступ к фото любого, кто с ним хоть раз
    взаимодействовал (если у человека не стоит запрет в приватности) - через
    Bot API, а не через мини-апп JS. Не требует авторизации - фото профиля
    не более чувствительны, чем в самом Telegram."""
    try:
        target=int(req.match_info.get('user_id',0))
    except (TypeError,ValueError):
        return web.Response(status=404)
    # Reject negative and out-of-range Telegram IDs before touching the cache or network.
    if not 0 < target < (1 << 63) or not BOT_TOKEN:
        return web.Response(status=404)
    os.makedirs(AVATAR_CACHE_DIR,exist_ok=True)
    cache_path=os.path.join(AVATAR_CACHE_DIR,f'{target}.jpg')
    miss_path=os.path.join(AVATAR_CACHE_DIR,f'{target}.miss')
    try:
        if os.path.exists(cache_path) and (time.time()-os.path.getmtime(cache_path))<AVATAR_CACHE_SECONDS:
            return web.FileResponse(cache_path,headers={'Cache-Control':'public, max-age=604800, immutable'})
        if os.path.exists(miss_path) and (time.time()-os.path.getmtime(miss_path))<AVATAR_CACHE_SECONDS:
            return web.Response(status=404)
        import aiohttp as _aiohttp
        # Remote avatar requests must never keep server resources busy indefinitely.
        timeout = _aiohttp.ClientTimeout(total=12, connect=4)
        async with _aiohttp.ClientSession(timeout=timeout) as s:
            async with s.get(f'https://api.telegram.org/bot{BOT_TOKEN}/getUserProfilePhotos',params={'user_id':target,'limit':1}) as r:
                data=await r.json()
            photos=(data.get('result') or {}).get('photos') or []
            if not photos:
                open(miss_path,'w').close();return web.Response(status=404)
            file_id=photos[0][-1]['file_id']
            async with s.get(f'https://api.telegram.org/bot{BOT_TOKEN}/getFile',params={'file_id':file_id}) as r:
                fdata=await r.json()
            file_path=(fdata.get('result') or {}).get('file_path')
            if not file_path:
                open(miss_path,'w').close();return web.Response(status=404)
            async with s.get(f'https://api.telegram.org/file/bot{BOT_TOKEN}/{file_path}') as r:
                if r.status!=200:
                    open(miss_path,'w').close();return web.Response(status=404)
                content=await r.content.read(5*1024*1024+1)
                if len(content)>5*1024*1024:
                    return web.Response(status=404)
        with open(cache_path,'wb') as f:f.write(content)
        return web.FileResponse(cache_path,headers={'Cache-Control':'public, max-age=604800, immutable'})
    except Exception as e:
        # Library exceptions may include Telegram API URLs containing BOT_TOKEN.
        log.warning('avatar fetch failed for %s (%s)', target, type(e).__name__)
        return web.Response(status=404)
GIFT_FOLDER_TO_CATEGORY={'gifts/E':'ordinary'}
async def admin_upload(req):
    """Загрузка файла с телефона - для событий и для подарков (превью PNG
    показывается ДО покупки, GIF/WebM/MP4 со звуком - ПОСЛЕ).
    folder организует файлы по папкам на сервере (только из allowlist -
    защита от произвольных путей).

    Файл (и для подарков, и для событий) автоматически уходит ПРЯМО в
    постоянную библиотеку gift_library/ordinary/<png|media>/
    - не в assets/uploads (временную папку, которую некоторые хостинги
    стирают при перезапуске/обновлении бота) - по просьбе: "загружаю файлы,
    и они автоматом доставляются в те папки... и остаются там сохранно".
    Файл сохраняется под своим ИСХОДНЫМ именем (с очисткой от небезопасных
    символов), а не случайным - чтобы библиотеку было видно и вручную
    (через файловый менеджер хостинга)."""
    uid,_=admin_guard(req);db=SessionLocal()
    folder=req.query.get('folder','gifts/E')
    if folder not in ALLOWED_UPLOAD_FOLDERS:folder='gifts/E'
    perm='gifts'
    try:
        if not has_perm(db,uid,perm):return j({'error':'Forbidden'},403)
    finally:db.close()
    reader=await req.multipart()
    field=await reader.next()
    if field is None or field.name!='file':return j({'error':'Файл не передан'},400)
    orig_name=field.filename or ''
    ext=os.path.splitext(orig_name)[1].lower()
    if ext not in ALLOWED_UPLOAD_EXT:return j({'error':'Недопустимый формат файла'},400)
    if folder in GIFT_FOLDER_TO_CATEGORY:
        category=GIFT_FOLDER_TO_CATEGORY[folder]
        if ext in GIFT_LIBRARY_KINDS['png']:kind='png'
        elif ext in GIFT_LIBRARY_KINDS['media']:kind='media'
        else:return j({'error':'Недопустимый формат для библиотеки подарков'},400)
        target_dir=os.path.join(GIFT_LIBRARY_ROOT,category,kind)
        os.makedirs(target_dir,exist_ok=True)
        base=os.path.splitext(os.path.basename(orig_name))[0]
        safe_base=re.sub(r'[^A-Za-z0-9А-Яа-яЁё_-]+','_',base).strip('_') or 'file'
        fname=f"{safe_base}{ext}";fpath=os.path.join(target_dir,fname);n=1
        while os.path.exists(fpath):
            fname=f"{safe_base}_{n}{ext}";fpath=os.path.join(target_dir,fname);n+=1
        url_path=f'/gift_library/{category}/{kind}/{fname}'
    else:
        target_dir=os.path.join(UPLOAD_DIR,folder)
        os.makedirs(target_dir,exist_ok=True)
        fname=f"{uuid.uuid4().hex}{ext}";fpath=os.path.join(target_dir,fname)
        url_path=f'/assets/uploads/{folder}/{fname}'
    size=0
    with open(fpath,'wb') as f:
        while True:
            chunk=await field.read_chunk(65536)
            if not chunk:break
            size+=len(chunk)
            if size>MAX_UPLOAD_BYTES:
                f.close();os.remove(fpath)
                return j({'error':'Файл слишком большой (максимум 25 МБ)'},400)
            f.write(chunk)
    return j({'ok':True,'url':url_path})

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
        return j({'players':len(all_ids),'e_total':total_e,'clicks_today':clicks_today,'tours':db.query(ClickerTour).filter_by(active=True,status='open').count(),'gifts':db.query(ClickerGiftPurchase).count(),'transfers':db.query(ClickerTransfer).count(),'messages':0,'chart':days})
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
        a=account(db,target);a.banned=banned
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
        gifts=[];ups=[{'id':x.id,'kind':x.kind,'title':x.title,'base_price':x.base_price,'value':x.value,'description':x.description,'active':x.active} for x in db.query(ClickerUpgradeCatalog).all()];tasks=[{'id':x.id,'title':x.title,'description':x.description,'kind':x.kind,'target':x.target,'reward_e':x.reward_e,'period':x.period,'active':x.active} for x in db.query(ClickerTask).filter(ClickerTask.kind != 'gifts_sent').all()];return j({'gifts':gifts,'upgrades':ups,'tasks':tasks})
    finally:db.close()
async def admin_gift_save(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'gifts'):return j({'error':'Forbidden'},403)
        x=db.query(ClickerGiftCatalog).filter_by(id=int(d.get('id') or 0)).first();key=str(d.get('key')).strip(); currency='E'
        if not key:return j({'error':'Ключ обязателен'},400)
        price=max(1,int(d.get('price') or 0))
        if not x:x=ClickerGiftCatalog(key=key,name=str(d.get('name')),price=price,icon=str(d.get('icon','🎁')),currency=currency,preview_url=str(d.get('preview_url','')),media_url=str(d.get('media_url','')));db.add(x)
        else:x.key=key;x.name=str(d.get('name'));x.price=price;x.icon=str(d.get('icon','🎁'));x.currency=currency;x.active=bool(d.get('active',x.active));x.preview_url=str(d.get('preview_url',''));x.media_url=str(d.get('media_url',''))
        db.commit();return j({'ok':True})
    finally:db.close()
async def admin_gift_toggle(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'gifts'):return j({'error':'Forbidden'},403)
        x=db.query(ClickerGiftCatalog).filter_by(id=int(d.get('id'))).first();x.active=not x.active;db.commit();return j({'ok':True,'active':x.active})
    finally:db.close()
async def admin_upgrades(req):
    uid,_=admin_guard(req);db=SessionLocal()
    try:
        if not has_perm(db,uid,'settings'):return j({'error':'Forbidden'},403)
        return j({'upgrades':[{'id':x.id,'kind':x.kind,'title':x.title,'base_price':x.base_price,'value':x.value,'description':x.description,'active':x.active} for x in db.query(ClickerUpgradeCatalog).order_by(ClickerUpgradeCatalog.id)]})
    finally:db.close()
async def admin_upgrade_save(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'settings'):return j({'error':'Forbidden'},403)
        x=db.query(ClickerUpgradeCatalog).filter_by(id=int(d.get('id') or 0)).first();kind=str(d.get('kind')).strip();
        if not x:x=ClickerUpgradeCatalog(kind=kind,title=str(d.get('title')),base_price=int(d.get('base_price')),value=int(d.get('value')),description=str(d.get('description','')));db.add(x)
        else:x.kind=kind;x.title=str(d.get('title'));x.base_price=max(1,int(d.get('base_price')));x.value=max(1,int(d.get('value')));x.description=str(d.get('description',''));x.active=bool(d.get('active',x.active))
        db.commit();return j({'ok':True})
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
        return j({'levels':[{'id':x.id,'level':x.level,'price':x.price,'value':x.value} for x in rows]})
    finally:db.close()
async def admin_upgrade_level_save(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'settings'):return j({'error':'Forbidden'},403)
        kind=str(d.get('kind'));level=int(d.get('level'))
        if level<1:return j({'error':'Уровень должен быть от 1'},400)
        x=db.query(ClickerUpgradeLevel).filter_by(kind=kind,level=level).first()
        if not x:x=ClickerUpgradeLevel(kind=kind,level=level,price=int(d.get('price')),value=int(d.get('value')));db.add(x)
        else:x.price=max(1,int(d.get('price')));x.value=max(1,int(d.get('value')))
        db.commit();return j({'ok':True})
    finally:db.close()
async def admin_upgrade_level_delete(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'settings'):return j({'error':'Forbidden'},403)
        x=db.query(ClickerUpgradeLevel).filter_by(id=int(d.get('id'))).first()
        if x:db.delete(x);db.commit()
        return j({'ok':True})
    finally:db.close()
async def admin_achievements(req):
    uid,_=admin_guard(req);db=SessionLocal()
    try:
        if not has_perm(db,uid,'achievements'): return j({'error':'Forbidden'},403)
        return j({'achievements':achievement_defs(db)})
    finally:db.close()
async def admin_achievement_save(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'achievements'):return j({'error':'Forbidden'},403)
        if d.get('condition')=='gifts':return j({'error':'Достижения с подарками отключены'},410)
        defs=achievement_defs(db);x=next((a for a in defs if a['key']==d.get('key')),None);new={k:d.get(k) for k in ['key','title','description','cost','condition','target','icon']};new['cost']=int(new.get('cost') or 0);new['target']=int(new.get('target') or 0)
        if x:defs[defs.index(x)]=new
        else:defs.append(new)
        row=db.query(ClickerSetting).filter_by(key='achievement_config').first()
        if not row:db.add(ClickerSetting(key='achievement_config',value=json.dumps(defs,ensure_ascii=False)))
        else:row.value=json.dumps(defs,ensure_ascii=False)
        db.commit();_clicker_settings_cache['fetched_at']=0.0;return j({'ok':True})
    finally:db.close()
async def admin_achievement_delete(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'achievements'):return j({'error':'Forbidden'},403)
        defs=[a for a in achievement_defs(db) if a['key']!=d.get('key')];row=db.query(ClickerSetting).filter_by(key='achievement_config').first();
        if not row: db.add(ClickerSetting(key='achievement_config',value=json.dumps(defs,ensure_ascii=False)))
        else: row.value=json.dumps(defs,ensure_ascii=False)
        db.commit();_clicker_settings_cache['fetched_at']=0.0;return j({'ok':True})
    finally:db.close()
CLICKER_EDITABLE_SETTINGS={
    'tap_reward','max_energy','daily_bonus_base','daily_bonus_cap','auto_enabled',
    'energy_regen_seconds','daily_e_cap_tap','daily_e_cap_auto','transfer_commission_percent'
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
        for k,v in values.items():
            row=db.query(ClickerSetting).filter_by(key=k).first()
            if not row:db.add(ClickerSetting(key=k,value=v))
            else:row.value=v
        if 'max_energy' in values:
            # Preserve purchased energy upgrades instead of erasing them.
            for a in db.query(ClickerAccount):
                r=db.query(ClickerUpgrade).filter_by(user_id=a.user_id,kind='energy').first()
                c=db.query(ClickerUpgradeCatalog).filter_by(kind='energy').first()
                bonus=(max(0,int(r.level or 0))*max(1,int(c.value or 1))) if r and c else 0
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
        resp = await handler(request)
    if request.path.startswith("/api/"):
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

_DB_EXECUTOR = _ThreadPoolExecutor(max_workers=_configured_db_workers(), thread_name_prefix='scm-clicker-db')
# Stripe per-account locks bound to the main aiohttp event loop. Serialize
# competing clicks, bonuses, upgrades and transfers within this worker process.
_USER_LOCKS = [_asyncio.Lock() for _ in range(512)]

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
    @_functools.wraps(handler)
    async def _wrapped(req):
        # Multipart readers belong to the aiohttp request event loop.
        # Do not consume uploaded content as JSON or move its stream to another loop.
        if req.path in ("/api/upload/voice", "/api/admin/upload"):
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
        signed_user = valid_init(req.headers.get("X-Telegram-Init-Data", ""))
        uid = signed_user["id"] if signed_user else _session_user(req)
        if uid:
            async with _USER_LOCKS[int(uid) % len(_USER_LOCKS)]:
                return await current_loop.run_in_executor(_DB_EXECUTOR, _run_in_own_loop)
        return await current_loop.run_in_executor(_DB_EXECUTOR, _run_in_own_loop)
    return _wrapped

# Публичный псевдоним - тот же самый offload нужен и для вебхука Алисы
# (bot.py регистрирует его отдельно, не через список routes= выше, но он
# делает ТЕ ЖЕ блокирующие обращения к базе и заслуживает ту же защиту).
offload_db_handler = _offload

def make_app():
    app=web.Application(middlewares=[cors_middleware], client_max_size=28*1024*1024)
    app.router.add_options('/{path:.*}', lambda r: web.Response(status=204))
    routes=[
      ('GET','/api/health',lambda r:j({'ok':True,'service':'scm-clicker','build':'scm-clicker','bot_username':os.getenv('BOT_USERNAME',''),'miniapp_url':os.getenv('MINIAPP_URL',os.getenv('BOTHOST_PUBLIC_URL',''))})),('GET','/api/avatar/{user_id}',avatar),('POST','/api/client-error',client_error),('GET','/api/auth/session',auth_session),('GET','/api/me',me),('POST','/api/click',click),('GET','/api/upgrades',upgrades),('POST','/api/upgrade',upgrade),('GET','/api/friends',friends),('POST','/api/friends/add',add_friend),('GET','/api/friends/pending',friend_pending),('POST','/api/friends/respond',friend_respond),('POST','/api/friends/remove',friend_remove),('POST','/api/rate',rate_player),('POST','/api/subscribe',toggle_subscribe),('GET','/api/players',players),('GET','/api/players/profile',player_profile),('POST','/api/upload/voice',voice_upload),('POST','/api/bot/sync',sync_to_main_bot),('POST','/api/transfer',peer_transfers_disabled),('GET','/api/leaderboard',leaderboard),('POST','/api/daily-bonus',daily_bonus),('GET','/api/achievements',achievements),('POST','/api/achievements/activate',achievement_activate),('GET','/api/activity',activity_feed),('GET','/api/tasks',tasks),('POST','/api/tasks/claim',task_claim),('GET','/api/tours',tours),('POST','/api/tours/join',tour_join),
      ('GET','/api/admin/dashboard',admin_dashboard),('GET','/api/admin/users',admin_users),('POST','/api/admin/users/adjust',admin_user_adjust),('POST','/api/admin/users/reset-upgrades',admin_user_reset_upgrades),('POST','/api/admin/users/set-admin',admin_user_set_admin),('POST','/api/admin/users/set-banned',admin_user_set_banned),('GET','/api/admin/catalog',admin_catalog),('GET','/api/admin/upgrades',admin_upgrades),('POST','/api/admin/upgrades/save',admin_upgrade_save),('POST','/api/admin/upgrades/toggle',admin_upgrade_toggle),('GET','/api/admin/upgrade-levels',admin_upgrade_levels),('POST','/api/admin/upgrade-levels/save',admin_upgrade_level_save),('POST','/api/admin/upgrade-levels/delete',admin_upgrade_level_delete),('GET','/api/admin/achievements',admin_achievements),('POST','/api/admin/achievements/save',admin_achievement_save),('POST','/api/admin/achievements/delete',admin_achievement_delete),('GET','/api/admin/settings',admin_settings),('POST','/api/admin/settings',admin_settings_save),('GET','/api/admin/tours',admin_tours),('POST','/api/admin/tours/save',admin_tour_save),('POST','/api/admin/tours/toggle',admin_tour_toggle),('GET','/api/admin/tasks',admin_tasks),('POST','/api/admin/tasks/save',admin_task_save),('POST','/api/admin/tasks/toggle',admin_task_toggle),('GET','/api/admin/security',admin_security),]
    for method,path,fn in routes:
        # Оборачиваем только настоящие async def - health-check (обычная
        # синхронная lambda, без обращения к БД) в обёртке не нуждается и
        # сломался бы в ней (там ожидается корутина).
        wrapped_fn = _offload(fn) if _asyncio.iscoroutinefunction(fn) else fn
        getattr(app.router,f'add_{method.lower()}')(path,wrapped_fn)
    root=os.path.dirname(__file__)
    for sub in ('','gifts/E','private','voice'):
        os.makedirs(os.path.join(root,'assets','uploads',sub),exist_ok=True)
    os.makedirs(os.path.join(root,'assets','avatars'),exist_ok=True)
    app.router.add_static('/assets/',os.path.join(root,'assets'),show_index=False)
    app.router.add_static('/gift_library/',GIFT_LIBRARY_ROOT,show_index=False)
    async def index(req):return web.FileResponse(os.path.join(root,'index.html'),headers={'Cache-Control':'no-cache, no-store, must-revalidate'})
    app.router.add_get('/',index);app.router.add_get('/index.html',index);return app
