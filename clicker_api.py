from __future__ import annotations
import os, json, time, hmac, hashlib, urllib.parse, logging, uuid, mimetypes, re
from datetime import datetime, timedelta
from aiohttp import web
from sqlalchemy import Column, Integer, BigInteger, String, Boolean, DateTime, Text, Float, func, inspect, text, case
from sqlalchemy.exc import IntegrityError
from models import Base, engine, SessionLocal, Participant, PlusPoint, UserRatingStats, SalariedAdmin, Giveaway, GiveawayParticipant, Settings

log = logging.getLogger('scm.clicker')

# Рейтинг дорогой: «Все» пересчитывает реальные E-балансы, а недельный/месячный
# рейтинг агрегирует PlusPoint. Кэшируем готовые строки на 60 минут.
LEADERBOARD_CACHE_SECONDS = 3600
_LEADERBOARD_CACHE = {}

BOT_TOKEN = os.getenv('BOT_TOKEN','')
ROOT_ADMINS = {int(x.strip()) for x in (os.getenv('SCM_ROOT_ADMINS','') + ',' + os.getenv('ADMIN_IDS','806156388,7726337190')).split(',') if x.strip().isdigit()}
SESSION_COOKIE = 'scm_clicker_session'
# БАГ, который это чинит: сессия ассистента жила всего 24 часа (86400с), и
# при этом нигде не было автопродления токена - через сутки у КАЖДОГО
# пользователя ассистент тихо "отваливался" (401 на все запросы), и
# требовалась ручная перепривязка. Ассистент - фоновое приложение, которое
# должно оставаться подключённым подолгу, поэтому срок жизни увеличен до
# 30 дней вместо суток.
SESSION_TTL = 2592000
DEV_USER_ID = int(os.getenv('CLICKER_DEV_USER_ID','0') or 0)

class ClickerAccount(Base):
    __tablename__='clicker_accounts'
    id=Column(Integer, primary_key=True)
    user_id=Column(BigInteger, unique=True, nullable=False, index=True)
    e_balance=Column(Integer, default=0)
    e_cash=Column(Integer, default=0)
    xp=Column(Integer, default=0)
    level=Column(Integer, default=1)
    energy=Column(Integer, default=1000)
    max_energy=Column(Integer, default=1000)
    click_power=Column(Float, default=1)
    auto_per_sec=Column(Integer, default=0)
    multiplier=Column(Integer, default=1)
    multiplier_expires_at=Column(DateTime, nullable=True)
    tap_fraction=Column(Float, default=0.0)  # дробный остаток тапов (например при tap_reward=0.1 E) - копится тут, в баланс уходит только целыми E, когда наберётся 1
    pending_sync_e=Column(Integer, default=0)  # накоплено локально тапами, ещё не отправлено как PlusPoint в общий бот (см. sync_pending_to_core)
    last_synced_at=Column(DateTime, nullable=True)  # когда последний раз сверяли локальный баланс с общей историей PlusPoint (переводы/ручные подарки из группы)
    banned=Column(Boolean, default=False)
    display_name=Column(String(255), default='Игрок')
    username=Column(String(255), default='')
    game_tag=Column(String(50), default='')
    last_energy_at=Column(DateTime, default=datetime.utcnow)
    last_income_at=Column(DateTime, default=datetime.utcnow)
    created_at=Column(DateTime, default=datetime.utcnow)
    updated_at=Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

class ClickerWithdrawalRequest(Base):
    """Заявка на вывод накопленных локально баллов "Е" в общий счёт бота -
    по просьбе Ивана перевод НЕ автоматический, игрок сам подаёт заявку,
    админ подтверждает её прямо в кликере, и именно тогда происходит
    зачисление. Статусы: pending / approved / rejected."""
    __tablename__='clicker_withdrawal_requests'
    id=Column(Integer, primary_key=True)
    user_id=Column(BigInteger, nullable=False, index=True)
    amount=Column(Integer, nullable=False)
    status=Column(String(20), default='pending', index=True)
    created_at=Column(DateTime, default=datetime.utcnow)
    reviewed_at=Column(DateTime, nullable=True)
    reviewed_by=Column(BigInteger, nullable=True)

class ClickerUpgrade(Base):
    __tablename__='clicker_upgrades'
    id=Column(Integer, primary_key=True); user_id=Column(BigInteger, nullable=False, index=True); kind=Column(String(30), nullable=False); level=Column(Integer, default=0); updated_at=Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
class ClickerGiftPurchase(Base):
    __tablename__='clicker_gift_purchases'
    id=Column(Integer, primary_key=True); user_id=Column(BigInteger, nullable=False, index=True); recipient_id=Column(BigInteger, nullable=True, index=True); gift_key=Column(String(50), nullable=False); price=Column(Integer, nullable=False); currency=Column(String(10), default='E-Cash'); status=Column(String(20), default='sent'); created_at=Column(DateTime, default=datetime.utcnow)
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
    id=Column(Integer, primary_key=True); user_id=Column(BigInteger, nullable=False, index=True); gain=Column(Float, nullable=False); created_at=Column(DateTime, default=datetime.utcnow, index=True)
class ClickerTransfer(Base):
    __tablename__='clicker_transfers'
    id=Column(Integer, primary_key=True); sender_id=Column(BigInteger, nullable=False, index=True); receiver_id=Column(BigInteger, nullable=False, index=True); amount=Column(Integer, nullable=False); commission=Column(Integer, default=0); created_at=Column(DateTime, default=datetime.utcnow)
class ClickerEvent(Base):
    __tablename__='clicker_events'
    id=Column(Integer, primary_key=True); title=Column(String(255), nullable=False); description=Column(Text, default=''); button_text=Column(String(80), default='Участвовать'); button_url=Column(String(500), default=''); active=Column(Boolean, default=True); created_at=Column(DateTime, default=datetime.utcnow)
    media_url=Column(String(500), default='')  # ссылка на фото/видео для карточки события
    has_form=Column(Boolean, default=False)  # требовать форму (имя/телефон/участие) вместо простой кнопки
class ClickerEventRegistration(Base):
    __tablename__='clicker_event_registrations'
    id=Column(Integer, primary_key=True); event_id=Column(Integer, nullable=False, index=True); user_id=Column(BigInteger, nullable=False, index=True); name=Column(String(255), default=''); phone=Column(String(50), default=''); wants=Column(Boolean, default=True); created_at=Column(DateTime, default=datetime.utcnow)
class ClickerEventParticipation(Base):
    __tablename__='clicker_event_participation'
    id=Column(Integer, primary_key=True); event_id=Column(Integer, nullable=False, index=True); user_id=Column(BigInteger, nullable=False, index=True); created_at=Column(DateTime, default=datetime.utcnow)
class ClickerDailyClaim(Base):
    __tablename__='clicker_daily_claims'
    id=Column(Integer, primary_key=True); user_id=Column(BigInteger, nullable=False, unique=True, index=True); streak=Column(Integer, default=0); last_claim=Column(DateTime, nullable=True)
class ClickerAchievement(Base):
    __tablename__='clicker_achievements'
    id=Column(Integer, primary_key=True); user_id=Column(BigInteger, nullable=False, index=True); key=Column(String(50), nullable=False); activated_at=Column(DateTime, default=datetime.utcnow)
class ClickerSetting(Base):
    __tablename__='clicker_settings'
    id=Column(Integer, primary_key=True); key=Column(String(80), unique=True, nullable=False); value=Column(String(255), nullable=False); updated_at=Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
class ClickerNotification(Base):
    __tablename__='clicker_notifications'
    id=Column(Integer, primary_key=True); recipient_id=Column(BigInteger, nullable=True, index=True); title=Column(String(255), nullable=False); text=Column(Text, nullable=False); status=Column(String(30), default='created'); delivered=Column(Integer, default=0); created_at=Column(DateTime, default=datetime.utcnow)
    tag=Column(String(50), nullable=True)  # копируемый игровой тег (например, сборщика), если применимо
    button_text=Column(String(80), nullable=True)
    button_url=Column(String(500), nullable=True)
    media_url=Column(String(500), nullable=True)  # GIF/WebM/MP4 подарка - показывается в уведомлении о получении
class ClickerNotificationDismiss(Base):
    """Кто из игроков "почистил" у себя это уведомление - персонально, не
    удаляя саму запись (уведомление может быть общим для всех, recipient_id
    is None) - поэтому "очистить у себя" не должно скрывать его у других."""
    __tablename__='clicker_notification_dismiss'
    id=Column(Integer, primary_key=True); user_id=Column(BigInteger, nullable=False, index=True); notification_id=Column(Integer, nullable=False, index=True); created_at=Column(DateTime, default=datetime.utcnow)
class ClickerSecurityLog(Base):
    __tablename__='clicker_security_logs'
    id=Column(Integer, primary_key=True); user_id=Column(BigInteger, nullable=True, index=True); action=Column(String(80), nullable=False); status=Column(String(30), nullable=False, default='ok'); detail=Column(Text, default=''); created_at=Column(DateTime, default=datetime.utcnow, index=True)
class ClickerGiftCatalog(Base):
    __tablename__='clicker_gift_catalog'
    id=Column(Integer, primary_key=True); key=Column(String(50), unique=True, nullable=False); name=Column(String(120), nullable=False); price=Column(Integer, nullable=False); icon=Column(String(20), default='🎁'); currency=Column(String(10), default='E-Cash'); active=Column(Boolean, default=True); created_at=Column(DateTime, default=datetime.utcnow)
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
    id=Column(Integer, primary_key=True); title=Column(String(255), nullable=False); description=Column(Text, default=''); kind=Column(String(30), nullable=False); target=Column(Integer, default=1); reward_e=Column(Integer, default=0); reward_cash=Column(Integer, default=0); period=Column(String(20), default='once'); active=Column(Boolean, default=True); created_at=Column(DateTime, default=datetime.utcnow)
class ClickerTaskClaim(Base):
    __tablename__='clicker_task_claims'
    id=Column(Integer, primary_key=True); task_id=Column(Integer, nullable=False, index=True); user_id=Column(BigInteger, nullable=False, index=True); period_key=Column(String(30), nullable=False); claimed_at=Column(DateTime, default=datetime.utcnow)
class ClickerVIPCatalog(Base):
    __tablename__='clicker_vip_catalog'
    id=Column(Integer, primary_key=True); level=Column(Integer, unique=True, nullable=False); title=Column(String(120), nullable=False); price=Column(Integer, default=0); days=Column(Integer, default=30); multiplier=Column(Integer, default=1); description=Column(Text, default=''); active=Column(Boolean, default=True)
class ClickerEcashPackage(Base):
    """Каталог пакетов E-Cash на покупку за Telegram Stars (XTR) - реальные
    деньги внутри Telegram, без внешнего платёжного провайдера. E-Cash сам
    по себе НЕ баллы "Е" (та же валюта, что и в остальном боте) - это
    отдельная, чисто внутриигровая валюта, тратится только на подарки/VIP
    внутри кликера, не смешивается с репутационной системой "Е"."""
    __tablename__='clicker_ecash_packages'
    id=Column(Integer, primary_key=True); key=Column(String(50), unique=True, nullable=False); title=Column(String(120), nullable=False); amount=Column(Integer, nullable=False); stars_price=Column(Integer, nullable=False); active=Column(Boolean, default=True); created_at=Column(DateTime, default=datetime.utcnow)
class ClickerEcashPurchase(Base):
    """Лог покупок E-Cash - создаётся при выставлении счёта, помечается
    оплаченным ТОЛЬКО после реального подтверждения оплаты от Telegram
    (successful_payment на стороне бота, см. handlers.py) - зачисление
    E-Cash никогда не делает сам фронтенд, только сервер после
    подтверждённой оплаты."""
    __tablename__='clicker_ecash_purchases'
    id=Column(Integer, primary_key=True); user_id=Column(BigInteger, nullable=False, index=True); package_key=Column(String(50), nullable=False); amount=Column(Integer, nullable=False); stars_price=Column(Integer, nullable=False); payload=Column(String(120), unique=True, nullable=False); status=Column(String(20), default='pending'); created_at=Column(DateTime, default=datetime.utcnow); paid_at=Column(DateTime, nullable=True)
class ClickerEcashManualRequest(Base):
    """Покупка E-Cash СВОБОДНОЙ суммой с оплатой по реквизитам (карта/СБП/
    ссылка) вне Telegram и проверкой чека админом вручную - тот же принцип,
    что уже работает в самом боте для донатеров/спонсоров, просто для
    E-Cash. Сумму игрок вводит сам (не выбирает из фиксированных пакетов),
    стоимость считается по курсу (ecash_price_per_unit в ClickerSetting).
    Статусы: awaiting_receipt (создана заявка, ждём фото чека в чате бота) ->
    pending_review (чек прислан, ждёт решения админа) -> approved/rejected."""
    __tablename__='clicker_ecash_manual_requests'
    id=Column(Integer, primary_key=True)
    user_id=Column(BigInteger, nullable=False, index=True)
    amount=Column(Integer, nullable=False)  # сколько E-Cash запросили
    price_rub=Column(Integer, nullable=False)  # посчитанная стоимость в рублях на момент создания заявки
    status=Column(String(20), default='awaiting_receipt', index=True)
    receipt_file_id=Column(String(255), nullable=True)
    admin_message_ids=Column(String(1000), default="")  # "admin_id:msg_id,..." - чтобы снять кнопки со всех копий после решения
    created_at=Column(DateTime, default=datetime.utcnow)
    reviewed_at=Column(DateTime, nullable=True)
    reviewed_by=Column(BigInteger, nullable=True)
class ClickerVIP(Base):
    __tablename__='clicker_vip'
    id=Column(Integer, primary_key=True); user_id=Column(BigInteger, unique=True, nullable=False, index=True); level=Column(Integer, default=0); expires_at=Column(DateTime, nullable=True); multiplier=Column(Integer, default=1); updated_at=Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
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
class ClickerPrivateMessage(Base):
    __tablename__='clicker_private_messages'
    id=Column(Integer, primary_key=True)
    sender_id=Column(BigInteger, nullable=False, index=True)
    recipient_id=Column(BigInteger, nullable=False, index=True)
    text=Column(Text, nullable=False)
    created_at=Column(DateTime, default=datetime.utcnow, index=True)
    read_at=Column(DateTime, nullable=True)
    attachment_url=Column(String(500), nullable=True)  # фото/PDF чека и т.п.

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
      'clicker_notifications': {'recipient_id':'INTEGER','tag':'TEXT','button_text':'TEXT','button_url':'TEXT','media_url':'TEXT'},
      'clicker_events': {'media_url':'TEXT','has_form':'INTEGER'},
      'clicker_private_messages': {'attachment_url':'TEXT'},
    }
    with engine.begin() as conn:
        for table, cols in wanted.items():
            if not insp.has_table(table): continue
            existing={c['name'] for c in inspect(engine).get_columns(table)}
            for col, typ in cols.items():
                if col not in existing: conn.execute(text(f'ALTER TABLE {table} ADD COLUMN {col} {typ}'))
ensure_columns()

GIFTS=[
 ('bronze_coin','Бронзовая монета',100,'🪙','E'),('silver_coin','Серебряная монета',500,'🥈','E'),('gold_coin','Золотая монета',1000,'🟡','E'),('e_bag','Мешок Е-баллов',2000,'💰','E'),('e_chest','Сундук с E',5000,'🧰','E'),
 ('star','Звезда',750,'⭐','E'),('cup','Кубок',1500,'🏆','E'),('top_like','Топовый лайк',500,'👍','E'),('fire','Огонь',750,'🔥','E'),('diamond','Алмаз',2000,'💎','E'),
 ('rose_bouquet','Букет роз',1000,'💐','E'),('panda','Панда',1200,'🐼','E'),('heart','Сердце',800,'❤️','E'),('rocket','Ракета',1500,'🚀','E'),('fireworks','Фейерверк',2000,'🎆','E'),
 ('royal_crown','Королевская корона',100,'👑','E-Cash'),('party_king','Король вечеринки',250,'🦁','E-Cash'),('galactic_ship','Галактический корабль',500,'🛸','E-Cash'),('golden_dragon','Золотой дракон',750,'🐉','E-Cash'),('scm_universe','Вселенная SCM',1000,'🌌','E-Cash'),
 ('party_yacht','Яхта Luxury',1500,'🛥️','E-Cash'),('private_jet','Private Jet',2000,'✈️','E-Cash'),('wonder_globe','Чудо мира',2500,'🌍','E-Cash'),('neon_bike','Неоновый байк',1200,'🏍️','E-Cash'),('floating_heart','Плавающее сердце',700,'💖','E-Cash'),
 ('golden_rose','Золотая роза',900,'🌹','E-Cash'),('diamond_heart','Алмазное сердце',1000,'💠','E-Cash'),('vip_champagne','VIP шампанское',1000,'🍾','E-Cash'),('lamborghini_party','Ламбо Party',2500,'🏎️','E-Cash'),('phoenix','Феникс',2000,'🔥','E-Cash')
]
UPGRADES=[('click','Сила клика',2300,1,'+1 E за тап'),('energy','Энергия',3200,100,'+100 макс. энергии'),('auto','Автодобыча',4750,1,'+1 E в минуту'),('multiplier','Множитель',6000,1,'+1 к множителю на 1 час')]
VIP=[(1,'VIP Silver',500,30,1,'Базовые VIP-привилегии'),(2,'VIP Gold',1500,30,2,'x2 награда кликера'),(3,'VIP Platinum',4000,30,3,'x3 награда и премиум-доступ')]
TASKS=[('tap_100','100 кликов','Сделайте 100 кликов','taps',100,100,0,'daily'),('earn_1000','1000 E кликами','Заработайте 1000 E кликами','tap_gain',1000,250,0,'daily'),('gift_1','Первый подарок','Отправьте один подарок','gifts_sent',1,0,100,'once')]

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
        for l,t,p,days,m,d in VIP:
            if not db.query(ClickerVIPCatalog).filter_by(level=l).first(): db.add(ClickerVIPCatalog(level=l,title=t,price=p,days=days,multiplier=m,description=d))
        for k,t,d,kind,target,re,rc,period in TASKS:
            if not db.query(ClickerTask).filter_by(title=t).first(): db.add(ClickerTask(title=t,description=d,kind=kind,target=target,reward_e=re,reward_cash=rc,period=period))
        defaults={'tap_reward':'1','max_energy':'1000','initial_e_cash':'0','daily_bonus_base':'1','daily_bonus_cap':'3','auto_enabled':'true','energy_regen_seconds':'60','daily_e_cap_tap':'4','daily_e_cap_auto':'0','transfer_commission_percent':'30','ecash_price_per_unit':'1','ecash_payment_details':'Реквизиты ещё не настроены - обратитесь к администратору.','ecash_min_amount':'50','ecash_manual_presets':'100,300,500','ecash_pay_link':'','ecash_pay_link_comment':'','ecash_pay_phone':'','ecash_pay_bank':'','ecash_pay_phone_comment':''}
        # То же самое правило для всех настроек ниже: create-if-missing,
        # НИКОГДА не перезаписываем то, что уже стоит в базе (даже если
        # значение по умолчанию в коде поменялось в новом обновлении) - раз
        # админ (или сам игрок своими действиями) что-то туда записал, это
        # его данные, а не то, что можно тихо откатить обновлением кода.
        for k,v in defaults.items():
            if not db.query(ClickerSetting).filter_by(key=k).first(): db.add(ClickerSetting(key=k,value=v))
        ECASH_PACKAGES=[('cash_100','100 E-Cash',100,50),('cash_500','500 E-Cash',500,220),('cash_1000','1000 E-Cash',1000,400)]
        for k,t,amt,stars in ECASH_PACKAGES:
            if not db.query(ClickerEcashPackage).filter_by(key=k).first(): db.add(ClickerEcashPackage(key=k,title=t,amount=amt,stars_price=stars))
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
    ids=set(ROOT_ADMINS)
    row=db.query(Settings).filter_by(key='dynamic_admin_ids').first()
    if row and row.value:
        ids.update(int(x.strip()) for x in str(row.value).split(',') if x.strip().lstrip('-').isdigit())
    return ids

def is_super_admin(db,uid): return uid in ROOT_ADMINS
def is_admin(db,uid): return uid in _bot_admin_ids(db)

ADMIN_PERMS={'users','gifts','achievements','events','notify','finance','payments','security','settings','tours'}
def _admin_roles(db):
    row=db.query(Settings).filter_by(key='clicker_admin_roles').first()
    try:return json.loads(row.value) if row and row.value else {}
    except Exception:return {}
def _save_admin_roles(db,roles):
    row=db.query(Settings).filter_by(key='clicker_admin_roles').first();val=json.dumps(roles)
    if row:row.value=val
    else:db.add(Settings(key='clicker_admin_roles',value=val))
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
    if not s or not BOT_TOKEN: return None
    try:
        d=dict(urllib.parse.parse_qsl(s,keep_blank_values=True)); received=d.pop('hash',None)
        if not received:return None
        check='\n'.join(f'{k}={d[k]}' for k in sorted(d)); secret=hmac.new(b'WebAppData',BOT_TOKEN.encode(),hashlib.sha256).digest(); calc=hmac.new(secret,check.encode(),hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc,received):return None
        if int(time.time())-int(d.get('auth_date','0'))>86400:return None
        u=json.loads(d.get('user','{}')); return u if u.get('id') else None
    except Exception:return None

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
        if issued<=0 or time.time()-issued>SESSION_TTL or not BOT_TOKEN:return None
        expected=_session_token(uid,issued).rsplit(':',1)[1]
        if not hmac.compare_digest(sig,expected):return None
        return uid
    except Exception:
        return None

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
    if DEV_USER_ID and os.getenv('DEBUG','').lower()=='true':return DEV_USER_ID,{'id':DEV_USER_ID,'first_name':'Dev','username':'dev'}
    raise web.HTTPUnauthorized(text=json.dumps({'error':'Telegram authorization required'}),content_type='application/json')

def core_chat_id(db):
    # Единый источник истины для E-баллов — настройки основного SCM Party Bot.
    # В V6 кликер читал собственную таблицу clicker_settings, поэтому мог
    # писать PlusPoint в другой chat_id и профиль бота видел другой баланс.
    for key in ('plus_points_chat_id','welcome_chat_id'):
        raw=db.query(Settings).filter_by(key=key).first()
        if raw and str(raw.value).strip().lstrip('-').isdigit(): return int(raw.value)
    return int(os.getenv('REQUIRED_CHAT_ID','0') or 0)

def core_balance(db,uid):
    cid=core_chat_id(db)
    q=db.query(PlusPoint).filter(PlusPoint.receiver_id==uid)
    if cid: q=q.filter(PlusPoint.chat_id==cid)
    return max(0,sum(int(x.amount or 0) for x in q.all()))

def core_delta(db,uid,amount,giver=None,reason='clicker'):
    if not amount:return
    db.add(PlusPoint(chat_id=core_chat_id(db),giver_id=int(giver or uid),receiver_id=uid,amount=int(amount),reason=reason))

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
# только по заявке на вывод, которую подтверждает админ (см.
# create_withdrawal_request/approve_withdrawal ниже).

def sync_pending_to_core(db, a):
    """Отправляет ВСЕ накопленные локально баллы в общий счёт бота одним
    запросом. Используется для принудительной полной сверки - для
    обычного вывода по заявке игрока смотри approve_withdrawal(), которая
    списывает именно запрошенную сумму, а не весь текущий остаток."""
    if a.pending_sync_e and a.pending_sync_e > 0:
        core_delta(db, a.user_id, a.pending_sync_e, reason='clicker_tap')
        a.pending_sync_e = 0
    a.last_synced_at = datetime.utcnow()

def approve_withdrawal(db, request):
    """Подтверждённая админом заявка на вывод - списывает ИМЕННО
    запрошенную сумму из pending_sync_e (не весь текущий остаток - игрок
    мог натапать ещё после подачи заявки, это остаётся ждать следующую
    заявку) и одной записью зачисляет её в общий счёт бота."""
    a = db.query(ClickerAccount).filter_by(user_id=request.user_id).first()
    if a:
        a.pending_sync_e = max(0, (a.pending_sync_e or 0) - request.amount)
        core_delta(db, request.user_id, request.amount, reason='clicker_tap')

async def request_withdrawal(req):
    """Игрок подаёт заявку на вывод накопленных локально баллов в общий
    счёт бота. Одна активная заявка за раз - повторный вызов, пока
    предыдущая ещё не решена, просто возвращает её же, не плодя дубли."""
    uid,u=auth(req);db=SessionLocal()
    try:
        a=account(db,uid,u)
        existing=db.query(ClickerWithdrawalRequest).filter_by(user_id=uid,status='pending').first()
        if existing:
            return j({'ok':True,'request_id':existing.id,'amount':existing.amount,
                       'note':'У вас уже есть заявка на вывод, ожидающая решения админа.'})
        amount=int(a.pending_sync_e or 0)
        if amount<=0:
            return j({'error':'Нечего выводить - пока нет накопленных баллов'},400)
        r=ClickerWithdrawalRequest(user_id=uid,amount=amount,status='pending')
        db.add(r);db.commit();db.refresh(r)
        log_action(db,uid,'withdrawal_request_created',detail=str(amount))
        db.commit()
        # Уведомляем админов текстом (без интерактивных кнопок - решение
        # принимается в самом кликере, здесь только оповещение).
        if BOT_TOKEN:
            import aiohttp
            p=profile(db,uid)
            name=(p.name if p else u.get('first_name','Игрок'))
            url=f'https://api.telegram.org/bot{BOT_TOKEN}/sendMessage'
            text=f'💰 Новая заявка на вывод баллов «Е»\\n\\nОт: {name} (ID {uid})\\nСумма: {amount}\\n\\nПодтвердите или отклоните в панели кликера (Заявки на вывод).'
            async with aiohttp.ClientSession() as s:
                for admin_id in ROOT_ADMINS:
                    try:
                        async with s.post(url,json={'chat_id':admin_id,'text':text},timeout=8):pass
                    except Exception:pass
        return j({'ok':True,'request_id':r.id,'amount':amount})
    finally:db.close()

async def admin_withdrawals_list(req):
    """Список заявок на вывод для панели кликера - по умолчанию только
    ожидающие решения, чтобы не листать уже закрытые."""
    uid,_=admin_guard(req);db=SessionLocal()
    try:
        if not has_perm(db,uid,'finance'):return j({'error':'Forbidden'},403)
        status_filter=req.query.get('status','pending')
        q=db.query(ClickerWithdrawalRequest)
        if status_filter!='all':q=q.filter_by(status=status_filter)
        rows=q.order_by(ClickerWithdrawalRequest.created_at.desc()).limit(100).all()
        out=[]
        for r in rows:
            p=db.query(Participant).filter_by(user_id=r.user_id).first()
            out.append({'id':r.id,'user_id':r.user_id,'name':(p.name if p else ''),
                        'username':(p.username if p else ''),'amount':r.amount,
                        'status':r.status,'created_at':r.created_at.isoformat() if r.created_at else None})
        return j({'requests':out})
    finally:db.close()

async def admin_withdrawal_decide(req):
    """Подтвердить или отклонить заявку на вывод. approve=true - деньги
    реально зачисляются в общий счёт бота ИМЕННО в этот момент, не раньше."""
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'finance'):return j({'error':'Forbidden'},403)
        r=db.query(ClickerWithdrawalRequest).filter_by(id=int(d.get('id') or 0)).first()
        if not r:return j({'error':'Заявка не найдена'},404)
        if r.status!='pending':return j({'error':'Заявка уже обработана'},409)
        approve=bool(d.get('approve'))
        if approve:
            approve_withdrawal(db,r)
            r.status='approved'
        else:
            r.status='rejected'
        r.reviewed_at=datetime.utcnow();r.reviewed_by=uid
        db.commit()
        if BOT_TOKEN:
            import aiohttp
            url=f'https://api.telegram.org/bot{BOT_TOKEN}/sendMessage'
            text=(f'✅ Ваша заявка на вывод {r.amount} баллов «Е» подтверждена и зачислена.' if approve
                  else f'❌ Ваша заявка на вывод {r.amount} баллов «Е» отклонена администратором.')
            async with aiohttp.ClientSession() as s:
                try:
                    async with s.post(url,json={'chat_id':r.user_id,'text':text},timeout=8):pass
                except Exception:pass
        return j({'ok':True,'status':r.status})
    finally:db.close()

def refresh_external_balance(db, a):
    """Дешёвая проверка - что нового прилетело в общий счёт бота СНАРУЖИ
    (перевод от другого игрока, ручной подарок в группе) с момента
    последней сверки. НЕ пересчитывает всю историю - только то, что
    добавилось с last_synced_at, поэтому запрос остаётся быстрым и
    одинаково дешёвым независимо от того, сколько игрок играет."""
    if a.last_synced_at is None:
        # Совсем новый аккаунт - разово вычисляем полный баланс из истории
        # (иначе не увидели бы баллы, начисленные ДО того, как человек
        # вообще открыл кликер - например ручные подарки в группе раньше).
        a.e_balance = core_balance(db, a.user_id)
        a.last_synced_at = datetime.utcnow()
        return
    cid = core_chat_id(db)
    q = db.query(func.coalesce(func.sum(PlusPoint.amount), 0)).filter(
        PlusPoint.receiver_id == a.user_id,
        PlusPoint.created_at > a.last_synced_at,
        PlusPoint.reason != 'clicker_tap',  # свои же тап-начисления не считаем "внешними" второй раз
    )
    if cid: q = q.filter(PlusPoint.chat_id == cid)
    external_delta = q.scalar() or 0
    if external_delta:
        a.e_balance = max(0, a.e_balance + int(external_delta))
    a.last_synced_at = datetime.utcnow()

def profile(db,uid):
    return db.query(Participant).filter_by(user_id=uid).first()
def account(db,uid,user=None):
    a=db.query(ClickerAccount).filter_by(user_id=uid).first()
    p=profile(db,uid)
    if not a:
        maxe=int(setting(db,'max_energy',1000)); a=ClickerAccount(user_id=uid,e_balance=core_balance(db,uid),e_cash=int(setting(db,'initial_e_cash',0)),max_energy=maxe,energy=maxe,click_power=setting_float(db,'tap_reward',1))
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

def vip_mult(db,uid):
    v=db.query(ClickerVIP).filter_by(user_id=uid).first()
    if not v:return 1
    if v.expires_at and v.expires_at<=datetime.utcnow(): v.level=0;v.multiplier=1;db.commit();return 1
    return max(1,int(v.multiplier or 1))

def regen(db,a):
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
            gain_full=minutes*auto_rate_per_min*vip_mult(db,a.user_id)
            # 0 = без дневного лимита. Существующий пользовательский лимит,
            # если администратор его специально задал, продолжает работать.
            today_start=datetime.utcnow().replace(hour=0,minute=0,second=0,microsecond=0)
            earned_today_auto=db.query(func.coalesce(func.sum(PlusPoint.amount),0)).filter(
                PlusPoint.receiver_id==a.user_id, PlusPoint.reason=='clicker_auto',
                PlusPoint.amount>0, PlusPoint.created_at>=today_start
            ).scalar() or 0
            raw_cap=setting(db,'daily_e_cap_auto','0')
            try: daily_cap_auto=int(raw_cap)
            except (TypeError,ValueError): daily_cap_auto=0
            gain=max(0,gain_full if daily_cap_auto<=0 else min(gain_full,daily_cap_auto-int(earned_today_auto)))
            if gain>0:
                # По просьбе Ивана: баллы копятся ЛОКАЛЬНО (мгновенно видны
                # игроку), а в общий счёт бота уходят ТОЛЬКО по заявке на
                # вывод, которую подтверждает админ - не автоматически по
                # порогу. См. create_withdrawal_request/approve_withdrawal.
                a.e_balance=(a.e_balance or 0)+int(gain)
                a.pending_sync_e=(a.pending_sync_e or 0)+int(gain)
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
    vip_multiplier=vip_mult(db,uid)
    click_multiplier=active_clicker_multiplier(db, a)
    today_start=datetime.utcnow().replace(hour=0,minute=0,second=0,microsecond=0)
    earned_today=float(db.query(func.coalesce(func.sum(ClickerTap.gain),0)).filter(ClickerTap.user_id==uid,ClickerTap.created_at>=today_start).scalar() or 0)
    # Сколько E игрок реально заработал именно внутри Clicker (тапы + автодобыча).
    # Это отдельная статистика профиля и НЕ XP: раньше карточка "Заработано"
    # показывала a.xp и ошибочно подписывала его как E.
    earned_total=int(db.query(func.coalesce(func.sum(PlusPoint.amount),0)).filter(
        PlusPoint.receiver_id==uid, PlusPoint.reason.in_(['clicker_tap','clicker_auto']), PlusPoint.amount>0
    ).scalar() or 0)
    daily_cap=daily_cap_setting(db,'daily_e_cap_tap',4)+max(0,a.click_power-1)
    real_tap_reward=max(0.01,a.click_power)*click_multiplier*vip_multiplier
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
    second = db.query(Participant).filter_by(user_id=-uid).first()
    # БАГ, который это чинит: тот же самый запрос выполнялся ДВАЖДЫ подряд
    # для одного и того же значения - на локальном SQLite разница была
    # незаметна, но на сетевой PostgreSQL (после переезда на bothost)
    # каждый лишний запрос - это отдельный round-trip по сети.
    active_profile_setting = db.query(Settings).filter_by(key=f'active_profile_{uid}').first()
    active_slot = '2' if second and active_profile_setting and active_profile_setting.value == '2' else '1'
    # Профильная статистика (тапы всего, друзья, место в рейтинге,
    # достижения) - для карточек в стиле "Тапов / Заработано / Друзей /
    # Рейтинг" на странице профиля.
    total_taps=db.query(func.count(ClickerTap.id)).filter_by(user_id=uid).scalar() or 0
    friends_count=db.query(func.count(ClickerFriend.id)).filter_by(user_id=uid).scalar() or 0
    ach_defs=achievement_defs(db)
    ach_unlocked=db.query(func.count(ClickerAchievement.id)).filter_by(user_id=uid).scalar() or 0
    rank_row=db.query(ClickerAccount.user_id,func.row_number().over(order_by=ClickerAccount.xp.desc()).label('rn')).subquery()
    rank=db.query(rank_row.c.rn).filter(rank_row.c.user_id==uid).scalar() or 0
    catalog={c.key:c for c in db.query(ClickerGiftCatalog).all()}
    gift_rows=db.query(ClickerGiftPurchase).filter_by(recipient_id=uid).order_by(ClickerGiftPurchase.id.desc()).limit(12).all()
    my_gifts=[{'key':g.gift_key,'name':(catalog[g.gift_key].name if g.gift_key in catalog else g.gift_key),'icon':(catalog[g.gift_key].icon if g.gift_key in catalog else '🎁'),'type':'ordinary' if (g.currency or 'E-Cash')=='E' else 'premium'} for g in gift_rows]
    # Тот же класс бага, что и с active_slot выше - убираем повторный
    # запрос той же самой строки.
    auto_upgrade_row = db.query(ClickerUpgrade).filter_by(user_id=uid,kind='auto').first()
    auto_per_sec_display = auto_upgrade_row.level if auto_upgrade_row else (1 if a.auto_per_sec>0 else 0)
    return {
      'user_id':uid,'name':a.display_name,'tag':a.game_tag,'username':a.username,
      'e':a.e_balance,'e_cash':a.e_cash,'xp':a.xp,'level':a.level,'xp_next':a.level*5000,'energy':a.energy,'max_energy':a.max_energy,
      'click_power':a.click_power,'auto_per_sec':auto_per_sec_display,'multiplier':click_multiplier,'multiplier_expires_at':a.multiplier_expires_at.isoformat() if a.multiplier_expires_at else None,'multiplier_seconds_left':max(0,int((a.multiplier_expires_at-datetime.utcnow()).total_seconds())) if a.multiplier_expires_at else 0,'auto_enabled':auto_enabled,
      'total_taps':int(total_taps),'friends_count':int(friends_count),'rank':int(rank),
      'achievements_unlocked':int(ach_unlocked),'achievements_total':len(ach_defs),'my_gifts':my_gifts,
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
      'earned_today':round(earned_today,2),'earned_total':earned_total,'online':int(online),'vip_level':db.query(ClickerVIP).filter_by(user_id=uid).first().level if db.query(ClickerVIP).filter_by(user_id=uid).first() else 0
    }

async def me(req):
    uid,u=auth(req);db=SessionLocal()
    try:return j(payload(db,uid,u))
    finally:db.close()
async def click(req):
    uid,u=auth(req);db=SessionLocal()
    try:
        a=account(db,uid,u);ban=banned_error(a)
        if ban:return ban
        regen(db,a)
        active_clicker_multiplier(db, a)
        if a.energy<=0:return j({'error':'Недостаточно энергии','state':payload(db,uid,u)},409)
        # БАЛАНС ЭКОНОМИКИ: энергия (max_energy=1000) намеренно оставлена
        # "богатой" визуально - тапать приятно, и дневные задания вроде
        # "100 кликов" остаются выполнимыми. Но РЕАЛЬНЫЙ заработок баллов
        # "Е" от тапа ограничен ОТДЕЛЬНЫМ суточным лимитом
        # (daily_e_cap_tap) - именно он не даёт набрать 100 баллов за
        # полчаса. XP насчитывается полностью всегда (прогресс уровня не
        # должен упираться в лимит по деньгам), а вот сами баллы "Е" -
        # только до дневного потолка, дальше тапы всё ещё тратят энергию
        # и дают XP, но баллов уже не приносят (до следующих суток).
        today_start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
        earned_today = db.query(func.coalesce(func.sum(ClickerTap.gain), 0)).filter(
            ClickerTap.user_id == uid, ClickerTap.created_at >= today_start
        ).scalar() or 0
        # Потолок растёт вместе с прокачкой click_power (+1 к потолку за
        # каждый уровень сверх базового) - иначе прокачка вообще не влияла
        # бы на скорость, только позволяла бы упираться в тот же потолок
        # за меньшее число тапов. Именно так прокачанный игрок реально
        # добирается до 100 баллов быстрее, а не просто удобнее.
        daily_cap = daily_cap_setting(db, 'daily_e_cap_tap', 4) + max(0, a.click_power - 1)
        # tap_reward можно настроить дробным (например 0.1 E за тап) - по
        # просьбе. Реальный баланс E в базе - ВСЕГДА целые числа (общий
        # счёт с репутацией "+" в группе, туда дробные записывать нельзя),
        # поэтому дробная часть копится в a.tap_fraction и списывается в
        # баланс только когда наберётся хотя бы 1 целая E - а вот
        # ОТОБРАЖЕНИЕ (что видит игрок за один тап и "летящее" +E)
        # показывает честную дробную величину gain_full, а не то, что
        # реально долетело до баланса в этот конкретный клик.
        gain_full = max(0.01, a.click_power) * active_clicker_multiplier(db, a) * vip_mult(db, uid)
        gain_display = min(gain_full, max(0, daily_cap - earned_today))
        a.energy -= 1
        a.xp += gain_full
        credited = 0
        if gain_display > 0:
            a.tap_fraction = (a.tap_fraction or 0.0) + gain_display
            credited = int(a.tap_fraction)
            a.tap_fraction -= credited
            if credited > 0:
                # БАГ, который это чинит: раньше каждый тап, который что-то
                # засчитывал, СРАЗУ писал в PlusPoint (таблица бота, теперь
                # на отдельном сетевом PostgreSQL) - отдельный запрос на
                # КАЖДЫЙ такой тап. Теперь баллы сразу видны игроку
                # (локальный e_balance обновляется мгновенно), а в общий
                # счёт бота уходят ТОЛЬКО по заявке на вывод, которую
                # подтверждает админ - не автоматически.
                a.e_balance = (a.e_balance or 0) + credited
                a.pending_sync_e = (a.pending_sync_e or 0) + credited
        db.add(ClickerTap(user_id=uid, gain=gain_display))
        level_up(a)
        log_action(db, uid, 'click')

        # Сначала гарантированно фиксируем сам клик. Раньше здесь commit() и
        # формирование полного state были одним выражением: если любой
        # дополнительный запрос внутри payload() падал на старой/частично
        # обновлённой БД, уже совершённый клик превращался для фронтенда в
        # HTTP 500. В итоге монета визуально не реагировала, хотя проблема
        # была уже после записи клика.
        db.commit()

        try:
            state = payload(db, uid, u)
        except Exception:
            # Сам клик уже сохранён. Возвращаем минимально необходимое
            # состояние, чтобы UI не показывал ложный HTTP 500 и продолжал
            # работать даже при проблеме в дополнительной статистике.
            log.exception('click state refresh failed for uid=%s', uid)
            a = account(db, uid, u)
            regen(db, a)
            a.e_balance = core_balance(db, uid)
            state = {
                'user_id': uid,
                'name': a.display_name or u.get('first_name', 'Игрок'),
                'tag': a.game_tag or '',
                'username': a.username or u.get('username', ''),
                'e': a.e_balance,
                'e_cash': int(a.e_cash or 0),
                'xp': int(a.xp or 0),
                'level': int(a.level or 1),
                'xp_next': int((a.level or 1) * 5000),
                'energy': int(a.energy or 0),
                'max_energy': int(a.max_energy or 1000),
                'click_power': float(a.click_power or 1),
                'tap_reward': round(float(a.click_power or 1), 2),
                'tap_available': round(float(gain_display), 2),
                'daily_tap_cap': daily_cap,
                'earned_today': round(float(earned_today + gain_display), 2),
                'earned_total': 0,
                'online': 0,
                'auto_per_sec': 0,
                'auto_enabled': True,
                'multiplier': int(a.multiplier or 1),
                'multiplier_expires_at': None,
                'multiplier_seconds_left': 0,
                'energy_regen_seconds': max(1, int(setting(db, 'energy_regen_seconds', 60))),
                'energy_seconds_to_next': 0,
                'total_taps': 0,
                'friends_count': 0,
                'rank': 0,
                'achievements_unlocked': 0,
                'achievements_total': 0,
                'my_gifts': [],
                'is_admin': is_admin(db, uid),
                'is_super_admin': is_super_admin(db, uid),
                'is_moderator': False,
                'admin_role': None,
                'admin_perms': [],
                'bot_role': 'pending',
                'bot_profile': {
                    'name': a.display_name or u.get('first_name', 'Игрок'),
                    'nickname': '',
                    'tag': a.game_tag or '',
                    'username': a.username or u.get('username', ''),
                    'status': '⏳ Ожидает выбора роли',
                    'role': 'pending',
                    'paid': False,
                    'tickets': 0,
                    'ruby_amount': 0,
                    'total_price': 0,
                    'active_slot': '1',
                    'has_second_profile': False,
                },
            }

        return j({'ok': True, 'gain': round(gain_display, 2), 'capped': gain_display < gain_full, 'daily_cap': daily_cap, 'earned_today': earned_today + gain_display, 'state': state})
    except Exception as e:
        db.rollback()
        log.exception('click failed for uid=%s', uid)
        return j({'error': str(e)}, 500)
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
        price,value=resolve_upgrade_level(db,c,level);a.e_balance=core_balance(db,uid)
        if a.e_balance<price:return j({'error':'Недостаточно E'},409)
        core_delta(db,uid,-price,giver=uid,reason='clicker_upgrade');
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
        account(db,uid,u);rows=db.query(ClickerGiftCatalog).filter_by(active=True).order_by(ClickerGiftCatalog.id).all()
        friend_ids=[x.friend_id for x in db.query(ClickerFriend).filter_by(user_id=uid,status='accepted').all()]
        fav=[x.gift_key for x in db.query(ClickerGiftFavorite).filter_by(user_id=uid).all()]
        friend_gifts=[x.gift_key for x in db.query(ClickerGiftPurchase).filter(ClickerGiftPurchase.user_id==uid,ClickerGiftPurchase.recipient_id.in_(friend_ids)).distinct().all()] if friend_ids else []
        return j({'balance':db.query(ClickerAccount).filter_by(user_id=uid).first().e_cash,'e_balance':core_balance(db,uid),'gifts':[{'key':x.key,'name':x.name,'price':x.price,'icon':x.icon,'currency':x.currency or 'E-Cash','type':'ordinary' if (x.currency or 'E-Cash')=='E' else 'premium','preview_url':x.preview_url or ''} for x in rows],'friends':friend_ids,'favorites':fav,'friend_gifts':friend_gifts})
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
        recipient=int(d.get('recipient_id') or 0);ruser=db.query(Participant).filter_by(user_id=recipient).first() if recipient else None
        if not ruser:return j({'error':'Укажите реального получателя'},400)
        if recipient==uid:return j({'error':'Нельзя подарить самому себе'},400)
        a=account(db,uid,u);ban=banned_error(a)
        if ban:return ban
        currency=g.currency or 'E-Cash'
        if currency=='E':
            balance=core_balance(db,uid)
            if balance<g.price:return j({'error':'Недостаточно E-баллов'},409)
            core_delta(db,uid,-g.price,giver=uid,reason='gift_purchase')
        else:
            if a.e_cash<g.price:return j({'error':'Недостаточно E-Cash'},409)
            a.e_cash-=g.price
        db.add(ClickerGiftPurchase(user_id=uid,recipient_id=recipient,gift_key=g.key,price=g.price,currency=currency));
        db.add(ClickerNotification(recipient_id=recipient,title='🎁 Вам отправили подарок!',text=f'{a.display_name or u.get("first_name", "Игрок")} отправил вам «{g.name}» за {g.price} {currency}.',status='created',media_url=g.media_url or ''))
        log_activity(db,recipient,'🎁',f'Получил «{g.name}» от {a.display_name or "игрока"}')
        log_activity(db,uid,'🎁',f'Отправил «{g.name}»')
        db.commit()
        return j({'ok':True,'balance':a.e_cash,'e_balance':core_balance(db,uid),'currency':currency,'state':payload(db,uid,u)})
    finally:db.close()
async def gift_history(req):
    uid,_=auth(req);db=SessionLocal()
    try:
        rows=db.query(ClickerGiftPurchase).filter((ClickerGiftPurchase.user_id==uid)|(ClickerGiftPurchase.recipient_id==uid)).order_by(ClickerGiftPurchase.id.desc()).limit(100).all();return j({'rows':[{'id':x.id,'sender':x.user_id,'recipient':x.recipient_id,'gift_key':x.gift_key,'price':x.price,'currency':getattr(x,'currency',None) or (db.query(ClickerGiftCatalog).filter_by(key=x.gift_key).first().currency if db.query(ClickerGiftCatalog).filter_by(key=x.gift_key).first() else 'E-Cash'),'created_at':x.created_at.isoformat()} for x in rows]})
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
    """Общий каталог игроков Clicker.
    Это НЕ список личных сообщений: здесь показываются все зарегистрированные
    в Clicker пользователи, чтобы любой игрок мог открыть их публичный профиль.
    Личные диалоги по-прежнему получают данные только через /api/private/users.
    """
    uid,_=auth(req); db=SessionLocal()
    try:
        q=str(req.query.get('q') or '').strip().lower()
        rows=db.query(ClickerAccount).filter(ClickerAccount.banned.is_(False)).all()
        out=[]
        for a in rows:
            name=a.display_name or 'Игрок'; username=a.username or ''; tag=a.game_tag or ''
            if q and q not in str(a.user_id).lower() and q not in name.lower() and q not in username.lower() and q not in tag.lower():
                continue
            out.append({'user_id':a.user_id,'name':name,'username':username,'tag':tag,'level':int(a.level or 1),'e':int(core_balance(db,a.user_id))})
        out.sort(key=lambda x:(x['name'].lower(), x['user_id']))
        return j({'users':out})
    finally: db.close()
async def player_profile(req):
    """Публичный профиль другого игрока: уровень, полученные достижения и
    подарки-витрина (последние полученные) - для раздела 'Игроки', плюс
    кнопка 'Написать' там же ведёт в личные сообщения с этим игроком."""
    uid,_=auth(req);other=int(req.query.get('user_id') or 0)
    if not other:return j({'error':'Некорректный пользователь'},400)
    db=SessionLocal()
    try:
        a=db.query(ClickerAccount).filter_by(user_id=other).first()
        if not a:return j({'error':'Игрок не найден'},404)
        defs=achievement_defs(db)
        got={x.key for x in db.query(ClickerAchievement).filter_by(user_id=other)}
        ach=[{'key':x['key'],'title':x['title'],'icon':x.get('icon','⭐')} for x in defs if x['key'] in got]
        catalog={c.key:c for c in db.query(ClickerGiftCatalog).all()}
        gift_rows=db.query(ClickerGiftPurchase).filter_by(recipient_id=other).order_by(ClickerGiftPurchase.id.desc()).limit(30).all()
        gifts_out=[{'key':g.gift_key,'name':(catalog[g.gift_key].name if g.gift_key in catalog else g.gift_key),'icon':(catalog[g.gift_key].icon if g.gift_key in catalog else '🎁'),'currency':g.currency or 'E-Cash','type':'ordinary' if (g.currency or 'E-Cash')=='E' else 'premium','preview_url':(catalog[g.gift_key].preview_url or '') if g.gift_key in catalog else '','media_url':(catalog[g.gift_key].media_url or '') if g.gift_key in catalog else ''} for g in gift_rows]
        total_taps=db.query(func.count(ClickerTap.id)).filter_by(user_id=other).scalar() or 0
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
        p=db.query(Participant).filter(Participant.username.ilike(target)).first()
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
        a=account(db,uid,u)
        name=a.display_name or u.get('first_name') or f'User {uid}'
        db.add(ClickerNotification(recipient_id=other,title='👥 Новая заявка в друзья',
                                    text=f'{name} хочет добавить вас в друзья',
                                    button_text='Открыть профиль',button_url=f'clicker://profile/{uid}'))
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
            a=account(db,uid,u)
            name=a.display_name or u.get('first_name') or f'User {uid}'
            db.add(ClickerNotification(recipient_id=other,title='✅ Заявка в друзья принята',
                                        text=f'{name} принял(а) вашу заявку в друзья',
                                        button_text='Открыть профиль',button_url=f'clicker://profile/{uid}'))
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
            # БАГ, который это чинит: лайк/дизлайк раньше вообще не создавал
            # ClickerNotification (в отличие от подписки, см. toggle_subscribe
            # ниже) - тот, кому поставили оценку, никак об этом не узнавал.
            if row:row.value=value
            else:db.add(ClickerVote(voter_id=uid,target_id=other,value=value))
            a=account(db,uid,u)
            name=a.display_name or u.get('first_name') or f'User {uid}'
            if value==1:db.add(ClickerNotification(recipient_id=other,title='👍 Вам поставили лайк',text=f'{name} оценил(а) ваш профиль',button_text='Открыть профиль',button_url=f'clicker://profile/{uid}'))
            else:db.add(ClickerNotification(recipient_id=other,title='👎 Вам поставили дизлайк',text=f'{name} поставил(а) дизлайк вашему профилю',button_text='Открыть профиль',button_url=f'clicker://profile/{uid}'))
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
            a=account(db,uid,u)
            name=a.display_name or u.get('first_name') or f'User {uid}'
            db.add(ClickerNotification(recipient_id=other,title='🔔 Новый подписчик',text=f'{name} подписался(-ась) на вас',button_text='Открыть профиль',button_url=f'clicker://profile/{uid}'))
        elif not sub and row:
            db.delete(row)
        db.commit()
        subscribers_count=db.query(func.count(ClickerSubscription.id)).filter_by(target_id=other).scalar() or 0
        return j({'ok':True,'is_subscribed':sub,'subscribers_count':int(subscribers_count)})
    finally:db.close()
async def transfer(req):
    uid,u=auth(req);d=await req.json();amount=int(d.get('amount',0));recipient_id=int(d.get('recipient_id') or 0);target=str(d.get('recipient','')).lstrip('@');db=SessionLocal()
    try:
        p=db.query(Participant).filter_by(user_id=recipient_id).first() if recipient_id else db.query(Participant).filter(Participant.username.ilike(target)).first()
        if amount<=0 or not p:return j({'error':'Некорректный получатель или сумма'},400)
        if p.user_id==uid:return j({'error':'Нельзя отправить самому себе'},400)
        a=account(db,uid,u);ban=banned_error(a)
        if ban:return ban
        a.e_balance=core_balance(db,uid)
        if a.e_balance<amount:return j({'error':'Недостаточно E-баллов'},409)
        # По просьбе: лимита на СУММУ/частоту переводов внутри кликера нет
        # (можно переводить сколько угодно, было бы на балансе), но берётся
        # заметная комиссия - именно она, а не потолок, защищает экономику
        # от злоупотребления неограниченными переводами. Комиссия "сгорает"
        # (никому не начисляется), получатель видит меньше, чем отправитель
        # заплатил - размер % настраивается через админку (Настройки).
        commission_percent=max(0,min(100,int(setting(db,'transfer_commission_percent',30))))
        commission=amount*commission_percent//100
        received=amount-commission
        core_delta(db,uid,-amount,giver=uid,reason='clicker_transfer')
        core_delta(db,p.user_id,received,giver=uid,reason='clicker_transfer')
        db.add(ClickerTransfer(sender_id=uid,receiver_id=p.user_id,amount=received,commission=commission))
        log_action(db,uid,'transfer',detail=f'{p.user_id}:{amount}(комиссия {commission})')
        db.commit();return j({'ok':True,'sent':amount,'commission':commission,'commission_percent':commission_percent,'received':received,'state':payload(db,uid,u)})
    finally:db.close()
async def leaderboard(req):
    uid,_=auth(req)
    period=req.query.get('period','week')
    if period not in ('week','month','all'):
        period='week'
    now=time.time()
    cached=_LEADERBOARD_CACHE.get(period)
    # Cache stores ranked rows plus generated timestamp. Per-user `me` is built
    # below, so one cached ranking can safely serve every user.
    if cached and now-cached['ts'] < LEADERBOARD_CACHE_SECONDS:
        ranked=cached['rows']
        me_row=None
        for row in ranked:
            if row['user_id']==uid:
                me_row=dict(row);me_row['is_me']=True;break
        if me_row is None:
            db=SessionLocal()
            try:
                a=account(db,uid)
                me_row={'position':0,'user_id':uid,'name':a.display_name or 'Игрок','username':a.username,'tag':a.game_tag,'level':a.level,'xp':0,'e':a.e_balance,'is_me':True}
            finally:db.close()
        return j({'rows':ranked,'me':me_row,'cached_for_seconds':LEADERBOARD_CACHE_SECONDS})

    db=SessionLocal()
    try:
        excluded_ids=set(_bot_admin_ids(db))
        excluded_ids.update(x.user_id for x in db.query(SalariedAdmin).all())
        vals=[]
        if period=='all':
            rows=db.query(ClickerAccount).all()
            vals=[(a,int(a.xp or 0),core_balance(db,a.user_id)) for a in rows if a.user_id not in excluded_ids]
            vals.sort(key=lambda t:(t[2],t[1]),reverse=True)
        else:
            since={'week':datetime.utcnow()-timedelta(days=7),'month':datetime.utcnow()-timedelta(days=30)}[period]
            cid=core_chat_id(db)
            pq=db.query(PlusPoint.receiver_id,func.sum(PlusPoint.amount)).filter(PlusPoint.created_at>=since)
            if cid:pq=pq.filter(PlusPoint.chat_id==cid)
            q=pq.group_by(PlusPoint.receiver_id).order_by(func.sum(PlusPoint.amount).desc()).limit(100).all()
            for u,v in q:
                if u in excluded_ids: continue
                a=account(db,u);period_e=int(v or 0);vals.append((a,period_e,period_e))
        out=[]
        for i,(a,xp,e) in enumerate(vals[:100],1):
            p=profile(db,a.user_id)
            out.append({'position':i,'user_id':a.user_id,'name':a.display_name or (p.name if p else 'Игрок'),'username':a.username or (p.username if p else ''),'tag':a.game_tag,'level':a.level,'xp':xp,'e':e})
        _LEADERBOARD_CACHE[period]={'ts':now,'rows':out}
        me_row=None
        for row in out:
            if row['user_id']==uid:
                me_row=dict(row);me_row['is_me']=True;break
        if me_row is None and uid not in excluded_ids:
            a=account(db,uid)
            me_row={'position':0,'user_id':uid,'name':a.display_name or 'Игрок','username':a.username,'tag':a.game_tag,'level':a.level,'xp':0,'e':a.e_balance,'is_me':True}
        return j({'rows':out,'me':me_row,'cached_for_seconds':LEADERBOARD_CACHE_SECONDS})
    finally:
        db.close()

async def events(req):
    uid,_=auth(req);db=SessionLocal()
    try:
        out=[]
        for x in db.query(ClickerEvent).filter_by(active=True).all():
            joined=bool(db.query(ClickerEventParticipation).filter_by(event_id=x.id,user_id=uid).first());out.append({'id':x.id,'source':'clicker','title':x.title,'description':x.description,'button_text':'Участвуете' if joined else x.button_text,'button_url':x.button_url,'media_url':x.media_url,'has_form':bool(x.has_form),'joined':joined})
        for g in db.query(Giveaway).filter_by(is_active=True).order_by(Giveaway.id.desc()).limit(50):
            joined=bool(db.query(GiveawayParticipant).filter_by(giveaway_id=g.id,user_id=uid).first());out.append({'id':g.id,'source':'giveaway','title':g.description or f'SCM Giveaway #{g.id}','description':f'{g.event_day:02d}.{g.event_month:02d}.{g.event_year} {g.event_time}','button_text':'Участвуете' if joined else 'Участвовать','button_url':'','joined':joined})
        return j({'events':out})
    finally:db.close()
async def event_join(req):
    uid,u=auth(req);d=await req.json();eid=int(d.get('event_id',0));source=d.get('source','clicker');db=SessionLocal()
    try:
        ban=banned_error(account(db,uid,u))
        if ban:return ban
        if source=='giveaway':
            g=db.query(Giveaway).filter_by(id=eid,is_active=True).first()
            if not g:return j({'error':'Розыгрыш не найден'},404)
            if not db.query(GiveawayParticipant).filter_by(giveaway_id=eid,user_id=uid).first():
                p=profile(db,uid);db.add(GiveawayParticipant(giveaway_id=eid,user_id=uid,name=p.name if p else '',username=p.username if p else '',tickets=1,status='pending'))
        else:
            e=db.query(ClickerEvent).filter_by(id=eid,active=True).first()
            if not e:return j({'error':'Событие не найдено'},404)
            if not db.query(ClickerEventParticipation).filter_by(event_id=eid,user_id=uid).first():db.add(ClickerEventParticipation(event_id=eid,user_id=uid))
        db.commit();return j({'ok':True,'joined':True})
    finally:db.close()
async def event_register(req):
    """Регистрация на событие с формой (имя/телефон/участие) - для событий с
    has_form=True. Отдельно от простого event_join (кнопка без формы)."""
    uid,u=auth(req);d=await req.json();eid=int(d.get('event_id',0));db=SessionLocal()
    try:
        ban=banned_error(account(db,uid,u))
        if ban:return ban
        e=db.query(ClickerEvent).filter_by(id=eid,active=True).first()
        if not e:return j({'error':'Событие не найдено'},404)
        name=str(d.get('name','')).strip()[:255];phone=str(d.get('phone','')).strip()[:50]
        if not name or not phone:return j({'error':'Укажите имя и номер телефона'},400)
        wants=bool(d.get('wants',True))
        existing=db.query(ClickerEventRegistration).filter_by(event_id=eid,user_id=uid).first()
        if existing:existing.name=name;existing.phone=phone;existing.wants=wants
        else:db.add(ClickerEventRegistration(event_id=eid,user_id=uid,name=name,phone=phone,wants=wants))
        if not db.query(ClickerEventParticipation).filter_by(event_id=eid,user_id=uid).first():db.add(ClickerEventParticipation(event_id=eid,user_id=uid))
        db.commit();return j({'ok':True})
    finally:db.close()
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
        r.streak=r.streak+1 if r.last_claim and (now-r.last_claim).total_seconds()<172800 else 1;base=int(setting(db,'daily_bonus_base',1));cap=int(setting(db,'daily_bonus_cap',30));reward=min(cap,base*r.streak)*vip_mult(db,uid);core_delta(db,uid,reward,reason='daily_bonus');a.xp+=reward;level_up(a);r.last_claim=now
        log_activity(db,uid,'🎁',f'Собрал ежедневный бонус +{int(reward)} E (серия {r.streak})')
        db.commit();return j({'ok':True,'reward':reward,'streak':r.streak,'state':payload(db,uid,u)})
    finally:db.close()

def achievement_defs(db):
    raw=setting(db,'achievement_config','')
    if raw:
        try:return json.loads(raw)
        except:pass
    return [{'key':'guest','title':'Гость без очереди','description':'Привилегия за 100 E','cost':100,'condition':'balance','target':100,'icon':'⭐'},{'key':'click_100k','title':'Король кликов','description':'100 000 E кликами','cost':0,'condition':'tap_gain','target':100000,'icon':'🏆'},{'key':'gift_10','title':'Щедрый игрок','description':'10 подарков','cost':0,'condition':'gifts','target':10,'icon':'🎁'}]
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
        cost=int(x.get('cost',0));a.e_balance=core_balance(db,uid)
        if cost:
            if a.e_balance<cost:return j({'error':'Недостаточно E'},409)
            core_delta(db,uid,-cost,giver=uid,reason='achievement_activate')
        db.add(ClickerAchievement(user_id=uid,key=key))
        log_activity(db,uid,x.get('icon','⭐'),f'Открыл достижение «{x["title"]}»')
        if key=='guest':
            # "Гость без очереди" - реальное назначение роли/списание мест
            # происходит ТОЛЬКО в самом боте (там же, где и обычная запись
            # гостем за баллы) - тут мы просто направляем игрока туда, чтобы
            # не дублировать проверку лимита мест в двух местах и не
            # разойтись с ней. Достижение сбрасывается заново при каждом
            # новом открытии сбора - см. mark_collection_opened в handlers.py.
            db.add(ClickerNotification(recipient_id=uid,title='🎟 Гость без очереди',
                text='Если сейчас идёт сбор и есть места гостям - откройте бота и нажмите «🎖 Гость без очереди (100+)» в главном меню, чтобы записаться.',
                status='created'))
        db.commit();return j({'ok':True,'state':payload(db,uid,u)})
    finally:db.close()
async def activity_feed(req):
    uid,_=auth(req);db=SessionLocal()
    try:
        rows=db.query(ClickerActivityLog).filter_by(user_id=uid).order_by(ClickerActivityLog.id.desc()).limit(15).all()
        return j({'activity':[{'icon':x.icon,'text':x.text,'created_at':x.created_at.isoformat()} for x in rows]})
    finally:db.close()
async def notifications(req):
    uid,_=auth(req);db=SessionLocal()
    try:
        dismissed={d.notification_id for d in db.query(ClickerNotificationDismiss).filter_by(user_id=uid).all()}
        rows=db.query(ClickerNotification).filter((ClickerNotification.recipient_id.is_(None))|(ClickerNotification.recipient_id==uid)).order_by(ClickerNotification.id.desc()).limit(50).all()
        rows=[x for x in rows if x.id not in dismissed]
        return j({'notifications':[{'id':x.id,'recipient_id':x.recipient_id,'title':x.title,'text':x.text,'tag':x.tag,'button_text':x.button_text,'button_url':x.button_url,'media_url':x.media_url,'status':x.status,'created_at':x.created_at.isoformat()} for x in rows]})
    finally:db.close()
async def notifications_clear(req):
    """Игрок чистит СВОИ уведомления в профиле - не удаляет их из базы (они
    могут быть общими для всех), просто больше не показывает у себя."""
    uid,_=auth(req);db=SessionLocal()
    try:
        rows=db.query(ClickerNotification).filter((ClickerNotification.recipient_id.is_(None))|(ClickerNotification.recipient_id==uid)).all()
        already={d.notification_id for d in db.query(ClickerNotificationDismiss).filter_by(user_id=uid).all()}
        added=0
        for x in rows:
            if x.id not in already:
                db.add(ClickerNotificationDismiss(user_id=uid,notification_id=x.id));added+=1
        db.commit();return j({'ok':True,'cleared':added})
    finally:db.close()




async def tasks(req):
    uid,u=auth(req);db=SessionLocal()
    try:
        a=account(db,uid,u);today=datetime.utcnow().strftime('%Y-%m-%d');taps=db.query(ClickerTap).filter_by(user_id=uid).filter(ClickerTap.created_at>=datetime.utcnow()-timedelta(days=1)).count();gifts=db.query(ClickerGiftPurchase).filter_by(user_id=uid).filter(ClickerGiftPurchase.created_at>=datetime.utcnow()-timedelta(days=1)).count();gain=db.query(func.coalesce(func.sum(ClickerTap.gain),0)).filter(ClickerTap.user_id==uid,ClickerTap.created_at>=datetime.utcnow()-timedelta(days=1)).scalar() or 0;out=[]
        for t in db.query(ClickerTask).filter_by(active=True).all():
            val={'taps':taps,'tap_gain':int(gain),'gifts_sent':gifts}.get(t.kind,0);period=today if t.period=='daily' else 'once';claimed=bool(db.query(ClickerTaskClaim).filter_by(task_id=t.id,user_id=uid,period_key=period).first());out.append({'id':t.id,'title':t.title,'description':t.description,'progress':val,'target':t.target,'reward_e':t.reward_e,'reward_cash':t.reward_cash,'claimed':claimed})
        return j({'tasks':out})
    finally:db.close()
async def task_claim(req):
    uid,u=auth(req);d=await req.json();db=SessionLocal()
    try:
        t=db.query(ClickerTask).filter_by(id=int(d.get('task_id')),active=True).first();
        if not t:return j({'error':'Задание не найдено'},404)
        a=account(db,uid,u);ban=banned_error(a)
        if ban:return ban
        period=datetime.utcnow().strftime('%Y-%m-%d') if t.period=='daily' else 'once'
        if db.query(ClickerTaskClaim).filter_by(task_id=t.id,user_id=uid,period_key=period).first():return j({'error':'Уже получено'},409)
        if t.kind=='taps':val=db.query(ClickerTap).filter_by(user_id=uid).filter(ClickerTap.created_at>=datetime.utcnow()-timedelta(days=1)).count()
        elif t.kind=='tap_gain':val=db.query(func.coalesce(func.sum(ClickerTap.gain),0)).filter(ClickerTap.user_id==uid,ClickerTap.created_at>=datetime.utcnow()-timedelta(days=1)).scalar() or 0
        else:val=db.query(ClickerGiftPurchase).filter_by(user_id=uid).count()
        if val<t.target:return j({'error':'Задание ещё не выполнено'},409)
        if t.reward_e:core_delta(db,uid,t.reward_e,reason='task_reward');a.xp+=t.reward_e
        a.e_cash+=t.reward_cash;db.add(ClickerTaskClaim(task_id=t.id,user_id=uid,period_key=period));level_up(a)
        log_activity(db,uid,'✅',f'Выполнил задание «{t.title}»')
        db.commit();return j({'ok':True,'state':payload(db,uid,u)})
    finally:db.close()
async def vip(req):
    uid,_=auth(req);db=SessionLocal()
    try:
        rows=db.query(ClickerVIPCatalog).filter_by(active=True).order_by(ClickerVIPCatalog.level).all();v=db.query(ClickerVIP).filter_by(user_id=uid).first();return j({'current':{'level':v.level,'expires_at':v.expires_at.isoformat() if v and v.expires_at else None} if v else {'level':0,'expires_at':None},'levels':[{'level':x.level,'title':x.title,'price':x.price,'days':x.days,'multiplier':x.multiplier,'description':x.description} for x in rows]})
    finally:db.close()
async def vip_buy(req):
    uid,u=auth(req);d=await req.json();db=SessionLocal()
    try:
        c=db.query(ClickerVIPCatalog).filter_by(level=int(d.get('level')),active=True).first();
        if not c:return j({'error':'VIP не найден'},404)
        a=account(db,uid,u);ban=banned_error(a)
        if ban:return ban
        if a.e_cash<c.price:return j({'error':'Недостаточно E-Cash'},409)
        a.e_cash-=c.price;v=db.query(ClickerVIP).filter_by(user_id=uid).first();start=max(datetime.utcnow(),v.expires_at) if v and v.expires_at else datetime.utcnow()
        if not v:
            v=ClickerVIP(user_id=uid);db.add(v)
            try:
                db.flush()
            except IntegrityError:
                # Та же гонка - двойной клик "Купить VIP" мог создать два
                # параллельных потока, оба видящих "записи VIP ещё нет".
                # После rollback все несохранённые изменения в этой сессии
                # (включая списание a.e_cash выше) отменяются - применяем
                # списание заново к свежепрочитанным записям.
                db.rollback()
                a=account(db,uid,u)
                a.e_cash-=c.price
                v=db.query(ClickerVIP).filter_by(user_id=uid).first()
                start=max(datetime.utcnow(),v.expires_at) if v.expires_at else datetime.utcnow()
        v.level=c.level;v.multiplier=c.multiplier;v.expires_at=start+timedelta(days=c.days);db.commit();return j({'ok':True,'state':payload(db,uid,u)})
    finally:db.close()

async def ecash_packages(req):
    uid,_=auth(req);db=SessionLocal()
    try:
        rows=db.query(ClickerEcashPackage).filter_by(active=True).order_by(ClickerEcashPackage.stars_price).all()
        return j({'packages':[{'key':x.key,'title':x.title,'amount':x.amount,'stars_price':x.stars_price} for x in rows]})
    finally:db.close()

async def ecash_buy(req):
    """Создаёт настоящий счёт в Telegram Stars (createInvoiceLink) - оплата
    происходит ВНУТРИ Telegram, никаких сторонних платёжных страниц. E-Cash
    зачисляется НЕ отсюда - только после того, как бот (handlers.py)
    получит подтверждённый successful_payment от Telegram. Фронтенд после
    получения invoice_link должен вызвать Telegram.WebApp.openInvoice(...)."""
    uid,u=auth(req);d=await req.json();db=SessionLocal()
    try:
        pkg=db.query(ClickerEcashPackage).filter_by(key=str(d.get('key')),active=True).first()
        if not pkg:return j({'error':'Пакет не найден'},404)
        if not BOT_TOKEN:return j({'error':'Оплата временно недоступна'},503)
        payload=f'ecash:{uid}:{pkg.key}:{int(time.time())}'
        import aiohttp as _aiohttp
        async with _aiohttp.ClientSession() as s:
            async with s.post(f'https://api.telegram.org/bot{BOT_TOKEN}/createInvoiceLink', json={
                'title': pkg.title,
                'description': f'{pkg.amount} E-Cash для SCM Clicker - внутриигровая валюта на подарки и VIP.',
                'payload': payload,
                'currency': 'XTR',
                'prices': [{'label': pkg.title, 'amount': pkg.stars_price}],
            }) as r:
                tg_resp=await r.json()
        if not tg_resp.get('ok'):
            log_action(db,uid,'ecash_invoice_failed',status='error',detail=str(tg_resp.get('description','')))
            db.commit()
            return j({'error': tg_resp.get('description','Не удалось создать счёт')},502)
        db.add(ClickerEcashPurchase(user_id=uid,package_key=pkg.key,amount=pkg.amount,stars_price=pkg.stars_price,payload=payload,status='pending'))
        log_action(db,uid,'ecash_invoice_created',detail=pkg.key)
        db.commit()
        return j({'ok':True,'invoice_link':tg_resp['result']})
    finally:db.close()

async def ecash_rate(req):
    """Курс и реквизиты для покупки E-Cash СВОБОДНОЙ суммой (оплата вне
    Telegram переводом, с проверкой чека админом) - отдельная от пакетов на
    Stars выше ветка, по просьбе: "вводят сумму, им считает стоимость".
    presets - готовые "наборы" (например 100/300/500 E-Cash) настраиваются
    админом одной строкой через запятую в Settings (ecash_manual_presets) -
    показываются в мини-приложении как кнопки быстрого выбора суммы.
    Реквизиты теперь СТРУКТУРИРОВАНЫ (ссылка+комментарий, телефон+банк+
    комментарий) вместо одного текстового поля - чтобы ссылку и номер можно
    было сделать кликабельными на экране игрока."""
    uid,u=auth(req);db=SessionLocal()
    try:
        price_per_unit=float(setting(db,'ecash_price_per_unit',1))
        min_amount=int(setting(db,'ecash_min_amount',50))
        payment_details=setting(db,'ecash_payment_details','')
        pay_link=setting(db,'ecash_pay_link','')
        pay_link_comment=setting(db,'ecash_pay_link_comment','')
        pay_phone=setting(db,'ecash_pay_phone','')
        pay_bank=setting(db,'ecash_pay_bank','')
        pay_phone_comment=setting(db,'ecash_pay_phone_comment','')
        presets_raw=setting(db,'ecash_manual_presets','')
        presets=[]
        for part in str(presets_raw).split(','):
            part=part.strip()
            if part.isdigit() and int(part)>0:
                presets.append(int(part))
        return j({'price_per_unit':price_per_unit,'min_amount':min_amount,'payment_details':payment_details,
                  'pay_link':pay_link,'pay_link_comment':pay_link_comment,'pay_phone':pay_phone,'pay_bank':pay_bank,'pay_phone_comment':pay_phone_comment,
                  'presets':presets})
    finally:db.close()

async def ecash_manual_request(req):
    """Создаёт заявку на покупку E-Cash свободной суммой - считает цену по
    курсу и возвращает реквизиты + id заявки. Дальше игрок платит ВНЕ
    Telegram (перевод по реквизитам) и присылает чек (фото) прямо боту в
    личку - см. ecash_manual_payments.py, который слушает фото именно от
    людей с незавершённой заявкой, а не вообще все фото в личке."""
    uid,u=auth(req);d=await req.json();db=SessionLocal()
    try:
        ban=banned_error(account(db,uid,u))
        if ban:return ban
        amount=int(d.get('amount') or 0)
        min_amount=int(setting(db,'ecash_min_amount',50))
        if amount<min_amount:return j({'error':f'Минимальная сумма - {min_amount} E-Cash'},400)
        # Если уже есть незавершённая заявка - не плодим новые, отдаём ту же.
        existing=db.query(ClickerEcashManualRequest).filter(
            ClickerEcashManualRequest.user_id==uid,
            ClickerEcashManualRequest.status.in_(['awaiting_receipt','pending_review'])
        ).first()
        if existing:
            return j({'ok':True,'request_id':existing.id,'amount':existing.amount,'price_rub':existing.price_rub,
                       'payment_details':setting(db,'ecash_payment_details',''),
                       'pay_link':setting(db,'ecash_pay_link',''),'pay_link_comment':setting(db,'ecash_pay_link_comment',''),
                       'pay_phone':setting(db,'ecash_pay_phone',''),'pay_bank':setting(db,'ecash_pay_bank',''),'pay_phone_comment':setting(db,'ecash_pay_phone_comment',''),
                       'status':existing.status,
                       'note':'У вас уже есть незавершённая заявка - оплатите её или дождитесь решения.'})
        price_per_unit=float(setting(db,'ecash_price_per_unit',1))
        price_rub=max(1,round(amount*price_per_unit))
        req_row=ClickerEcashManualRequest(user_id=uid,amount=amount,price_rub=price_rub,status='awaiting_receipt')
        db.add(req_row);db.commit();db.refresh(req_row)
        log_action(db,uid,'ecash_manual_request_created',detail=f'{amount} E-Cash / {price_rub}\u20bd')
        db.commit()
        return j({'ok':True,'request_id':req_row.id,'amount':amount,'price_rub':price_rub,
                   'payment_details':setting(db,'ecash_payment_details',''),
                   'pay_link':setting(db,'ecash_pay_link',''),'pay_link_comment':setting(db,'ecash_pay_link_comment',''),
                   'pay_phone':setting(db,'ecash_pay_phone',''),'pay_bank':setting(db,'ecash_pay_bank',''),'pay_phone_comment':setting(db,'ecash_pay_phone_comment','')})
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
        a.e_balance=core_balance(db,uid)
        if a.e_balance<t.price:return j({'error':'Недостаточно E-баллов'},409)
        core_delta(db,uid,-t.price,giver=uid,reason='tour_join');db.add(ClickerTourParticipant(tour_id=t.id,user_id=uid,paid_e=t.price));db.commit();return j({'ok':True,'joined':True,'state':payload(db,uid,u)})
    finally:db.close()

def admin_guard(req):
    return auth(req)

UPLOAD_DIR=os.path.join(os.path.dirname(__file__),'assets','uploads')
ALLOWED_UPLOAD_EXT={'.jpg','.jpeg','.png','.gif','.webp','.mp4','.webm','.mov','.m4v'}
ALLOWED_UPLOAD_FOLDERS={'events','gifts/E','gifts/E-Cash'}

# "Библиотека подарков" - постоянные папки ВНУТРИ самого бота (не runtime-
# аплоады, которые многие хостинги стирают при перезапуске/обновлении).
# Админ сам кидает файлы в эти папки (через файловый менеджер хостинга/FTP,
# или добавляя их в архив при следующей выкладке бота) - структура ровно
# такая, как просили: "обычные" (E-баллы) и "премиум" (E-Cash), в каждой
# отдельно PNG (заставка ДО покупки) и медиа (GIF/WebM/MP4 - ПОСЛЕ покупки).
GIFT_LIBRARY_ROOT=os.path.join(os.path.dirname(__file__),'gift_library')
GIFT_LIBRARY_CATEGORIES={'ordinary','premium','events'}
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
    if not target or not BOT_TOKEN:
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
        async with _aiohttp.ClientSession() as s:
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
                content=await r.read()
        with open(cache_path,'wb') as f:f.write(content)
        return web.FileResponse(cache_path,headers={'Cache-Control':'public, max-age=604800, immutable'})
    except Exception as e:
        log.warning(f'avatar fetch failed for {target}: {e}')
        return web.Response(status=404)
GIFT_FOLDER_TO_CATEGORY={'gifts/E':'ordinary','gifts/E-Cash':'premium','events':'events'}
async def admin_upload(req):
    """Загрузка файла с телефона - для событий и для подарков (превью PNG
    показывается ДО покупки, GIF/WebM/MP4 со звуком - ПОСЛЕ).
    folder организует файлы по папкам на сервере (только из allowlist -
    защита от произвольных путей).

    Файл (и для подарков, и для событий) автоматически уходит ПРЯМО в
    постоянную библиотеку gift_library/<ordinary|premium|events>/<png|media>/
    - не в assets/uploads (временную папку, которую некоторые хостинги
    стирают при перезапуске/обновлении бота) - по просьбе: "загружаю файлы,
    и они автоматом доставляются в те папки... и остаются там сохранно".
    Файл сохраняется под своим ИСХОДНЫМ именем (с очисткой от небезопасных
    символов), а не случайным - чтобы библиотеку было видно и вручную
    (через файловый менеджер хостинга)."""
    uid,_=admin_guard(req);db=SessionLocal()
    folder=req.query.get('folder','events')
    if folder not in ALLOWED_UPLOAD_FOLDERS:folder='events'
    perm='gifts' if folder.startswith('gifts/') else 'events'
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
        total_e=sum(core_balance(db,a.user_id) for a in db.query(ClickerAccount).all());today=datetime.utcnow().replace(hour=0,minute=0,second=0,microsecond=0);days=[]
        for i in range(6,-1,-1):
            a=today-timedelta(days=i);b=a+timedelta(days=1);days.append(db.query(ClickerTap).filter(ClickerTap.created_at>=a,ClickerTap.created_at<b).count())
        payments=[{'type':'party_payment','user_id':p.user_id,'name':p.name,'username':p.username or '','amount':int(p.total_price or 0),'currency':'RUB','description':'SCM Party участие','created_at':(p.updated_at or p.registered_at or datetime.utcnow()).isoformat()} for p in db.query(Participant).filter_by(paid=True).order_by(Participant.updated_at.desc()).limit(20)]
        return j({'players':db.query(ClickerAccount).count(),'e_total':total_e,'cash_total':int(db.query(func.coalesce(func.sum(ClickerAccount.e_cash),0)).scalar() or 0),'clicks_today':db.query(ClickerTap).filter(ClickerTap.created_at>=today).count(),'events':db.query(ClickerEvent).filter_by(active=True).count(),'tours':db.query(ClickerTour).filter_by(active=True,status='open').count(),'gifts':db.query(ClickerGiftPurchase).count(),'transfers':db.query(ClickerTransfer).count(),'messages':0,'chart':days,'recent_payments':payments})
    finally:db.close()
async def admin_users(req):
    uid,_=admin_guard(req);db=SessionLocal()
    try:
        if not has_perm(db,uid,'users'):return j({'error':'Forbidden'},403)
        out=[]
        ids=sorted({p.user_id for p in db.query(Participant).all()} | {a.user_id for a in db.query(ClickerAccount).all()}, reverse=True)
        for user_id in ids[:500]:
            a=account(db,user_id);p=profile(db,user_id);role,perms=get_role_info(db,user_id)
            out.append({'user_id':user_id,'name':a.display_name or (p.name if p else 'Игрок'),'username':a.username or (p.username if p else ''),'tag':a.game_tag or (p.game_tag if p else ''),'e':core_balance(db,user_id),'cash':a.e_cash,'level':a.level,'auto':a.auto_per_sec,'bot_role':p.role.value if p and getattr(p,'role',None) else 'pending','is_admin':is_admin(db,user_id),'is_moderator':role=='moderator','is_super_admin':is_super_admin(db,user_id),'admin_role':role,'admin_perms':sorted(perms) if role=='moderator' else [],'banned':bool(getattr(a,'banned',False))})
        db.commit();return j({'rows':out})
    finally:db.close()
async def admin_user_adjust(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'users'):return j({'error':'Forbidden'},403)
        target=int(d.get('user_id'));field=str(d.get('field'));value=int(d.get('value'))
        if field not in {'e_balance','e_cash','energy','xp'}:return j({'error':'Поле недоступно'},400)
        a=account(db,target);old=core_balance(db,target) if field=='e_balance' else getattr(a,field)
        if field=='e_balance':core_delta(db,target,value-old,giver=uid,reason='admin_adjust')
        else:setattr(a,field,max(0,value))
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
        row=db.query(Settings).filter_by(key='dynamic_admin_ids').first()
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
        else:db.add(Settings(key='dynamic_admin_ids',value=value))
        _save_admin_roles(db,roles)
        log_action(db,uid,'admin_set_role',detail=f'{target}:{role}');db.commit()
        return j({'ok':True,'role':role})
    finally:db.close()
async def admin_catalog(req):
    uid,_=admin_guard(req);db=SessionLocal()
    try:
        if not is_admin(db,uid):return j({'error':'Forbidden'},403)
        gifts=[{'id':x.id,'key':x.key,'name':x.name,'price':x.price,'icon':x.icon,'currency':x.currency or 'E-Cash','active':x.active,'preview_url':x.preview_url or '','media_url':x.media_url or ''} for x in db.query(ClickerGiftCatalog).all()];ups=[{'id':x.id,'kind':x.kind,'title':x.title,'base_price':x.base_price,'value':x.value,'description':x.description,'active':x.active} for x in db.query(ClickerUpgradeCatalog).all()];vip=[{'id':x.id,'level':x.level,'title':x.title,'price':x.price,'days':x.days,'multiplier':x.multiplier,'description':x.description,'active':x.active} for x in db.query(ClickerVIPCatalog).all()];tasks=[{'id':x.id,'title':x.title,'description':x.description,'kind':x.kind,'target':x.target,'reward_e':x.reward_e,'reward_cash':x.reward_cash,'period':x.period,'active':x.active} for x in db.query(ClickerTask).all()];ecash=[{'id':x.id,'key':x.key,'title':x.title,'amount':x.amount,'stars_price':x.stars_price,'active':x.active} for x in db.query(ClickerEcashPackage).all()];return j({'gifts':gifts,'upgrades':ups,'vip':vip,'tasks':tasks,'ecash_packages':ecash})
    finally:db.close()
async def admin_ecash_package_save(req):
    """Настройка пакетов E-Cash из админки - те же поля, что видит игрок при
    покупке (заголовок, сколько E-Cash дают, цена в Stars). Ключ (key)
    должен совпадать с тем, что используется в /api/ecash/buy - если это
    НОВЫЙ пакет (id не передан), ключ придумывает админ и вводит вручную;
    если редактирование существующего - id уже известен, key менять можно,
    но осторожно (старые незавершённые счета ссылаются на старый key)."""
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'settings'):return j({'error':'Forbidden'},403)
        key=str(d.get('key','')).strip()
        if not key:return j({'error':'Ключ обязателен'},400)
        amount=int(d.get('amount') or 0); stars_price=int(d.get('stars_price') or 0)
        if amount<=0 or stars_price<=0:return j({'error':'Сумма E-Cash и цена в Stars должны быть больше 0'},400)
        x=db.query(ClickerEcashPackage).filter_by(id=int(d.get('id') or 0)).first()
        if not x:
            if db.query(ClickerEcashPackage).filter_by(key=key).first():return j({'error':'Пакет с таким ключом уже есть'},400)
            x=ClickerEcashPackage(key=key,title=str(d.get('title') or key),amount=amount,stars_price=stars_price);db.add(x)
        else:
            x.key=key;x.title=str(d.get('title') or key);x.amount=amount;x.stars_price=stars_price;x.active=bool(d.get('active',x.active))
        db.commit();return j({'ok':True,'id':x.id})
    finally:db.close()
async def admin_ecash_package_toggle(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'settings'):return j({'error':'Forbidden'},403)
        x=db.query(ClickerEcashPackage).filter_by(id=int(d.get('id'))).first()
        if not x:return j({'error':'Пакет не найден'},404)
        x.active=not x.active;db.commit();return j({'ok':True,'active':x.active})
    finally:db.close()
async def admin_gift_save(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'gifts'):return j({'error':'Forbidden'},403)
        x=db.query(ClickerGiftCatalog).filter_by(id=int(d.get('id') or 0)).first();key=str(d.get('key')).strip(); currency=str(d.get('currency','E-Cash')).strip()
        if not key:return j({'error':'Ключ обязателен'},400)
        if currency not in {'E','E-Cash'}:return j({'error':'Валюта подарка: E или E-Cash'},400)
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
        defs=achievement_defs(db);x=next((a for a in defs if a['key']==d.get('key')),None);new={k:d.get(k) for k in ['key','title','description','cost','condition','target','icon']};new['cost']=int(new.get('cost') or 0);new['target']=int(new.get('target') or 0)
        if x:defs[defs.index(x)]=new
        else:defs.append(new)
        row=db.query(ClickerSetting).filter_by(key='achievement_config').first()
        if not row:db.add(ClickerSetting(key='achievement_config',value=json.dumps(defs,ensure_ascii=False)))
        else:row.value=json.dumps(defs,ensure_ascii=False)
        db.commit();return j({'ok':True})
    finally:db.close()
async def admin_achievement_delete(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'achievements'):return j({'error':'Forbidden'},403)
        defs=[a for a in achievement_defs(db) if a['key']!=d.get('key')];row=db.query(ClickerSetting).filter_by(key='achievement_config').first();
        if not row: db.add(ClickerSetting(key='achievement_config',value=json.dumps(defs,ensure_ascii=False)))
        else: row.value=json.dumps(defs,ensure_ascii=False)
        db.commit();return j({'ok':True})
    finally:db.close()
async def admin_settings(req):
    uid,_=admin_guard(req);db=SessionLocal()
    try:
        if not has_perm(db,uid,'settings'): return j({'error':'Forbidden'},403)
        return j({'settings':{x.key:x.value for x in db.query(ClickerSetting).all()}})
    finally:db.close()
async def admin_settings_save(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        keys=set(d.get('settings',{}).keys())
        payment_keys={'ecash_pay_link','ecash_pay_link_comment','ecash_pay_phone','ecash_pay_bank','ecash_pay_phone_comment','ecash_price_per_unit','ecash_min_amount','ecash_manual_presets','ecash_payment_details'}
        # Экран "Прописка оплаты" тоже сохраняет через этот же эндпоинт - модератору
        # достаточно прав 'payments' для ЭТИХ ключей, полный 'settings' не нужен.
        only_payment_keys=keys and keys.issubset(payment_keys)
        allowed=has_perm(db,uid,'settings') or (only_payment_keys and has_perm(db,uid,'payments'))
        if not allowed:return j({'error':'Forbidden'},403)
        for k,v in {str(k):str(v) for k,v in d.get('settings',{}).items()}.items():
            row=db.query(ClickerSetting).filter_by(key=k).first();
            if not row:db.add(ClickerSetting(key=k,value=v))
            else:row.value=v
        if 'max_energy' in d.get('settings',{}):
            m=max(1,int(d['settings']['max_energy']))
            for a in db.query(ClickerAccount):a.max_energy=m;a.energy=min(a.energy,m)
        db.commit()
        # Сбрасываем кэш настроек СРАЗУ - иначе админ увидит эффект своего
        # изменения только через 30 секунд (время жизни кэша setting()).
        _clicker_settings_cache['fetched_at'] = 0.0
        return j({'ok':True})
    finally:db.close()

async def admin_events(req):
    uid,_=admin_guard(req);db=SessionLocal()
    try:
        if not has_perm(db,uid,'events'): return j({'error':'Forbidden'},403)
        return j({'events':[{'id':x.id,'title':x.title,'description':x.description,'button_text':x.button_text,'button_url':x.button_url,'active':x.active,'participants':db.query(ClickerEventParticipation).filter_by(event_id=x.id).count()} for x in db.query(ClickerEvent).order_by(ClickerEvent.id.desc())]})
    finally:db.close()
async def admin_event_save(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'events'):return j({'error':'Forbidden'},403)
        x=db.query(ClickerEvent).filter_by(id=int(d.get('id') or 0)).first();
        if not x:x=ClickerEvent(title=str(d.get('title')),description=str(d.get('description','')),button_text=str(d.get('button_text','Участвовать')),button_url=str(d.get('button_url','')),media_url=str(d.get('media_url','')),has_form=bool(d.get('has_form',False)));db.add(x)
        else:x.title=str(d.get('title'));x.description=str(d.get('description',''));x.button_text=str(d.get('button_text','Участвовать'));x.button_url=str(d.get('button_url',''));x.media_url=str(d.get('media_url',''));x.has_form=bool(d.get('has_form',False))
        db.commit();return j({'ok':True})
    finally:db.close()
async def admin_event_toggle(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'events'): return j({'error':'Forbidden'},403)
        x=db.query(ClickerEvent).filter_by(id=int(d.get('id'))).first();x.active=not x.active;db.commit();return j({'ok':True,'active':x.active})
    finally:db.close()
async def admin_event_delete(req):
    """Полное удаление события (не просто выключение) - вместе с заявками
    на регистрацию и отметками участия по этому событию, чтобы не копился
    мусор в базе."""
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'events'): return j({'error':'Forbidden'},403)
        eid=int(d.get('id'))
        x=db.query(ClickerEvent).filter_by(id=eid).first()
        if not x:return j({'error':'Событие не найдено'},404)
        db.query(ClickerEventRegistration).filter_by(event_id=eid).delete(synchronize_session=False)
        db.query(ClickerEventParticipation).filter_by(event_id=eid).delete(synchronize_session=False)
        db.delete(x);db.commit()
        return j({'ok':True})
    finally:db.close()
async def admin_event_participants(req):
    """Список участников конкретного события - и просто нажавших
    "Участвовать" (ClickerEventParticipation), и заполнивших форму
    регистрации (ClickerEventRegistration, если у события есть форма) -
    с ID пользователя, именем и (если есть) телефоном."""
    uid,_=admin_guard(req);eid=int(req.query.get('event_id') or 0);db=SessionLocal()
    try:
        if not has_perm(db,uid,'events'): return j({'error':'Forbidden'},403)
        out=[]
        reg_ids=set()
        for r in db.query(ClickerEventRegistration).filter_by(event_id=eid).order_by(ClickerEventRegistration.id.desc()).all():
            reg_ids.add(r.user_id)
            out.append({'user_id':r.user_id,'name':r.name,'phone':r.phone,'wants':r.wants,'created_at':r.created_at.isoformat(),'via_form':True})
        for p in db.query(ClickerEventParticipation).filter_by(event_id=eid).order_by(ClickerEventParticipation.id.desc()).all():
            if p.user_id in reg_ids:continue
            a=db.query(ClickerAccount).filter_by(user_id=p.user_id).first()
            out.append({'user_id':p.user_id,'name':(a.display_name if a else '') or f'User {p.user_id}','phone':'','wants':True,'created_at':p.created_at.isoformat(),'via_form':False})
        return j({'participants':out,'total':len(out)})
    finally:db.close()
async def admin_event_registrations(req):
    """Список заявок (имя/телефон/хочет участвовать) по всем событиям с
    формой - раздел 'Участие в событиях' в админке."""
    uid,_=admin_guard(req);db=SessionLocal()
    try:
        if not has_perm(db,uid,'events'):return j({'error':'Forbidden'},403)
        events={e.id:e.title for e in db.query(ClickerEvent).all()}
        rows=db.query(ClickerEventRegistration).order_by(ClickerEventRegistration.id.desc()).limit(300).all()
        out=[{'id':r.id,'event_title':events.get(r.event_id,f'Событие #{r.event_id}'),'user_id':r.user_id,'name':r.name,'phone':r.phone,'wants':r.wants,'created_at':r.created_at.isoformat()} for r in rows]
        return j({'registrations':out})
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
        return j({'tasks':[{'id':x.id,'title':x.title,'description':x.description,'kind':x.kind,'target':x.target,'reward_e':x.reward_e,'reward_cash':x.reward_cash,'period':x.period,'active':x.active} for x in db.query(ClickerTask).order_by(ClickerTask.id)]})
    finally:db.close()
async def admin_task_save(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'achievements'):return j({'error':'Forbidden'},403)
        x=db.query(ClickerTask).filter_by(id=int(d.get('id') or 0)).first();kwargs={'title':str(d.get('title')),'description':str(d.get('description','')),'kind':str(d.get('kind','taps')),'target':max(1,int(d.get('target',1))),'reward_e':max(0,int(d.get('reward_e',0))),'reward_cash':max(0,int(d.get('reward_cash',0))),'period':str(d.get('period','daily'))}
        if not x:x=ClickerTask(**kwargs);db.add(x)
        else:
            for k,v in kwargs.items():setattr(x,k,v)
        db.commit();return j({'ok':True})
    finally:db.close()
async def admin_task_toggle(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'achievements'): return j({'error':'Forbidden'},403)
        x=db.query(ClickerTask).filter_by(id=int(d.get('id'))).first();x.active=not x.active;db.commit();return j({'ok':True,'active':x.active})
    finally:db.close()
async def admin_ecash_requests(req):
    """Заявки на пополнение E-Cash свободной суммой - для раздела "💳
    Прописка оплаты" в веб-админке (дублирует то, что уже приходит
    админам в личку от бота, но так админ видит все заявки списком)."""
    uid,_=admin_guard(req);db=SessionLocal()
    try:
        if not is_admin(db,uid):return j({'error':'Forbidden'},403)
        rows=db.query(ClickerEcashManualRequest).filter(ClickerEcashManualRequest.status.in_(['awaiting_receipt','pending_review','clarifying'])).order_by(ClickerEcashManualRequest.id.desc()).all()
        out=[]
        for r in rows:
            a=db.query(ClickerAccount).filter_by(user_id=r.user_id).first()
            out.append({'id':r.id,'user_id':r.user_id,'name':(a.display_name if a else '') or f'User {r.user_id}','username':(a.username if a else ''),'amount':r.amount,'price_rub':r.price_rub,'status':r.status,'has_receipt':bool(r.receipt_file_id),'created_at':r.created_at.isoformat()})
        return j({'requests':out})
    finally:db.close()
async def admin_ecash_request_approve(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'payments'):return j({'error':'Forbidden'},403)
        r=db.query(ClickerEcashManualRequest).filter_by(id=int(d.get('id'))).first()
        if not r:return j({'error':'Заявка не найдена'},404)
        if r.status in ('approved','rejected'):return j({'error':'Заявка уже обработана'},409)
        a=db.query(ClickerAccount).filter_by(user_id=r.user_id).first()
        if not a:a=ClickerAccount(user_id=r.user_id,e_balance=core_balance(db,r.user_id),e_cash=0);db.add(a);db.flush()
        a.e_cash=(a.e_cash or 0)+r.amount
        r.status='approved';r.reviewed_at=datetime.utcnow();r.reviewed_by=uid
        db.add(ClickerNotification(recipient_id=r.user_id,title='✅ E-Cash зачислен',text=f'Начислено {r.amount} E-Cash по вашей заявке №{r.id}.',status='created'))
        log_action(db,uid,'admin_ecash_approve',detail=f'req={r.id} user={r.user_id} amount={r.amount}');db.commit()
        return j({'ok':True})
    finally:db.close()
async def admin_ecash_request_clarify(req):
    """"Уточнить" - если админ не видит оплату, а хочет спросить игрока,
    прежде чем отменять заявку окончательно. Заявка остаётся видна в
    очереди (статус clarifying), игроку уходит личное уведомление с
    вопросом администратора."""
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'payments'):return j({'error':'Forbidden'},403)
        r=db.query(ClickerEcashManualRequest).filter_by(id=int(d.get('id'))).first()
        if not r:return j({'error':'Заявка не найдена'},404)
        if r.status in ('approved','rejected'):return j({'error':'Заявка уже обработана'},409)
        r.status='clarifying'
        msg=str(d.get('message') or 'Не видим вашу оплату по заявке на E-Cash - пришлите, пожалуйста, чек ещё раз.')
        db.add(ClickerNotification(recipient_id=r.user_id,title='❓ Уточнение по заявке на E-Cash',text=msg,status='created',button_text='✉️ Написать администратору',button_url=f'clicker://private/{uid}'))
        log_action(db,uid,'admin_ecash_clarify',detail=f'req={r.id} user={r.user_id}');db.commit()
        return j({'ok':True})
    finally:db.close()
async def admin_ecash_request_cancel(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'payments'):return j({'error':'Forbidden'},403)
        r=db.query(ClickerEcashManualRequest).filter_by(id=int(d.get('id'))).first()
        if not r:return j({'error':'Заявка не найдена'},404)
        if r.status in ('approved','rejected'):return j({'error':'Заявка уже обработана'},409)
        r.status='rejected';r.reviewed_at=datetime.utcnow();r.reviewed_by=uid
        db.add(ClickerNotification(recipient_id=r.user_id,title='❌ Заявка на E-Cash отменена',text=f'Заявка №{r.id} на {r.amount} E-Cash отменена администратором - оплата не найдена. Если это ошибка, создайте новую заявку или напишите администратору.',status='created'))
        log_action(db,uid,'admin_ecash_cancel',detail=f'req={r.id} user={r.user_id}');db.commit()
        return j({'ok':True})
    finally:db.close()
async def admin_vip(req):
    uid,_=admin_guard(req);db=SessionLocal()
    try:
        if not has_perm(db,uid,'settings'): return j({'error':'Forbidden'},403)
        return j({'levels':[{'id':x.id,'level':x.level,'title':x.title,'price':x.price,'days':x.days,'multiplier':x.multiplier,'description':x.description,'active':x.active} for x in db.query(ClickerVIPCatalog).order_by(ClickerVIPCatalog.level)]})
    finally:db.close()
async def admin_vip_save(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'settings'):return j({'error':'Forbidden'},403)
        x=db.query(ClickerVIPCatalog).filter_by(id=int(d.get('id') or 0)).first();kwargs={'level':int(d.get('level')),'title':str(d.get('title')),'price':int(d.get('price')),'days':int(d.get('days',30)),'multiplier':int(d.get('multiplier',1)),'description':str(d.get('description',''))}
        if not x:x=ClickerVIPCatalog(**kwargs);db.add(x)
        else:
            for k,v in kwargs.items():setattr(x,k,v)
        db.commit();return j({'ok':True})
    finally:db.close()
async def admin_vip_toggle(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'settings'): return j({'error':'Forbidden'},403)
        x=db.query(ClickerVIPCatalog).filter_by(id=int(d.get('id'))).first();x.active=not x.active;db.commit();return j({'ok':True,'active':x.active})
    finally:db.close()
async def admin_payments(req):
    uid,_=admin_guard(req);db=SessionLocal()
    try:
        if not has_perm(db,uid,'payments'): return j({'error':'Forbidden'},403)
        rows=[]
        for p in db.query(Participant).order_by(Participant.updated_at.desc()).limit(300):
            rows.append({'user_id':p.user_id,'name':p.name,'username':p.username or '','status':'paid' if p.paid else ('pending' if p.receipt_status=='pending' else 'unpaid'),'amount':int(p.total_price or 0),'tickets':int(p.tickets or 0),'receipt_status':p.receipt_status or 'none','updated_at':(p.updated_at or p.registered_at or datetime.utcnow()).isoformat()})
        return j({'payments':rows})
    finally: db.close()

async def admin_finance(req):
    uid,_=admin_guard(req);db=SessionLocal()
    try:
        if not has_perm(db,uid,'finance'):return j({'error':'Forbidden'},403)
        ops=[]
        for p in db.query(Participant).filter_by(paid=True).order_by(Participant.updated_at.desc()).limit(100):ops.append({'type':'party_payment','user_id':p.user_id,'name':p.name,'username':p.username or '','amount':int(p.total_price or 0),'currency':'RUB','description':'SCM Party участие','created_at':(p.updated_at or p.registered_at or datetime.utcnow()).isoformat()})
        for x in db.query(ClickerTransfer).order_by(ClickerTransfer.id.desc()).limit(100):ops.append({'type':'transfer','user_id':x.sender_id,'name':str(x.sender_id),'username':'','amount':x.amount,'currency':'E','description':f'Перевод → {x.receiver_id}','created_at':x.created_at.isoformat()})
        for x in db.query(ClickerGiftPurchase).order_by(ClickerGiftPurchase.id.desc()).limit(100):
            g=db.query(ClickerGiftCatalog).filter_by(key=x.gift_key).first(); currency=getattr(x,'currency',None) or (g.currency if g else 'E-Cash')
            ops.append({'type':'gift','user_id':x.user_id,'name':str(x.user_id),'username':'','amount':x.price,'currency':currency,'description':f'{x.gift_key} → {x.recipient_id}','created_at':x.created_at.isoformat()})
        ops.sort(key=lambda x:x['created_at'],reverse=True);return j({'operations':ops[:200],'payments':[x for x in ops if x['type']=='party_payment'],'party_revenue':sum(x['amount'] for x in ops if x['type']=='party_payment'),'e_transfers':sum(x['amount'] for x in ops if x['type']=='transfer'),'gift_sales':sum(x['amount'] for x in ops if x['type']=='gift')})
    finally:db.close()
async def admin_security(req):
    uid,_=admin_guard(req);db=SessionLocal()
    try:
        if not has_perm(db,uid,'security'): return j({'error':'Forbidden'},403)
        logs=db.query(ClickerSecurityLog).order_by(ClickerSecurityLog.id.desc()).limit(200).all();return j({'auth':'ON' if BOT_TOKEN else 'NOT_CONFIGURED','operations':db.query(ClickerSecurityLog).count(),'rejected':db.query(ClickerSecurityLog).filter_by(status='rejected').count(),'logs':[{'id':x.id,'user_id':x.user_id,'action':x.action,'status':x.status,'detail':x.detail,'created_at':x.created_at.isoformat()} for x in logs]})
    finally:db.close()
async def admin_notifications(req):
    uid,_=admin_guard(req);db=SessionLocal()
    try:
        if not has_perm(db,uid,'notify'): return j({'error':'Forbidden'},403)
        # БАГ, который это чинит: раньше отдавались АБСОЛЮТНО ВСЕ строки
        # ClickerNotification - включая личные (кому-то поставили лайк,
        # пришло сообщение, начислен E-Cash по заявке и т.п., у них
        # recipient_id заполнен конкретным пользователем). Админы видели
        # чужую личную переписку/уведомления о деньгах, хотя этот экран
        # предназначен только для управления СОБСТВЕННЫМИ рассылками
        # (recipient_id у них пустой - см. admin_notification_send ниже).
        rows=db.query(ClickerNotification).filter(ClickerNotification.recipient_id.is_(None)).order_by(ClickerNotification.id.desc()).limit(100).all();return j({'notifications':[{'id':x.id,'recipient_id':x.recipient_id,'title':x.title,'text':x.text,'status':x.status,'delivered':x.delivered,'created_at':x.created_at.isoformat()} for x in rows]})
    finally:db.close()
async def admin_notification_delete(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'notify'):return j({'error':'Forbidden'},403)
        # Та же граница, что и в admin_notifications() выше - удалять отсюда
        # можно только свои рассылки, не чужие личные уведомления по ID.
        x=db.query(ClickerNotification).filter_by(id=int(d.get('id')),recipient_id=None).first()
        if x:db.delete(x);db.commit()
        return j({'ok':True})
    finally:db.close()
async def admin_notification_clear_old(req):
    """Массовая очистка старых уведомлений (по просьбе - "уведомления
    старые как-то можно чистить"). days задаётся из формы, по умолчанию 7."""
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'notify'):return j({'error':'Forbidden'},403)
        days=max(1,int(d.get('days',7)))
        cutoff=datetime.utcnow()-timedelta(days=days)
        deleted=db.query(ClickerNotification).filter(ClickerNotification.created_at<cutoff).delete(synchronize_session=False)
        db.commit();return j({'ok':True,'deleted':deleted})
    finally:db.close()
async def admin_create_notification(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'notify'):return j({'error':'Forbidden'},403)
        title=str(d.get('title','')).strip();textv=str(d.get('text','')).strip();n=ClickerNotification(title=title,text=textv,status='sending');db.add(n);db.commit();db.refresh(n);delivered=0
        if BOT_TOKEN:
            import aiohttp
            targets=sorted({p.user_id for p in db.query(Participant).all()} | {a.user_id for a in db.query(ClickerAccount).all()});url=f'https://api.telegram.org/bot{BOT_TOKEN}/sendMessage'
            async with aiohttp.ClientSession() as s:
                for target in targets:
                    try:
                        async with s.post(url,json={'chat_id':target,'text':f'{title}\n\n{textv}'},timeout=8) as r:
                            if r.status==200:delivered+=1
                    except:pass
        n.delivered=delivered;n.status='sent' if BOT_TOKEN else 'queued_no_token';db.commit();return j({'ok':True,'delivered':delivered})
    finally:db.close()

@web.middleware
async def cors_middleware(request, handler):
    # Mini App часто находится на GitHub Pages, поэтому API может быть
    # кросс-доменным. Авторизация всё равно идёт через подписанный Telegram
    # initData, поэтому credentials/cookies для CORS не требуются.
    if request.method == 'OPTIONS':
        resp = web.Response(status=204)
    else:
        resp = await handler(request)
    origin = request.headers.get('Origin')
    if origin:
        resp.headers['Access-Control-Allow-Origin'] = origin
        resp.headers['Vary'] = 'Origin'
        resp.headers['Access-Control-Allow-Headers'] = 'Content-Type, X-Telegram-Init-Data'
        resp.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
        resp.headers['Access-Control-Allow-Credentials'] = 'true'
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

_DB_EXECUTOR = _ThreadPoolExecutor(max_workers=100, thread_name_prefix='scm-clicker-db')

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
        if req.can_read_body:
            try:
                await req.json()
            except Exception:
                pass

        def _run_in_own_loop():
            loop = _asyncio.new_event_loop()
            try:
                return loop.run_until_complete(handler(req))
            finally:
                loop.close()

        current_loop = _asyncio.get_event_loop()
        return await current_loop.run_in_executor(_DB_EXECUTOR, _run_in_own_loop)
    return _wrapped

# Публичный псевдоним - тот же самый offload нужен и для вебхука Алисы
# (bot.py регистрирует его отдельно, не через список routes= выше, но он
# делает ТЕ ЖЕ блокирующие обращения к базе и заслуживает ту же защиту).
offload_db_handler = _offload

def make_app():
    app=web.Application(middlewares=[cors_middleware])
    app.router.add_options('/{path:.*}', lambda r: web.Response(status=204))
    routes=[
      ('GET','/api/health',lambda r:j({'ok':True,'service':'scm-clicker','build':'scm-clicker','bot_username':os.getenv('BOT_USERNAME',''),'miniapp_url':os.getenv('MINIAPP_URL',os.getenv('BOTHOST_PUBLIC_URL',''))})),('GET','/api/avatar/{user_id}',avatar),('GET','/api/auth/session',auth_session),('GET','/api/me',me),('POST','/api/click',click),('POST','/api/withdraw',request_withdrawal),('GET','/api/upgrades',upgrades),('POST','/api/upgrade',upgrade),('GET','/api/gifts',gifts),('POST','/api/gifts/buy',gift_buy),('GET','/api/gifts/history',gift_history),('POST','/api/gifts/favorite',gift_favorite),('GET','/api/friends',friends),('POST','/api/friends/add',add_friend),('GET','/api/friends/pending',friend_pending),('POST','/api/friends/respond',friend_respond),('POST','/api/friends/remove',friend_remove),('POST','/api/rate',rate_player),('POST','/api/subscribe',toggle_subscribe),('GET','/api/players',players),('GET','/api/players/profile',player_profile),('POST','/api/upload/voice',voice_upload),('POST','/api/transfer',transfer),('GET','/api/leaderboard',leaderboard),('GET','/api/events',events),('POST','/api/events/join',event_join),('POST','/api/events/register',event_register),('POST','/api/daily-bonus',daily_bonus),('GET','/api/achievements',achievements),('POST','/api/achievements/activate',achievement_activate),('GET','/api/activity',activity_feed),('GET','/api/notifications',notifications),('POST','/api/notifications/clear',notifications_clear),('GET','/api/tasks',tasks),('POST','/api/tasks/claim',task_claim),('GET','/api/vip',vip),('POST','/api/vip/buy',vip_buy),('GET','/api/ecash/packages',ecash_packages),('POST','/api/ecash/buy',ecash_buy),('GET','/api/ecash/rate',ecash_rate),('POST','/api/ecash/request',ecash_manual_request),('GET','/api/tours',tours),('POST','/api/tours/join',tour_join),
      ('GET','/api/admin/dashboard',admin_dashboard),('GET','/api/admin/users',admin_users),('POST','/api/admin/users/adjust',admin_user_adjust),('POST','/api/admin/users/set-admin',admin_user_set_admin),('POST','/api/admin/users/set-banned',admin_user_set_banned),('GET','/api/admin/catalog',admin_catalog),('GET','/api/admin/upgrades',admin_upgrades),('POST','/api/admin/gifts/save',admin_gift_save),('POST','/api/admin/gifts/toggle',admin_gift_toggle),('POST','/api/admin/ecash/save',admin_ecash_package_save),('POST','/api/admin/ecash/toggle',admin_ecash_package_toggle),('POST','/api/admin/upgrades/save',admin_upgrade_save),('POST','/api/admin/upgrades/toggle',admin_upgrade_toggle),('GET','/api/admin/upgrade-levels',admin_upgrade_levels),('POST','/api/admin/upgrade-levels/save',admin_upgrade_level_save),('POST','/api/admin/upgrade-levels/delete',admin_upgrade_level_delete),('GET','/api/admin/achievements',admin_achievements),('POST','/api/admin/achievements/save',admin_achievement_save),('POST','/api/admin/achievements/delete',admin_achievement_delete),('GET','/api/admin/settings',admin_settings),('POST','/api/admin/settings',admin_settings_save),('GET','/api/admin/withdrawals',admin_withdrawals_list),('POST','/api/admin/withdrawals/decide',admin_withdrawal_decide),('GET','/api/admin/events',admin_events),('POST','/api/admin/events/save',admin_event_save),('POST','/api/admin/events/toggle',admin_event_toggle),('POST','/api/admin/events/delete',admin_event_delete),('GET','/api/admin/events/participants',admin_event_participants),('GET','/api/admin/event-registrations',admin_event_registrations),('GET','/api/admin/ecash-requests',admin_ecash_requests),('POST','/api/admin/ecash-requests/approve',admin_ecash_request_approve),('POST','/api/admin/ecash-requests/clarify',admin_ecash_request_clarify),('POST','/api/admin/ecash-requests/cancel',admin_ecash_request_cancel),('GET','/api/admin/tours',admin_tours),('POST','/api/admin/tours/save',admin_tour_save),('POST','/api/admin/tours/toggle',admin_tour_toggle),('GET','/api/admin/tasks',admin_tasks),('POST','/api/admin/tasks/save',admin_task_save),('POST','/api/admin/tasks/toggle',admin_task_toggle),('GET','/api/admin/vip',admin_vip),('POST','/api/admin/vip/save',admin_vip_save),('POST','/api/admin/vip/toggle',admin_vip_toggle),('GET','/api/admin/finance',admin_finance),('GET','/api/admin/payments',admin_payments),('GET','/api/admin/security',admin_security),('GET','/api/admin/notifications',admin_notifications),('POST','/api/admin/notifications',admin_create_notification),('POST','/api/admin/notifications/delete',admin_notification_delete),('POST','/api/admin/notifications/clear-old',admin_notification_clear_old),('POST','/api/admin/upload',admin_upload),('GET','/api/admin/gift-library',admin_gift_library)]
    for method,path,fn in routes:
        # Оборачиваем только настоящие async def - health-check (обычная
        # синхронная lambda, без обращения к БД) в обёртке не нуждается и
        # сломался бы в ней (там ожидается корутина).
        wrapped_fn = _offload(fn) if _asyncio.iscoroutinefunction(fn) else fn
        getattr(app.router,f'add_{method.lower()}')(path,wrapped_fn)
    root=os.path.dirname(__file__)
    for sub in ('','events','gifts/E','gifts/E-Cash','private','voice'):
        os.makedirs(os.path.join(root,'assets','uploads',sub),exist_ok=True)
    os.makedirs(os.path.join(root,'assets','avatars'),exist_ok=True)
    app.router.add_static('/assets/',os.path.join(root,'assets'),show_index=False)
    app.router.add_static('/gift_library/',GIFT_LIBRARY_ROOT,show_index=False)
    async def index(req):return web.FileResponse(os.path.join(root,'index.html'),headers={'Cache-Control':'no-cache, no-store, must-revalidate'})
    app.router.add_get('/',index);app.router.add_get('/index.html',index);return app
