from __future__ import annotations
import os, json, time, hmac, hashlib, urllib.parse, logging, uuid, mimetypes, re, asyncio
from datetime import datetime, timedelta
from aiohttp import web
from sqlalchemy import Column, Integer, String, Boolean, DateTime, Text, Float, func, inspect, text, case
from models import Base, engine, SessionLocal, Participant, PlusPoint, UserRatingStats, SalariedAdmin, Giveaway, GiveawayParticipant, Settings, AssistantPairing

log = logging.getLogger('scm.clicker')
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
    user_id=Column(Integer, unique=True, nullable=False, index=True)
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
    id=Column(Integer, primary_key=True); user_id=Column(Integer, nullable=False, index=True); kind=Column(String(30), nullable=False); level=Column(Integer, default=0); updated_at=Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
class ClickerGiftPurchase(Base):
    __tablename__='clicker_gift_purchases'
    id=Column(Integer, primary_key=True); user_id=Column(Integer, nullable=False, index=True); recipient_id=Column(Integer, nullable=True, index=True); gift_key=Column(String(50), nullable=False); price=Column(Integer, nullable=False); currency=Column(String(10), default='E-Cash'); status=Column(String(20), default='sent'); created_at=Column(DateTime, default=datetime.utcnow)
class ClickerGiftFavorite(Base):
    __tablename__='clicker_gift_favorites'
    id=Column(Integer, primary_key=True); user_id=Column(Integer, nullable=False, index=True); gift_key=Column(String(50), nullable=False, index=True); created_at=Column(DateTime, default=datetime.utcnow)
class ClickerActivityLog(Base):
    """Лента 'Последняя активность' на странице профиля (получил подарок,
    выполнил задание, открыл достижение, собрал бонус) - записывается в
    момент события, поэтому история настоящая, а не придуманная."""
    __tablename__='clicker_activity_log'
    id=Column(Integer, primary_key=True); user_id=Column(Integer, nullable=False, index=True); icon=Column(String(10), default='⭐'); text=Column(String(255), nullable=False); created_at=Column(DateTime, default=datetime.utcnow, index=True)
def log_activity(db,uid,icon,text):
    db.add(ClickerActivityLog(user_id=uid,icon=icon,text=text[:255]))
class ClickerTap(Base):
    __tablename__='clicker_taps'
    id=Column(Integer, primary_key=True); user_id=Column(Integer, nullable=False, index=True); gain=Column(Float, nullable=False); created_at=Column(DateTime, default=datetime.utcnow, index=True)
class ClickerTransfer(Base):
    __tablename__='clicker_transfers'
    id=Column(Integer, primary_key=True); sender_id=Column(Integer, nullable=False, index=True); receiver_id=Column(Integer, nullable=False, index=True); amount=Column(Integer, nullable=False); commission=Column(Integer, default=0); created_at=Column(DateTime, default=datetime.utcnow)
class ClickerEvent(Base):
    __tablename__='clicker_events'
    id=Column(Integer, primary_key=True); title=Column(String(255), nullable=False); description=Column(Text, default=''); button_text=Column(String(80), default='Участвовать'); button_url=Column(String(500), default=''); active=Column(Boolean, default=True); created_at=Column(DateTime, default=datetime.utcnow)
    media_url=Column(String(500), default='')  # ссылка на фото/видео для карточки события
    has_form=Column(Boolean, default=False)  # требовать форму (имя/телефон/участие) вместо простой кнопки
class ClickerEventRegistration(Base):
    __tablename__='clicker_event_registrations'
    id=Column(Integer, primary_key=True); event_id=Column(Integer, nullable=False, index=True); user_id=Column(Integer, nullable=False, index=True); name=Column(String(255), default=''); phone=Column(String(50), default=''); wants=Column(Boolean, default=True); created_at=Column(DateTime, default=datetime.utcnow)
class ClickerEventParticipation(Base):
    __tablename__='clicker_event_participation'
    id=Column(Integer, primary_key=True); event_id=Column(Integer, nullable=False, index=True); user_id=Column(Integer, nullable=False, index=True); created_at=Column(DateTime, default=datetime.utcnow)
class ClickerDailyClaim(Base):
    __tablename__='clicker_daily_claims'
    id=Column(Integer, primary_key=True); user_id=Column(Integer, nullable=False, unique=True, index=True); streak=Column(Integer, default=0); last_claim=Column(DateTime, nullable=True)
class ClickerAchievement(Base):
    __tablename__='clicker_achievements'
    id=Column(Integer, primary_key=True); user_id=Column(Integer, nullable=False, index=True); key=Column(String(50), nullable=False); activated_at=Column(DateTime, default=datetime.utcnow)
class ClickerSetting(Base):
    __tablename__='clicker_settings'
    id=Column(Integer, primary_key=True); key=Column(String(80), unique=True, nullable=False); value=Column(String(255), nullable=False); updated_at=Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
class ClickerNotification(Base):
    __tablename__='clicker_notifications'
    id=Column(Integer, primary_key=True); recipient_id=Column(Integer, nullable=True, index=True); title=Column(String(255), nullable=False); text=Column(Text, nullable=False); status=Column(String(30), default='created'); delivered=Column(Integer, default=0); created_at=Column(DateTime, default=datetime.utcnow)
    tag=Column(String(50), nullable=True)  # копируемый игровой тег (например, сборщика), если применимо
    button_text=Column(String(80), nullable=True)
    button_url=Column(String(500), nullable=True)
    media_url=Column(String(500), nullable=True)  # GIF/WebM/MP4 подарка - показывается в уведомлении о получении
class ClickerNotificationDismiss(Base):
    """Кто из игроков "почистил" у себя это уведомление - персонально, не
    удаляя саму запись (уведомление может быть общим для всех, recipient_id
    is None) - поэтому "очистить у себя" не должно скрывать его у других."""
    __tablename__='clicker_notification_dismiss'
    id=Column(Integer, primary_key=True); user_id=Column(Integer, nullable=False, index=True); notification_id=Column(Integer, nullable=False, index=True); created_at=Column(DateTime, default=datetime.utcnow)
class ClickerChatMessage(Base):
    __tablename__='clicker_chat_messages'
    id=Column(Integer, primary_key=True); user_id=Column(Integer, nullable=False, index=True); text=Column(Text, nullable=False); created_at=Column(DateTime, default=datetime.utcnow)
    source=Column(String(20), default='clicker', index=True)  # clicker / telegram
    telegram_message_id=Column(Integer, nullable=True, index=True)
    author_name=Column(String(255), nullable=True)
    author_username=Column(String(255), nullable=True)
    telegram_chat_id=Column(Integer, nullable=True, index=True)
    telegram_main_message_id=Column(Integer, nullable=True, index=True)
    reply_to_id=Column(Integer, nullable=True)
    reply_to_user_id=Column(Integer, nullable=True)
    reply_to_name=Column(String(255), nullable=True)
    attachment_url=Column(String(500), nullable=True)  # голосовое сообщение (webm/ogg/mp3)
class ClickerSecurityLog(Base):
    __tablename__='clicker_security_logs'
    id=Column(Integer, primary_key=True); user_id=Column(Integer, nullable=True, index=True); action=Column(String(80), nullable=False); status=Column(String(30), nullable=False, default='ok'); detail=Column(Text, default=''); created_at=Column(DateTime, default=datetime.utcnow, index=True)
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
    id=Column(Integer, primary_key=True); tour_id=Column(Integer, nullable=False, index=True); user_id=Column(Integer, nullable=False, index=True); paid_e=Column(Integer, default=0); created_at=Column(DateTime, default=datetime.utcnow)
class ClickerTask(Base):
    __tablename__='clicker_tasks'
    id=Column(Integer, primary_key=True); title=Column(String(255), nullable=False); description=Column(Text, default=''); kind=Column(String(30), nullable=False); target=Column(Integer, default=1); reward_e=Column(Integer, default=0); reward_cash=Column(Integer, default=0); period=Column(String(20), default='once'); active=Column(Boolean, default=True); created_at=Column(DateTime, default=datetime.utcnow)
class ClickerTaskClaim(Base):
    __tablename__='clicker_task_claims'
    id=Column(Integer, primary_key=True); task_id=Column(Integer, nullable=False, index=True); user_id=Column(Integer, nullable=False, index=True); period_key=Column(String(30), nullable=False); claimed_at=Column(DateTime, default=datetime.utcnow)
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
    id=Column(Integer, primary_key=True); user_id=Column(Integer, nullable=False, index=True); package_key=Column(String(50), nullable=False); amount=Column(Integer, nullable=False); stars_price=Column(Integer, nullable=False); payload=Column(String(120), unique=True, nullable=False); status=Column(String(20), default='pending'); created_at=Column(DateTime, default=datetime.utcnow); paid_at=Column(DateTime, nullable=True)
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
    user_id=Column(Integer, nullable=False, index=True)
    amount=Column(Integer, nullable=False)  # сколько E-Cash запросили
    price_rub=Column(Integer, nullable=False)  # посчитанная стоимость в рублях на момент создания заявки
    status=Column(String(20), default='awaiting_receipt', index=True)
    receipt_file_id=Column(String(255), nullable=True)
    admin_message_ids=Column(String(1000), default="")  # "admin_id:msg_id,..." - чтобы снять кнопки со всех копий после решения
    created_at=Column(DateTime, default=datetime.utcnow)
    reviewed_at=Column(DateTime, nullable=True)
    reviewed_by=Column(Integer, nullable=True)
class ClickerVIP(Base):
    __tablename__='clicker_vip'
    id=Column(Integer, primary_key=True); user_id=Column(Integer, unique=True, nullable=False, index=True); level=Column(Integer, default=0); expires_at=Column(DateTime, nullable=True); multiplier=Column(Integer, default=1); updated_at=Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
class ClickerFriend(Base):
    __tablename__='clicker_friends'
    id=Column(Integer, primary_key=True); user_id=Column(Integer, nullable=False, index=True); friend_id=Column(Integer, nullable=False, index=True); status=Column(String(20), default='accepted'); created_at=Column(DateTime, default=datetime.utcnow)
class ClickerVote(Base):
    """Лайк/дизлайк на аккаунт игрока - value=1 (лайк) или -1 (дизлайк), не
    требует подтверждения, в отличие от заявки в друзья. Один голос на пару
    (voter_id,target_id) - повторный голос просто меняет value."""
    __tablename__='clicker_votes'
    id=Column(Integer, primary_key=True); voter_id=Column(Integer, nullable=False, index=True); target_id=Column(Integer, nullable=False, index=True); value=Column(Integer, nullable=False, default=0); created_at=Column(DateTime, default=datetime.utcnow)
class ClickerSubscription(Base):
    """Подписка на игрока - односторонняя, без подтверждения (в отличие от
    друзей). subscriber_id следит за target_id."""
    __tablename__='clicker_subscriptions'
    id=Column(Integer, primary_key=True); subscriber_id=Column(Integer, nullable=False, index=True); target_id=Column(Integer, nullable=False, index=True); created_at=Column(DateTime, default=datetime.utcnow)
class ClickerPrivateMessage(Base):
    __tablename__='clicker_private_messages'
    id=Column(Integer, primary_key=True)
    sender_id=Column(Integer, nullable=False, index=True)
    recipient_id=Column(Integer, nullable=False, index=True)
    text=Column(Text, nullable=False)
    created_at=Column(DateTime, default=datetime.utcnow, index=True)
    read_at=Column(DateTime, nullable=True)
    attachment_url=Column(String(500), nullable=True)  # фото/PDF чека и т.п.

Base.metadata.create_all(engine)
# Удаляем устаревшие ключи настроек старых версий ассистента.
try:
    with SessionLocal() as _db:
        _vpn_keys = ('assistant_vpn_link','assistant_vpn_game_package','assistant_vpn_game_packages','assistant_vpn_game_names','assistant_vpn_enabled')
        _db.query(ClickerSetting).filter(ClickerSetting.key.in_(_vpn_keys)).delete(synchronize_session=False)
        _db.commit()
except Exception:
    pass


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
        defaults={'tap_reward':'1','max_energy':'1000','initial_e_cash':'0','daily_bonus_base':'1','daily_bonus_cap':'3','auto_enabled':'true','energy_regen_seconds':'60','daily_e_cap_tap':'4','daily_e_cap_auto':'0','transfer_commission_percent':'30','ecash_price_per_unit':'1','ecash_payment_details':'Реквизиты ещё не настроены - обратитесь к администратору.','ecash_min_amount':'50','ecash_manual_presets':'100,300,500','ecash_pay_link':'','ecash_pay_link_comment':'','ecash_pay_phone':'','ecash_pay_bank':'','ecash_pay_phone_comment':'','chat_cleanup_hours':'168','github_repo':'ctpactb666-tech/SCM-Game-Assistant','github_token':''}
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
    x=db.query(ClickerSetting).filter_by(key=k).first(); return x.value if x else str(d)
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

ADMIN_PERMS={'users','gifts','achievements','events','notify','finance','payments','security','settings','chat','tours'}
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

def profile(db,uid):
    return db.query(Participant).filter_by(user_id=uid).first()
def account(db,uid,user=None):
    a=db.query(ClickerAccount).filter_by(user_id=uid).first()
    p=profile(db,uid)
    if not a:
        maxe=int(setting(db,'max_energy',1000)); a=ClickerAccount(user_id=uid,e_balance=core_balance(db,uid),e_cash=int(setting(db,'initial_e_cash',0)),max_energy=maxe,energy=maxe,click_power=setting_float(db,'tap_reward',1))
        db.add(a); db.flush()
    if user:
        a.display_name=(p.game_nickname if p and p.game_nickname else (p.name if p else user.get('first_name','Игрок')))
        a.username=(p.username if p else user.get('username','')) or ''
        a.game_tag=(p.game_tag if p else '') or f'SCM#{uid%10000:04d}'
    a.e_balance=core_balance(db,uid)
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
            if gain>0: core_delta(db,a.user_id,gain,reason='clicker_auto')
            a.xp+=gain
            a.last_income_at=last_income+timedelta(seconds=minutes*60)
        # Не теряем секунды до следующей полной минуты.
    a.e_balance=core_balance(db,a.user_id)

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
    active_slot = '2' if second and db.query(Settings).filter_by(key=f'active_profile_{uid}').first() and db.query(Settings).filter_by(key=f'active_profile_{uid}').first().value == '2' else '1'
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
    return {
      'user_id':uid,'name':a.display_name,'tag':a.game_tag,'username':a.username,
      'e':a.e_balance,'e_cash':a.e_cash,'xp':a.xp,'level':a.level,'xp_next':a.level*5000,'energy':a.energy,'max_energy':a.max_energy,
      'click_power':a.click_power,'auto_per_sec':(db.query(ClickerUpgrade).filter_by(user_id=uid,kind='auto').first().level if db.query(ClickerUpgrade).filter_by(user_id=uid,kind='auto').first() else (1 if a.auto_per_sec>0 else 0)),'multiplier':click_multiplier,'multiplier_expires_at':a.multiplier_expires_at.isoformat() if a.multiplier_expires_at else None,'multiplier_seconds_left':max(0,int((a.multiplier_expires_at-datetime.utcnow()).total_seconds())) if a.multiplier_expires_at else 0,'auto_enabled':auto_enabled,
      'total_taps':int(total_taps),'friends_count':int(friends_count),'rank':int(rank),
      'achievements_unlocked':int(ach_unlocked),'achievements_total':len(ach_defs),'my_gifts':my_gifts,
      'energy_regen_seconds':regen_interval,'energy_regen_progress':0 if a.energy<a.max_energy else regen_interval,
      'energy_seconds_to_next':0 if a.energy>=a.max_energy else max(0,regen_interval-int((datetime.utcnow()-(a.last_energy_at or datetime.utcnow())).total_seconds())),
      'auto_cycle_seconds':60,'auto_cycle_progress':0,'is_admin':admin,'can_moderate_chat':has_perm(db,uid,'chat'),'is_super_admin':is_super_admin(db,uid),'transfer_commission_percent':max(0,min(100,int(setting(db,'transfer_commission_percent',30)))),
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
                core_delta(db, uid, credited, reason='clicker_tap')
        db.add(ClickerTap(user_id=uid, gain=gain_display))
        level_up(a); log_action(db, uid, 'click'); db.commit()
        return j({'ok': True, 'gain': round(gain_display, 2), 'capped': gain_display < gain_full, 'daily_cap': daily_cap, 'earned_today': earned_today + gain_display, 'state': payload(db, uid, u)})
    except Exception as e:db.rollback();log.exception('click failed');return j({'error':str(e)},500)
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
async def private_users(req):
    """Список личных сообщений, а не список всех зарегистрированных игроков.
    В выдачу попадают только те пользователи, с которыми у текущего
    пользователя действительно существует переписка (хотя бы одно сообщение
    в любую сторону). Порядок - по последнему сообщению, новые диалоги сверху.
    После полного удаления переписки пользователь автоматически исчезает
    из этого списка.
    """
    uid,_=auth(req); db=SessionLocal()
    try:
        peer=case(
            (ClickerPrivateMessage.sender_id==uid, ClickerPrivateMessage.recipient_id),
            else_=ClickerPrivateMessage.sender_id
        )
        latest_ids=db.query(func.max(ClickerPrivateMessage.id).label('last_id')).filter(
            (ClickerPrivateMessage.sender_id==uid)|(ClickerPrivateMessage.recipient_id==uid)
        ).group_by(peer).subquery()
        rows=db.query(ClickerPrivateMessage).filter(
            ClickerPrivateMessage.id.in_(db.query(latest_ids.c.last_id))
        ).order_by(ClickerPrivateMessage.id.desc()).all()
        peer_ids=[]
        for msg in rows:
            other=msg.recipient_id if msg.sender_id==uid else msg.sender_id
            peer_ids.append(other)
        accounts={a.user_id:a for a in db.query(ClickerAccount).filter(ClickerAccount.user_id.in_(peer_ids)).all()} if peer_ids else {}
        out=[]
        for msg in rows:
            other=msg.recipient_id if msg.sender_id==uid else msg.sender_id
            a=accounts.get(other)
            if not a:
                continue
            out.append({
                'user_id':other,
                'name':a.display_name or f'User {other}',
                'username':a.username or '',
                'tag':a.game_tag or '',
                'last_message':msg.text or '📎 Вложение',
                'last_message_at':msg.created_at.isoformat(),
                'last_message_id':msg.id,
                'unread':int(msg.recipient_id==uid and msg.read_at is None)
            })
        return j({'users':out})
    finally: db.close()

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
                  'subscribers_count':int(subscribers_count),'is_subscribed':is_subscribed,'games_button_visible':bool(_mafia_config(db).get('games_button_visible',True))})
    finally:db.close()
async def private_get(req):
    uid,_=auth(req); other=int(req.query.get('user_id') or 0)
    if not other or other==uid:return j({'error':'Некорректный пользователь'},400)
    db=SessionLocal()
    try:
        if not db.query(ClickerAccount).filter_by(user_id=other).first(): return j({'error':'Пользователь не зарегистрирован в Clicker'},404)
        rows=db.query(ClickerPrivateMessage).filter(((ClickerPrivateMessage.sender_id==uid)&(ClickerPrivateMessage.recipient_id==other))|((ClickerPrivateMessage.sender_id==other)&(ClickerPrivateMessage.recipient_id==uid))).order_by(ClickerPrivateMessage.id.desc()).limit(100).all()
        for x in rows:
            if x.recipient_id==uid and x.read_at is None: x.read_at=datetime.utcnow()
        db.commit()
        users={a.user_id:a for a in db.query(ClickerAccount).filter(ClickerAccount.user_id.in_({uid,other})).all()}
        out=[]
        for x in reversed(rows):
            a=users.get(x.sender_id)
            out.append({'id':x.id,'sender_id':x.sender_id,'recipient_id':x.recipient_id,'text':x.text,'attachment_url':x.attachment_url,'created_at':x.created_at.isoformat(),'name':(a.display_name if a else f'User {x.sender_id}'),'username':(a.username if a else '')})
        return j({'messages':out,'user':{'user_id':other,'name':users.get(other).display_name if users.get(other) else f'User {other}','username':users.get(other).username if users.get(other) else ''}})
    finally: db.close()

async def private_post(req):
    uid,u=auth(req); d=await req.json(); other=int(d.get('recipient_id') or 0); textv=str(d.get('text') or '').strip()[:1000]; attachment=str(d.get('attachment_url') or '').strip()[:500]
    if not other or other==uid:return j({'error':'Некорректный получатель'},400)
    if not textv and not attachment:return j({'error':'Пустое сообщение'},400)
    db=SessionLocal()
    try:
        ban=banned_error(account(db,uid,u))
        if ban:return ban
        if not db.query(ClickerAccount).filter_by(user_id=other).first():return j({'error':'Пользователь не зарегистрирован в Clicker'},404)
        cutoff=datetime.utcnow()-timedelta(seconds=10)
        recent=db.query(ClickerPrivateMessage).filter(ClickerPrivateMessage.sender_id==uid,ClickerPrivateMessage.created_at>=cutoff).count()
        if recent>=5:return j({'error':'Слишком много сообщений. Подождите немного.'},429)
        msg=ClickerPrivateMessage(sender_id=uid,recipient_id=other,text=textv or ('📎 Вложение'),attachment_url=attachment or None); db.add(msg)
        name=str(u.get('first_name') or u.get('username') or f'User {uid}')
        notif_text=f'{name}: {textv}' if textv else f'{name} прислал(а) вложение'
        db.add(ClickerNotification(recipient_id=other,title='💬 Новое личное сообщение',text=notif_text,status='created'))
        db.commit()
        return j({'ok':True,'id':msg.id,'sender_id':uid,'recipient_id':other,'text':msg.text,'attachment_url':msg.attachment_url,'created_at':msg.created_at.isoformat(),'name':name})
    finally: db.close()

PRIVATE_UPLOAD_EXT={'.jpg','.jpeg','.png','.gif','.webp','.pdf'}
PRIVATE_UPLOAD_DIR=os.path.join(os.path.dirname(__file__),'assets','uploads','private')
VOICE_UPLOAD_EXT={'.webm','.ogg','.oga','.mp3','.m4a','.wav'}
VOICE_UPLOAD_DIR=os.path.join(os.path.dirname(__file__),'assets','uploads','voice')
ASSISTANT_FILE_UPLOAD_DIR=os.path.join(os.path.dirname(__file__),'assets','uploads','assistant_files')
async def voice_upload(req):
    """Голосовое сообщение (запись с микрофона) для общего/личных чатов
    Mini App - по последней просьбе доступно ТОЛЬКО админам. Не путать
    с рацией/группой SCM Assistant - у тех отдельные endpoint'ы
    (/api/assistant/topic/send_voice, /api/assistant/radio/*) и они не
    затронуты этим ограничением."""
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
async def private_upload(req):
    """Вложение к личному сообщению (фото или PDF чека) - доступно ЛЮБОМУ
    авторизованному пользователю, не только админам (в отличие от
    admin_upload) - по просьбе: игрок должен уметь скинуть чек прямо в
    личку, а не только фотографировать в чат с ботом."""
    uid,_=auth(req)
    reader=await req.multipart()
    field=await reader.next()
    if field is None or field.name!='file':return j({'error':'Файл не передан'},400)
    ext=os.path.splitext(field.filename or '')[1].lower()
    if ext not in PRIVATE_UPLOAD_EXT:return j({'error':'Допустимы только фото или PDF'},400)
    os.makedirs(PRIVATE_UPLOAD_DIR,exist_ok=True)
    fname=f"{uuid.uuid4().hex}{ext}"
    fpath=os.path.join(PRIVATE_UPLOAD_DIR,fname)
    size=0;MAX=15*1024*1024
    with open(fpath,'wb') as f:
        while True:
            chunk=await field.read_chunk(65536)
            if not chunk:break
            size+=len(chunk)
            if size>MAX:
                f.close();os.remove(fpath)
                return j({'error':'Файл слишком большой (максимум 15 МБ)'},400)
            f.write(chunk)
    return j({'ok':True,'url':f'/assets/uploads/private/{fname}'})
async def private_clear(req):
    """Удалить переписку с конкретным пользователем - доступно любому из
    участников переписки (в том числе админу после того, как разобрался с
    чеком/вопросом)."""
    uid,_=auth(req);d=await req.json();other=int(d.get('user_id') or 0)
    if not other:return j({'error':'Некорректный пользователь'},400)
    db=SessionLocal()
    try:
        deleted=db.query(ClickerPrivateMessage).filter(((ClickerPrivateMessage.sender_id==uid)&(ClickerPrivateMessage.recipient_id==other))|((ClickerPrivateMessage.sender_id==other)&(ClickerPrivateMessage.recipient_id==uid))).delete(synchronize_session=False)
        db.commit();return j({'ok':True,'deleted':deleted})
    finally:db.close()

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
    uid,_=auth(req);period=req.query.get('period','week');db=SessionLocal();since={'week':datetime.utcnow()-timedelta(days=7),'month':datetime.utcnow()-timedelta(days=30)}.get(period)
    try:
        # Администраторы и администраторы на зарплате никогда не участвуют
        # в пользовательском рейтинге Кликера. Это касается и общего
        # рейтинга, и рейтингов за неделю/месяц.
        excluded_ids = set(_bot_admin_ids(db))
        excluded_ids.update(x.user_id for x in db.query(SalariedAdmin).all())
        rows=[]
        if period=='all':
            # БАГ, который это чинит: раньше сортировка и показанное значение
            # брались напрямую из ClickerAccount.e_balance - это КЕШ, который
            # пересчитывается только когда человек сам заходит в Кликер
            # (account()/regen()). "Е", начисленные через бота (ответ "Е" в
            # чате), пишутся в ту же таблицу PlusPoint (единый источник
            # истины - см. core_balance), но если человек после этого в
            # Кликер не заходил, кеш не обновлялся - в рейтинге "Все время"
            # у него было устаревшее (вплоть до 0) значение и неверное
            # место. Пересчитываем живьём через core_balance() для каждого,
            # как и everywhere else в этом файле.
            rows=db.query(ClickerAccount).all()
            # По просьбе - рейтинг должен ранжироваться по Е-баллам
            # (core_balance), а не по XP - это разные метрики: XP растёт от
            # действий в игре, Е-баллы - реальный баланс (общий с ботом).
            vals=[(a,int(a.xp or 0),core_balance(db,a.user_id)) for a in rows if a.user_id not in excluded_ids]
            vals.sort(key=lambda t:(t[2],t[1]),reverse=True)
            vals=vals[:100]
        else:
            # БАГ, который это чинит: раньше "Неделя"/"Месяц" считались только по
            # ClickerTap (клики внутри самого Кликера за период) - "Е", начисленные
            # через бота (ответ "Е" в чате) за тот же период, в этот срез вообще не
            # попадали, хотя это одна и та же система (см. core_balance/core_delta).
            # Считаем период-активность по PlusPoint - тому же источнику, откуда
            # берётся сам баланс - с тем же фильтром по chat_id, что и core_balance.
            cid=core_chat_id(db)
            pq=db.query(PlusPoint.receiver_id,func.sum(PlusPoint.amount)).filter(PlusPoint.created_at>=since)
            if cid:pq=pq.filter(PlusPoint.chat_id==cid)
            # Для недельного/месячного рейтинга порядок и показанное значение
            # должны использовать ОДНУ И ТУ ЖЕ метрику. Раньше строки сортировались
            # по заработанному за период, а в интерфейсе показывался текущий
            # общий баланс a.e_balance. Из-за этого, например, игрок с E 288 мог
            # оказаться выше игрока с E 316. Теперь в рейтинге за период показываем
            # и сортируем именно по E, заработанным за выбранный период.
            q=pq.group_by(PlusPoint.receiver_id).order_by(func.sum(PlusPoint.amount).desc()).limit(100).all();vals=[]
            for u,v in q:
                if u in excluded_ids:
                    continue
                a=account(db,u);period_e=int(v or 0)
                vals.append((a,period_e,period_e))
        out=[]
        for i,(a,xp,e) in enumerate(vals,1):
            p=profile(db,a.user_id);out.append({'position':i,'user_id':a.user_id,'name':a.display_name or (p.name if p else 'Игрок'),'username':a.username or (p.username if p else ''),'tag':a.game_tag,'level':a.level,'xp':xp,'e':e})
        # БАГ, который это чинит: раньше ответ вообще не содержал поле 'me' -
        # ассистент ждёт его, чтобы показать твою собственную строку с
        # позицией, если тебя нет в первой сотне (там же, где "···" разделитель
        # в интерфейсе) - без этого поля эта строка никогда не появлялась.
        # Считаем позицию по тому же полному (ещё не обрезанному до 100)
        # списку vals, что и сам рейтинг.
        me_row=None
        if uid not in excluded_ids:
            for i,(a,xp,e) in enumerate(vals,1):
                if a.user_id==uid:
                    p=profile(db,uid);me_row={'position':i,'user_id':a.user_id,'name':a.display_name or (p.name if p else 'Игрок'),'username':a.username or (p.username if p else ''),'tag':a.game_tag,'level':a.level,'xp':xp,'e':e,'is_me':True}
                    break
        if me_row is None and uid not in excluded_ids:
            # Если пользователь вообще не встретился в списке (например, нет
            # активности за "Неделя"/"Месяц") - всё равно отдаём его текущий
            # общий баланс без точной позиции в ЭТОМ периоде, чтобы карточка
            # профиля не оставалась пустой.
            a=account(db,uid);me_row={'position':0,'user_id':uid,'name':a.display_name or 'Игрок','username':a.username,'tag':a.game_tag,'level':a.level,'xp':0,'e':a.e_balance,'is_me':True}
        return j({'rows':out,'me':me_row})
    finally:db.close()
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
        if not r:r=ClickerDailyClaim(user_id=uid,streak=0);db.add(r);db.flush()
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

async def cleanup_old_chat_messages(max_age_hours: int = None):
    """Удаляет сообщения SCM Chat старше заданного срока (по умолчанию 7
    дней = 168 часов, настраивается через ClickerSetting chat_cleanup_hours -
    было 24 часа, по просьбе увеличено).

    Чистим историю общего Clicker-чата ПОЛНОСТЬЮ (текст+голосовые), а в
    личных сообщениях - только голосовые вложения (сам текст переписки не
    трогаем, это не то же самое, что общий чат - по просьбе "голосовые
    сообщения... чтобы не хранились, будут удаляться тоже в течение семи
    дней", остальной текстовой истории личных сообщений это не касалось).
    Заодно удаляем сами файлы голосовых с диска, а не только строки в базе.

    Сообщения группы SCM / рации из SCM Game Assistant (source='telegram',
    та же таблица) чистятся ОТДЕЛЬНО и всегда через 24 часа, независимо от
    chat_cleanup_hours - по просьбе "раз в удаляют в чате, не в кнопку, а
    чтобы каждые 24 часа очищался чат [ассистента]". Это не касается
    сообщений Mini App (source='clicker') - для них срок остаётся прежним.
    """
    db = SessionLocal()
    try:
        if max_age_hours is None:
            max_age_hours = int(setting_float(db, 'chat_cleanup_hours', 168))
        cutoff = datetime.utcnow() - timedelta(hours=max_age_hours)
        old_chat = db.query(ClickerChatMessage).filter(
            ClickerChatMessage.created_at < cutoff,
            ClickerChatMessage.source == 'clicker',
        ).all()
        assistant_cutoff = datetime.utcnow() - timedelta(hours=24)
        old_assistant_chat = db.query(ClickerChatMessage).filter(
            ClickerChatMessage.created_at < assistant_cutoff,
            ClickerChatMessage.source == 'telegram',
        ).all()
        old_chat = old_chat + old_assistant_chat
        chat_attachments = [x.attachment_url for x in old_chat if x.attachment_url]
        deleted = len(old_chat)
        for x in old_chat:
            db.delete(x)
        old_voice_private = db.query(ClickerPrivateMessage).filter(
            ClickerPrivateMessage.created_at < cutoff,
            ClickerPrivateMessage.attachment_url.isnot(None),
            ClickerPrivateMessage.attachment_url.like('%/uploads/voice/%')
        ).all()
        private_attachments = [x.attachment_url for x in old_voice_private]
        for x in old_voice_private:
            db.delete(x)
        db.commit()
        root = os.path.dirname(__file__)
        for rel_url in chat_attachments + private_attachments:
            try:
                fpath = os.path.join(root, rel_url.lstrip('/'))
                if os.path.isfile(fpath):
                    os.remove(fpath)
            except Exception:
                pass
        if deleted or private_attachments:
            log.info(f"🧹 SCM Chat: удалено старых сообщений: {deleted}, голосовых в личке: {len(private_attachments)}")
        return int(deleted or 0)
    except Exception:
        db.rollback()
        log.exception("Ошибка очистки старых сообщений SCM Chat")
        return 0
    finally:
        db.close()


async def assistant_pair_create(req):
    nonce=str(req.query.get('nonce','')).strip()[:128]
    if len(nonce) < 24:
        return j({'error':'Invalid pairing code'},400)
    db=SessionLocal()
    try:
        old=db.query(AssistantPairing).filter_by(nonce=nonce).first()
        if old:
            return j({'ok':True,'expires_in':600})
        db.add(AssistantPairing(nonce=nonce,expires_at=datetime.utcnow()+timedelta(minutes=10)))
        db.commit(); return j({'ok':True,'expires_in':600})
    finally:
        db.close()

async def assistant_pair_claim(req):
    """Claim a pairing created for SCM Game Assistant."""
    nonce = str(req.query.get('nonce', '')).strip()[:128]
    try:
        user_id = int(req.query.get('user_id', '0'))
    except (TypeError, ValueError):
        user_id = 0
    if len(nonce) < 24 or user_id <= 0:
        return j({'error': 'Invalid pairing data'}, 400)
    db = SessionLocal()
    try:
        row = db.query(AssistantPairing).filter_by(nonce=nonce).first()
        if not row:
            return j({'error': 'Pairing not found'}, 404)
        now = datetime.utcnow()
        if row.used_at is not None or row.expires_at < now:
            return j({'error': 'Pairing expired'}, 410)
        if row.user_id and int(row.user_id) != user_id:
            return j({'error': 'Pairing already claimed'}, 409)
        row.user_id = user_id
        db.commit()
        return j({'ok': True, 'user_id': user_id})
    finally:
        db.close()

RADIO_STATE={}  # (chat_id,topic_id) -> {'user_id':int,'name':str,'started_at':float}
RADIO_STALE_SEC=20
RADIO_PRESENCE={}  # (chat_id,topic_id) -> {user_id: {'name':str,'last_seen':float}}
RADIO_PRESENCE_STALE_SEC=45  # heartbeat раз в ~15-20с с клиента - 45с с запасом на пропущенный тик
RADIO_BLOCKED_KEY='assistant_radio_blocked_users'

def radio_blocked_users(db):
    row=db.query(ClickerSetting).filter_by(key=RADIO_BLOCKED_KEY).first()
    try:return {int(x) for x in json.loads(row.value)} if row and row.value else set()
    except Exception:return set()

def save_radio_blocked_users(db, users):
    row=db.query(ClickerSetting).filter_by(key=RADIO_BLOCKED_KEY).first(); val=json.dumps(sorted(int(x) for x in users))
    if row: row.value=val
    else: db.add(ClickerSetting(key=RADIO_BLOCKED_KEY,value=val))

ASSISTANT_PRESENCE={}  # uid -> {'name':str,'last_seen':float} - "сколько людей сейчас держат SCM Assistant открытым", не путать с рацией
ASSISTANT_PRESENCE_STALE_SEC=90  # heartbeat раз в ~60с с клиента
def radio_key(chat_id,topic_id):return f"{chat_id}:{topic_id or 0}"
async def assistant_radio_start(req):
    """Отметить, что пользователь говорит. Одновременно могут говорить несколько людей."""
    uid,u=auth(req);d=await req.json()
    try:chat_id=int(d.get('chat_id',0))
    except (TypeError,ValueError):chat_id=0
    topic_raw=d.get('topic_id');topic_id=int(topic_raw) if topic_raw not in (None,'','0') else None
    if chat_id==0:return j({'error':'chat_id обязателен'},400)
    db=SessionLocal()
    try:
        if uid in radio_blocked_users(db): return j({'error':'Вы заблокированы в рации'},403)
        a=account(db,uid,u);name=a.display_name or f'User {uid}'
    finally:db.close()
    key=radio_key(chat_id,topic_id); now=time.time()
    RADIO_STATE.setdefault(key,{})[uid]={'user_id':uid,'name':name,'started_at':now}
    return j({'ok':True})

async def assistant_radio_stop(req):
    uid,_=auth(req);d=await req.json()
    try:chat_id=int(d.get('chat_id',0))
    except (TypeError,ValueError):chat_id=0
    topic_raw=d.get('topic_id');topic_id=int(topic_raw) if topic_raw not in (None,'','0') else None
    key=radio_key(chat_id,topic_id);cur=RADIO_STATE.get(key,{})
    cur.pop(uid,None)
    if not cur: RADIO_STATE.pop(key,None)
    return j({'ok':True})

async def assistant_radio_status(req):
    uid,_=auth(req)
    try:chat_id=int(req.query.get('chat_id','0'))
    except (TypeError,ValueError):chat_id=0
    topic_raw=req.query.get('topic_id');topic_id=int(topic_raw) if topic_raw not in (None,'','0') else None
    key=radio_key(chat_id,topic_id);now=time.time();cur=RADIO_STATE.get(key,{})
    speakers=[v for v in cur.values() if now-v['started_at']<RADIO_STALE_SEC]
    if len(speakers)!=len(cur):
        for k in list(cur):
            if now-cur[k]['started_at']>=RADIO_STALE_SEC: cur.pop(k,None)
    return j({'occupied':bool(speakers),'name':speakers[0]['name'] if speakers else '', 'is_me':any(x['user_id']==uid for x in speakers), 'speakers':speakers})

async def assistant_radio_heartbeat(req):
    """Отметить, что пользователь сейчас находится в рации."""
    uid,u=auth(req);d=await req.json()
    try:chat_id=int(d.get('chat_id',0))
    except (TypeError,ValueError):chat_id=0
    topic_raw=d.get('topic_id');topic_id=int(topic_raw) if topic_raw not in (None,'','0') else None
    if chat_id==0:return j({'error':'chat_id обязателен'},400)
    db=SessionLocal()
    try:
        if uid in radio_blocked_users(db): return j({'error':'Вы заблокированы в рации'},403)
        a=account(db,uid,u);name=a.display_name or f'User {uid}'
    finally:db.close()
    key=radio_key(chat_id,topic_id)
    RADIO_PRESENCE.setdefault(key,{})[uid]={'name':name,'last_seen':time.time()}
    return j({'ok':True})

async def assistant_radio_leave(req):
    uid,_=auth(req);d=await req.json()
    try:chat_id=int(d.get('chat_id',0))
    except (TypeError,ValueError):chat_id=0
    topic_raw=d.get('topic_id');topic_id=int(topic_raw) if topic_raw not in (None,'','0') else None
    key=radio_key(chat_id,topic_id)
    if key in RADIO_PRESENCE:RADIO_PRESENCE[key].pop(uid,None)
    if key in RADIO_STATE: RADIO_STATE[key].pop(uid,None)
    return j({'ok':True})

async def assistant_radio_presence(req):
    uid,_=auth(req)
    try:chat_id=int(req.query.get('chat_id','0'))
    except (TypeError,ValueError):chat_id=0
    topic_raw=req.query.get('topic_id');topic_id=int(topic_raw) if topic_raw not in (None,'','0') else None
    key=radio_key(chat_id,topic_id);now=time.time(); entries=RADIO_PRESENCE.get(key,{})
    cur=RADIO_STATE.get(key,{})
    speakers={k for k,v in cur.items() if now-v['started_at']<RADIO_STALE_SEC}
    db=SessionLocal()
    try:
        blocked=radio_blocked_users(db)
        users=[]
        for k,v in entries.items():
            if now-v['last_seen']<RADIO_PRESENCE_STALE_SEC and k not in blocked:
                try: target_uid=int(k)
                except (TypeError,ValueError): target_uid=0
                role,_perms=get_role_info(db,target_uid) if target_uid else (None,set())
                if target_uid in ROOT_ADMINS or role=='super':
                    role_code='super'; role_label='👑 Главный администратор'
                elif role=='admin':
                    role_code='admin'; role_label='🛡 Администратор'
                elif role=='moderator':
                    role_code='moderator'; role_label='🧰 Модератор'
                else:
                    role_code='user'; role_label='👤 Пользователь'
                users.append({'user_id':target_uid or k,'name':v['name'],'speaking':k in speakers,'blocked':k in blocked,'role':role_code,'role_label':role_label})
        blocked_users=[]
        if is_admin(db,uid):
            for target in sorted(blocked):
                try: target_uid=int(target)
                except (TypeError,ValueError): target_uid=0
                a=db.query(ClickerAccount).filter_by(user_id=target_uid).first() if target_uid else None
                role,_perms=get_role_info(db,target_uid) if target_uid else (None,set())
                if target_uid in ROOT_ADMINS or role=='super':
                    role_code='super'; role_label='👑 Главный администратор'
                elif role=='admin':
                    role_code='admin'; role_label='🛡 Администратор'
                elif role=='moderator':
                    role_code='moderator'; role_label='🧰 Модератор'
                else:
                    role_code='user'; role_label='👤 Пользователь'
                blocked_users.append({'user_id':target_uid or target,'name':(a.display_name if a and getattr(a,'display_name',None) else f'User {target}'),'role':role_code,'role_label':role_label})
        return j({'count':len(users),'users':users,'speakers':[x for x in users if x['speaking']],'blocked_users':blocked_users})
    finally:
        db.close()

async def admin_assistant_radio_block(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'chat') and not is_super_admin(db,uid): return j({'error':'Forbidden'},403)
        target=int(d.get('user_id',0)); blocked=bool(d.get('blocked',True))
        if target<=0:return j({'error':'user_id обязателен'},400)
        users=radio_blocked_users(db)
        if blocked: users.add(target)
        else: users.discard(target)
        save_radio_blocked_users(db,users);db.commit()
        for key,entries in list(RADIO_PRESENCE.items()):
            if blocked: entries.pop(target,None)
        for key,entries in list(RADIO_STATE.items()):
            if blocked: entries.pop(target,None)
        return j({'ok':True,'user_id':target,'blocked':blocked})
    finally:db.close()

async def assistant_heartbeat(req):
    """Отметить, что человек сейчас держит SCM Assistant открытым (не
    привязано к рации - это общий счётчик "сколько людей сейчас в
    ассистенте", видно на главном экране приложения)."""
    uid,u=auth(req)
    db=SessionLocal()
    try:a=account(db,uid,u);name=a.display_name or f'User {uid}'
    finally:db.close()
    ASSISTANT_PRESENCE[uid]={'name':name,'last_seen':time.time()}
    return j({'ok':True})
def parse_gather_message(text):
    """Разбирает текст итогового сообщения бота со списком дилеров/
    спонсоров/гостей. Формат "плавающий" (ручной ввод модераторов, не
    строгий шаблон) - поэтому парсер терпимый, а не строгий regex под
    один вид строки. Примеры реальных строк, которые должны разбираться:
      "1. Bonochka | ui51i — 🎫 12"           -> ник, тег, билеты
      "4. SCM леха  — 💎 400"                  -> ник без тега, алмазы
      "21.Анастейша тег:13l65t 3"              -> без "|", без тире, счёт в конце
      "1. Кролик | ndjj"                       -> гость, без счёта вообще
    Возвращает {'dealers':[...], 'sponsors':[...], 'guests':[...]}, каждый
    элемент {'nick','tag','tickets'|'diamonds'(если применимо)}."""
    result = {'dealers': [], 'sponsors': [], 'guests': []}
    section = None
    num_re = re.compile(r'^\s*\d+[.\)]\s*')
    for raw in (text or '').split('\n'):
        line = raw.strip()
        if not line:
            continue
        low = line.lower()
        if 'дилер' in low:
            section = 'dealers'; continue
        if 'спонсор' in low:
            section = 'sponsors'; continue
        if 'гост' in low:
            section = 'guests'; continue
        if section is None:
            continue
        m = num_re.match(line)
        body = line[m.end():] if m else line
        dash = '—' if '—' in body else ('–' if '–' in body else None)
        if dash:
            left, right = body.split(dash, 1)
        else:
            left, right = body, ''
        left = left.strip()
        nick, tag, count_tail = left, '', ''
        if '|' in left:
            nick, tag = left.split('|', 1)
            nick = nick.strip(); tag = tag.strip()
        elif 'тег:' in left.lower():
            idx = left.lower().index('тег:')
            nick = left[:idx].strip()
            after = left[idx+4:].strip()
            tm = re.match(r'^(\S+)', after)
            if tm:
                tag = tm.group(1)
                count_tail = after[len(tag):]
        tag = tag.lstrip('@').strip()
        if not nick:
            continue
        entry = {'nick': nick[:80], 'tag': tag[:64]}
        if section in ('dealers', 'sponsors'):
            src = right if dash else count_tail
            nums = re.findall(r'\d+', src)
            count = int(nums[-1]) if nums else 0
            entry['tickets' if section == 'dealers' else 'diamonds'] = count
        result[section].append(entry)
    return result
def _import_gather_from_text(db, text):
    """Разбирает и СОХРАНЯЕТ итоговый список - переиспользуется и из
    HTTP-эндпоинта (ручной импорт текста), и из middleware (авто-импорт
    прямо из сообщения бота в группе)."""
    parsed = parse_gather_message(text)
    if not any(parsed.values()):
        return None
    old = _gather_list(db)
    for cat in ('dealers', 'sponsors', 'guests'):
        old_by_key = {(e.get('nick', '').strip().lower(), e.get('tag', '').strip().lower()): e for e in old.get(cat, [])}
        for entry in parsed[cat]:
            key = (entry['nick'].strip().lower(), entry.get('tag', '').strip().lower())
            prev = old_by_key.get(key)
            entry['checked'] = bool(prev.get('checked')) if prev else False
            entry['id'] = prev['id'] if prev else uuid.uuid4().hex[:10]
    _save_gather_list(db, parsed)
    db.commit()
    return parsed
def _gather_list(db):
    row=db.query(Settings).filter_by(key='assistant_gather_list').first()
    try:return json.loads(row.value) if row and row.value else {'dealers':[],'sponsors':[],'guests':[]}
    except Exception:return {'dealers':[],'sponsors':[],'guests':[]}
def _save_gather_list(db,data):
    row=db.query(Settings).filter_by(key='assistant_gather_list').first();val=json.dumps(data)
    if row:row.value=val
    else:db.add(Settings(key='assistant_gather_list',value=val))
def _require_staff(db,uid):
    """Дилеры/спонсоры/гости - список видят и правят только админы и
    модераторы Clicker (любая роль, кроме None) - по прямой просьбе."""
    role,_=get_role_info(db,uid)
    return role is not None
async def assistant_gather_import(req):
    """Ручной импорт текста итогового списка (на случай, если бот постит
    его не в тот топик, что отслеживает автоматика) - вставил текст
    целиком, список разобрался и появился."""
    uid,_=auth(req);d=await req.json();db=SessionLocal()
    try:
        if not _require_staff(db,uid):return j({'error':'Доступно только админам и модераторам'},403)
        text=str(d.get('text',''))
        parsed=_import_gather_from_text(db,text)
        if parsed is None:return j({'error':'Не удалось найти дилеров/спонсоров/гостей в тексте'},400)
        return j(parsed)
    finally:db.close()
async def assistant_gather_get(req):
    uid,_=auth(req);db=SessionLocal()
    try:
        if not _require_staff(db,uid):return j({'error':'Доступно только админам и модераторам'},403)
        data=_gather_list(db)
        # Обогащаем каждую запись реальным Telegram user_id (по тегу
        # игрока в базе Clicker) - если найден, приложение сможет
        # показать настоящую аватарку через /api/avatar/{user_id} и
        # реальный ID вместо пустой заглушки.
        for cat in ('dealers','sponsors','guests'):
            for entry in data.get(cat,[]):
                tag=(entry.get('tag') or '').strip()
                entry['found_user_id']=None
                if tag:
                    acc=db.query(ClickerAccount).filter(ClickerAccount.game_tag==tag).first()
                    if acc:entry['found_user_id']=acc.user_id
        return j(data)
    finally:db.close()
async def assistant_gather_add(req):
    uid,_=auth(req);d=await req.json();db=SessionLocal()
    try:
        if not _require_staff(db,uid):return j({'error':'Доступно только админам и модераторам'},403)
        cat=str(d.get('category','')).strip()
        if cat not in ('dealers','sponsors','guests'):return j({'error':'Неверная категория'},400)
        nick=str(d.get('nick','')).strip()[:80];tag=str(d.get('tag','')).strip().lstrip('@')[:64]
        if not nick:return j({'error':'Укажите ник'},400)
        entry={'id':uuid.uuid4().hex[:10],'nick':nick,'tag':tag,'checked':False}
        if cat=='dealers':entry['tickets']=int(d.get('count',0) or 0)
        elif cat=='sponsors':entry['diamonds']=int(d.get('count',0) or 0)
        data=_gather_list(db);data.setdefault(cat,[]).append(entry);_save_gather_list(db,data);db.commit()
        return j(data)
    finally:db.close()
async def assistant_gather_check(req):
    uid,_=auth(req);d=await req.json();db=SessionLocal()
    try:
        if not _require_staff(db,uid):return j({'error':'Доступно только админам и модераторам'},403)
        cat=str(d.get('category',''));eid=str(d.get('id',''));checked=bool(d.get('checked',False))
        data=_gather_list(db)
        for x in data.get(cat,[]):
            if x.get('id')==eid:x['checked']=checked;break
        _save_gather_list(db,data);db.commit()
        return j(data)
    finally:db.close()
async def assistant_gather_remove(req):
    uid,_=auth(req);d=await req.json();db=SessionLocal()
    try:
        if not _require_staff(db,uid):return j({'error':'Доступно только админам и модераторам'},403)
        cat=str(d.get('category',''));eid=str(d.get('id',''))
        data=_gather_list(db);data[cat]=[x for x in data.get(cat,[]) if x.get('id')!=eid]
        _save_gather_list(db,data);db.commit()
        return j(data)
    finally:db.close()
async def assistant_gather_clear(req):
    uid,_=auth(req);db=SessionLocal()
    try:
        if not _require_staff(db,uid):return j({'error':'Доступно только админам и модераторам'},403)
        _save_gather_list(db,{'dealers':[],'sponsors':[],'guests':[]});db.commit()
        return j({'dealers':[],'sponsors':[],'guests':[]})
    finally:db.close()
ASSISTANT_VERSION_BASE=1000  # см. app/build.gradle: versionCode = GITHUB_RUN_NUMBER + 1000
async def _github_api_get(path,accept='application/vnd.github+json'):
    """GET-запрос к GitHub API с токеном из настроек админки (👑 Супер
    админ панель -> ⚙ Система/Settings -> "GitHub токен доступа") - если
    там пусто, подстраховываемся переменной окружения GITHUB_TOKEN.
    Репозиторий приватный - без токена GitHub отдаёт 404 вместо 401,
    чтобы не палить существование репо. Токен НИКОГДА не должен попадать
    в приложение - вся логика обновления идёт через наш сервер именно
    поэтому."""
    db=SessionLocal()
    try:token=setting(db,'github_token','') or os.getenv('GITHUB_TOKEN','')
    finally:db.close()
    if not token:
        raise RuntimeError('GitHub токен не настроен (Settings -> GitHub токен доступа)')
    import aiohttp as _aiohttp
    headers={'Authorization':f'Bearer {token}','Accept':accept,'X-GitHub-Api-Version':'2022-11-28'}
    async with _aiohttp.ClientSession() as s:
        async with s.get(path,headers=headers) as r:
            if r.status>=400:
                raise RuntimeError(f'GitHub API {r.status}')
            if accept=='application/octet-stream':
                return await r.read(),r.headers.get('Content-Type','application/vnd.android.package-archive')
            return await r.json()
def _assistant_repo(db):
    return setting(db,'github_repo','ctpactb666-tech/SCM-Game-Assistant')
async def assistant_update_check(req):
    """Сравнивает версию последнего билда на GitHub с той, что прислал
    телефон - номер сборки достаём из тега релиза (build-N), реальный
    versionCode вычисляем по той же формуле, что и в app/build.gradle."""
    uid,_=auth(req)
    db=SessionLocal()
    try:repo=_assistant_repo(db)
    finally:db.close()
    try:
        releases=await _github_api_get(f'https://api.github.com/repos/{repo}/releases?per_page=1')
        if not releases:return j({'update_available':False})
        rel=releases[0]
        tag=rel.get('tag_name','')
        m=re.match(r'build-(\d+)',tag)
        if not m:return j({'update_available':False})
        run_number=int(m.group(1))
        latest_code=run_number+ASSISTANT_VERSION_BASE
        asset=next((a for a in rel.get('assets',[]) if a.get('name','').endswith('.apk')),None)
        if not asset:return j({'update_available':False})
        return j({'update_available':True,'latest_version_code':latest_code,'tag':tag,'asset_id':asset['id'],'size':asset.get('size',0)})
    except Exception as e:
        return j({'update_available':False,'error':str(e)})
async def assistant_update_download(req):
    """Скачивает сам APK с GitHub (через токен из настроек) и отдаёт его
    телефону как обычный файл - телефону для этого не нужен вообще
    никакой доступ к GitHub."""
    uid,_=auth(req)
    db=SessionLocal()
    try:repo=_assistant_repo(db)
    finally:db.close()
    asset_id=req.query.get('asset_id','')
    if not asset_id or not asset_id.isdigit():return j({'error':'asset_id обязателен'},400)
    try:
        data,content_type=await _github_api_get(f'https://api.github.com/repos/{repo}/releases/assets/{asset_id}',accept='application/octet-stream')
        return web.Response(body=data,content_type='application/vnd.android.package-archive',headers={'Content-Disposition':'attachment; filename="scm-assistant-update.apk"'})
    except Exception as e:
        return j({'error':str(e)},502)
async def assistant_online_count(req):
    auth(req)
    now=time.time()
    active=[v for v in ASSISTANT_PRESENCE.values() if now-v['last_seen']<ASSISTANT_PRESENCE_STALE_SEC]
    return j({'count':len(active)})
async def assistant_topic_messages(req):
    """History for a specific Telegram chat_id/topic_id, so SCM Game Assistant
    can show a real Telegram group/topic right inside the overlay, without
    switching to the Telegram app. Only messages the mirror middleware has
    already logged (AssistantChatMirrorMiddleware, see
    assistant_group_bridge.py) are visible here - the bot must actually be a
    member of that group to see anything."""
    uid,_=auth(req)
    try:chat_id=int(req.query.get('chat_id','0'))
    except (TypeError,ValueError):chat_id=0
    if chat_id==0:return j({'error':'chat_id обязателен'},400)
    topic_raw=req.query.get('topic_id')
    topic_id=int(topic_raw) if topic_raw not in (None,'','0') else None
    db=SessionLocal()
    try:
        q=db.query(ClickerChatMessage).filter(ClickerChatMessage.telegram_chat_id==chat_id,ClickerChatMessage.source=='telegram')
        q=q.filter(ClickerChatMessage.telegram_main_message_id==topic_id) if topic_id is not None else q.filter(ClickerChatMessage.telegram_main_message_id.is_(None))
        rows=q.order_by(ClickerChatMessage.id.desc()).limit(100).all()
        out=[{'id':x.id,'user_id':x.user_id,'name':x.author_name or f'User {x.user_id}','username':x.author_username or '','text':x.text,'attachment_url':x.attachment_url,'created_at':x.created_at.isoformat()} for x in reversed(rows)]
        return j({'messages':out})
    finally:db.close()
async def assistant_topic_send(req):
    """Post text from SCM Game Assistant into the configured Telegram topic."""
    uid,u=auth(req);d=await req.json()
    try:chat_id=int(d.get('chat_id',0))
    except (TypeError,ValueError):chat_id=0
    topic_raw=d.get('topic_id');topic_id=int(topic_raw) if topic_raw not in (None,'','0') else None
    text_v=str(d.get('text','')).strip()
    if chat_id==0 or not text_v:return j({'error':'chat_id и text обязательны'},400)
    bot=req.app.get('bot')
    if not bot:return j({'error':'Бот ещё не готов, попробуйте позже'},503)
    db=SessionLocal()
    try:
        a=account(db,uid,u);display=a.display_name or f'User {uid}'
        try:sent=await bot.send_message(chat_id,f"🎮 {display}: {text_v}",message_thread_id=topic_id)
        except Exception as e:return j({'error':f'Telegram отклонил сообщение: {e}'},502)
        db.add(ClickerChatMessage(user_id=uid,text=text_v,source='telegram',telegram_message_id=sent.message_id,telegram_chat_id=chat_id,telegram_main_message_id=topic_id,author_name=display,author_username=a.username))
        db.commit();return j({'ok':True})
    finally:db.close()
async def assistant_topic_send_file(req):
    """Upload a photo/video/document from SCM Game Assistant and post it to
    the Telegram topic as a normal document. The Assistant chat itself only
    shows a compact text label; it never renders the attachment inline."""
    uid,u=auth(req)
    try: chat_id=int(req.query.get('chat_id','0'))
    except (TypeError,ValueError): chat_id=0
    topic_raw=req.query.get('topic_id'); topic_id=int(topic_raw) if topic_raw not in (None,'','0') else None
    if chat_id==0:return j({'error':'chat_id обязателен'},400)
    bot=req.app.get('bot')
    if not bot:return j({'error':'Бот ещё не готов'},503)
    reader=await req.multipart(); field=await reader.next()
    if field is None or field.name!='file':return j({'error':'Файл не передан'},400)
    original=os.path.basename(field.filename or 'file')
    ext=os.path.splitext(original)[1].lower()
    allowed={'.jpg','.jpeg','.png','.gif','.webp','.mp4','.webm','.mov','.mkv','.pdf','.zip','.rar','.7z','.txt','.doc','.docx','.xls','.xlsx','.csv','.mp3','.m4a','.wav','.ogg'}
    if ext and ext not in allowed:return j({'error':'Этот тип файла не поддерживается'},400)
    os.makedirs(ASSISTANT_FILE_UPLOAD_DIR,exist_ok=True)
    safe_name=f"{uuid.uuid4().hex}{ext}"
    fpath=os.path.join(ASSISTANT_FILE_UPLOAD_DIR,safe_name)
    size=0; MAX=20*1024*1024
    try:
        with open(fpath,'wb') as f:
            while True:
                chunk=await field.read_chunk(65536)
                if not chunk: break
                size+=len(chunk)
                if size>MAX:
                    return j({'error':'Файл слишком большой (максимум 20 МБ)'},400)
                f.write(chunk)
        db=SessionLocal()
        try:
            a=account(db,uid,u); display=a.display_name or f'User {uid}'
            from aiogram.types import FSInputFile
            sent=await bot.send_document(chat_id,FSInputFile(fpath,filename=original),caption=f"🎮 {display}",message_thread_id=topic_id)
            url=f'/assets/uploads/assistant_files/{safe_name}'
            db.add(ClickerChatMessage(user_id=uid,text='',source='telegram',telegram_message_id=sent.message_id,telegram_chat_id=chat_id,telegram_main_message_id=topic_id,author_name=display,author_username=a.username,attachment_url=url))
            db.commit()
            return j({'ok':True,'url':url,'file_name':original})
        finally:
            db.close()
    except Exception as e:
        return j({'error':f'Не удалось отправить файл: {e}'},502)
    finally:
        try:
            if os.path.exists(fpath): os.remove(fpath)
        except Exception: pass

async def assistant_topic_send_voice(req):
    """Upload+post a voice message from SCM Game Assistant into the Telegram topic."""
    uid,u=auth(req)
    try:chat_id=int(req.query.get('chat_id','0'))
    except (TypeError,ValueError):chat_id=0
    topic_raw=req.query.get('topic_id');topic_id=int(topic_raw) if topic_raw not in (None,'','0') else None
    if chat_id==0:return j({'error':'chat_id обязателен'},400)
    bot=req.app.get('bot')
    if not bot:return j({'error':'Бот ещё не готов'},503)
    reader=await req.multipart();field=await reader.next()
    if field is None or field.name!='file':return j({'error':'Файл не передан'},400)
    ext=os.path.splitext(field.filename or '')[1].lower() or '.ogg'
    if ext not in VOICE_UPLOAD_EXT:return j({'error':'Недопустимый формат голосового сообщения'},400)
    os.makedirs(VOICE_UPLOAD_DIR,exist_ok=True)
    fname=f"{uuid.uuid4().hex}{ext}";fpath=os.path.join(VOICE_UPLOAD_DIR,fname)
    size=0;MAX=8*1024*1024
    with open(fpath,'wb') as f:
        while True:
            chunk=await field.read_chunk(65536)
            if not chunk:break
            size+=len(chunk)
            if size>MAX:
                f.close();os.remove(fpath);return j({'error':'Голосовое слишком длинное (максимум 8 МБ)'},400)
            f.write(chunk)
    db=SessionLocal()
    try:
        a=account(db,uid,u);display=a.display_name or f'User {uid}'
        # Отправка в реальный Telegram - best-effort, не блокирует "рацию"
        # внутри ассистента. У send_audio/send_voice в Telegram время от
        # времени встречается загадочная немота на некоторых устройствах;
        # пока не будет объяснения, играть голосовые надёжнее прямо в
        # приложении (через ClickerChatMessage.attachment_url ниже), чем
        # полагаться на доставку через бота.
        telegram_message_id=None
        try:
            from aiogram.types import FSInputFile
            sent=await bot.send_audio(chat_id,FSInputFile(fpath),caption=f"🎮 {display}",message_thread_id=topic_id)
            telegram_message_id=sent.message_id
        except Exception:
            pass
        db.add(ClickerChatMessage(user_id=uid,text='',source='telegram',telegram_message_id=telegram_message_id,telegram_chat_id=chat_id,telegram_main_message_id=topic_id,author_name=display,author_username=a.username,attachment_url=f'/assets/uploads/voice/{fname}'))
        db.commit();return j({'ok':True,'url':f'/assets/uploads/voice/{fname}'})
    finally:db.close()
async def assistant_pair_exchange(req):
    nonce=str(req.query.get('nonce','')).strip()[:128]
    if len(nonce) < 24:
        return j({'error':'Invalid pairing code'},400)
    db=SessionLocal()
    try:
        row=db.query(AssistantPairing).filter_by(nonce=nonce).first()
        if not row:
            return j({'error':'Pairing not found'},404)
        now=datetime.utcnow()
        if row.used_at is not None or row.expires_at < now:
            return j({'error':'Pairing expired'},410)
        if not row.user_id:
            return j({'ok':False,'status':'waiting'},202)
        token=_session_token(row.user_id)
        row.used_at=now; db.commit()
        return j({'ok':True,'user_id':int(row.user_id),'session_token':token})
    finally:
        db.close()

async def chat_get(req):
    """История для встроенного чата Mini App ('Общий чат'). Показываем
    только source='clicker' - сообщения из рации/группы SCM Assistant
    (source='telegram') идут через отдельные экраны в приложении и не
    должны просачиваться сюда."""
    uid,_=auth(req);db=SessionLocal()
    try:
        rows=db.query(ClickerChatMessage).filter(ClickerChatMessage.source=='clicker').order_by(ClickerChatMessage.id.desc()).limit(100).all()
        out=[]
        for x in reversed(rows):
            a=db.query(ClickerAccount).filter_by(user_id=x.user_id).first();p=profile(db,x.user_id)
            admin=is_admin(db,x.user_id)
            out.append({'id':x.id,'user_id':x.user_id,'text':x.text,'created_at':x.created_at.isoformat(),'source':getattr(x,'source','clicker'),'telegram_message_id':getattr(x,'telegram_message_id',None),'telegram_chat_id':getattr(x,'telegram_chat_id',None),'telegram_main_message_id':getattr(x,'telegram_main_message_id',None),'reply_to_id':getattr(x,'reply_to_id',None),'reply_to_user_id':getattr(x,'reply_to_user_id',None),'reply_to_name':getattr(x,'reply_to_name',None),'attachment_url':getattr(x,'attachment_url',None),'name':(a.display_name if a else None) or (p.name if p else getattr(x,'author_name',None)) or f'User {x.user_id}','username':(a.username if a else None) or (p.username if p else getattr(x,'author_username',None) or ''),'tag':(a.game_tag if a else None) or (p.game_tag if p else ''),'bot_role':p.role.value if p and getattr(p,'role',None) else 'pending','is_admin':admin,'is_super_admin':is_super_admin(db,x.user_id),'is_moderator':admin and not is_super_admin(db,x.user_id)})
        return j({'messages':out})
    finally:db.close()
async def chat_post(req):
    """Store a Clicker-only chat message.

    Messages written inside Clicker are intentionally NOT forwarded to
    Telegram. Telegram -> Clicker mirroring is reserved for replies made
    by users inside the configured Telegram topic.
    """
    uid,u=auth(req);d=await req.json();textv=str(d.get('text','')).strip();attachment=str(d.get('attachment_url') or '').strip()[:500]
    if not textv and not attachment:return j({'error':'Пустое сообщение'},400)
    db_check=SessionLocal()
    try:
        if attachment and not is_admin(db_check,uid):return j({'error':'Голосовые сообщения в чате доступны только администраторам'},403)
    finally:db_check.close()
    reply_id=int(d.get('reply_to_message_id') or 0) or None
    reply_user_id=int(d.get('reply_to_user_id') or 0) or None
    reply_name=str(d.get('reply_to_name') or '').strip()[:255]
    db=SessionLocal()
    try:
        ban=banned_error(account(db,uid,u))
        if ban:return ban
        cutoff=datetime.utcnow()-timedelta(seconds=10)
        recent=db.query(ClickerChatMessage).filter(ClickerChatMessage.user_id==uid,ClickerChatMessage.created_at>=cutoff).count()
        if recent>=5:return j({'error':'Слишком много сообщений. Подождите немного.'},429)
        reply_target=db.query(ClickerChatMessage).filter_by(id=reply_id).first() if reply_id else None
        if reply_target:
            reply_user_id=reply_target.user_id
            reply_name=reply_target.author_name or reply_name
        msg=ClickerChatMessage(
            user_id=uid,
            text=(textv[:1000] if textv else '🎤 Голосовое сообщение'),
            source='clicker',
            author_name=str(u.get('first_name') or u.get('username') or f'User {uid}'),
            author_username=str(u.get('username') or ''),
            reply_to_id=reply_id,
            reply_to_user_id=reply_user_id,
            reply_to_name=reply_name or None,
            attachment_url=attachment or None
        )
        db.add(msg)
        db.commit()
        return await chat_get(req)
    finally:
        db.close()

async def chat_delete(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'chat'): return j({'error':'Forbidden'},403)
        x=db.query(ClickerChatMessage).filter_by(id=int(d.get('id') or 0)).first()
        if not x:return j({'error':'Сообщение не найдено'},404)
        db.delete(x);log_action(db,uid,'chat_delete',detail=str(x.id));db.commit();return j({'ok':True})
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
        if not v:v=ClickerVIP(user_id=uid);db.add(v)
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
AVATAR_CACHE_SECONDS=24*60*60  # раз в сутки на пользователя достаточно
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
            return web.FileResponse(cache_path,headers={'Cache-Control':'public, max-age=3600'})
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
        return web.FileResponse(cache_path,headers={'Cache-Control':'public, max-age=3600'})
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
        return j({'players':db.query(ClickerAccount).count(),'e_total':total_e,'cash_total':int(db.query(func.coalesce(func.sum(ClickerAccount.e_cash),0)).scalar() or 0),'clicks_today':db.query(ClickerTap).filter(ClickerTap.created_at>=today).count(),'events':db.query(ClickerEvent).filter_by(active=True).count(),'tours':db.query(ClickerTour).filter_by(active=True,status='open').count(),'gifts':db.query(ClickerGiftPurchase).count(),'transfers':db.query(ClickerTransfer).count(),'messages':db.query(ClickerChatMessage).count(),'chart':days,'recent_payments':payments})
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
        db.commit();return j({'ok':True})
    finally:db.close()
async def admin_games(req):
    uid,_=admin_guard(req);db=SessionLocal()
    try:
        if not has_perm(db,uid,'settings'): return j({'error':'Forbidden'},403)
        cfg=_mafia_config(db)
        games=cfg.get('games') or {}
        # Keep only games represented in the product UI; future games can be enabled
        # later without changing the admin screen.
        defaults={
            'mafia': {'title':'Mafia','enabled':cfg['enabled'],'min_players':cfg['min_players'],'max_players':cfg['max_players'],'orientation':cfg.get('orientation','auto'),'timings':cfg.get('timings',{})},
            'durak': {'title':'Дурак','enabled':bool(games.get('durak',{}).get('enabled',False)),'min_players':2,'max_players':6},
            'chess': {'title':'Шахматы','enabled':bool(games.get('chess',{}).get('enabled',False)),'min_players':2,'max_players':2},
        }
        return j({'games':defaults,'games_button_visible':bool(cfg.get('games_button_visible',True)),'shop_categories':cfg['shop_categories'],'items':[dict(x) for x in MAFIA_ITEMS if x['category']!='titles'],'titles':MAFIA_TITLE_DEFS})
    finally:db.close()

async def admin_games_save(req):
    uid,_=admin_guard(req);db=SessionLocal()
    try:
        if not has_perm(db,uid,'settings'): return j({'error':'Forbidden'},403)
        d=await req.json()
        games=d.get('games') or {}
        mafia=games.get('mafia') or {}
        minp=max(6,min(10,int(mafia.get('min_players',6) or 6)))
        maxp=max(minp,min(10,int(mafia.get('max_players',10) or 10)))
        orientation=str(mafia.get('orientation','auto') or 'auto').lower()
        if orientation not in ('auto','portrait','landscape'): orientation='auto'
        cats={}
        for key in MAFIA_SHOP_DEFAULTS:
            raw=(d.get('shop_categories') or {}).get(key) or {}
            cats[key]={'title':MAFIA_SHOP_DEFAULTS[key]['title'],'enabled':bool(raw.get('enabled',True))}
        prices={}
        shop_keys={i['key'] for i in MAFIA_ITEMS if i['category']!='titles'}
        for x in d.get('items') or []:
            key=str(x.get('key') or '')
            if key in shop_keys:
                prices[key]=max(1,int(x.get('price') or 1))
        # Preserve non-Mafia game switches for future games.
        games_cfg={}
        for key,raw in games.items():
            games_cfg[key]={'enabled':bool((raw or {}).get('enabled',False))}
            if key=='mafia':
                games_cfg[key].update({'min_players':minp,'max_players':maxp,'orientation':orientation,'timings':{
                    'role_reveal':max(3,min(20,int((mafia.get('timings') or {}).get('role_reveal',8) or 8))),
                    'night':max(15,min(180,int((mafia.get('timings') or {}).get('night',45) or 45))),
                    'discussion':max(15,min(300,int((mafia.get('timings') or {}).get('discussion',60) or 60))),
                    'vote':max(10,min(180,int((mafia.get('timings') or {}).get('vote',30) or 30))),
                }})
        cfg={'games':games_cfg,'games_button_visible':bool(d.get('games_button_visible',True)),'shop_categories':cats,'prices':prices}
        row=db.query(ClickerSetting).filter_by(key='mafia_config').first()
        val=json.dumps(cfg,ensure_ascii=False,separators=(',',':'))
        if not row: db.add(ClickerSetting(key='mafia_config',value=val))
        else: row.value=val
        db.commit()
        return j({'ok':True})
    finally:db.close()

async def admin_assistant_settings(req):
    """Настройки Android-ассистента: только ID группы и адрес нового сервера."""
    uid,_=admin_guard(req);db=SessionLocal()
    try:
        if not has_perm(db,uid,'settings'):return j({'error':'Forbidden'},403)
        row=db.query(ClickerSetting).filter_by(key='assistant_group_id').first()
        row2=db.query(ClickerSetting).filter_by(key='assistant_new_api_url').first()
        return j({'group_id':row.value if row else '','new_api_url':row2.value if row2 else ''})
    finally:db.close()
async def admin_assistant_settings_save(req):
    uid,_=admin_guard(req);d=await req.json();db=SessionLocal()
    try:
        if not has_perm(db,uid,'settings'):return j({'error':'Forbidden'},403)
        gid=str(d.get('group_id','')).strip()
        row=db.query(ClickerSetting).filter_by(key='assistant_group_id').first()
        if not row:db.add(ClickerSetting(key='assistant_group_id',value=gid))
        else:row.value=gid
        new_url=str(d.get('new_api_url','')).strip().rstrip('/')
        row2=db.query(ClickerSetting).filter_by(key='assistant_new_api_url').first()
        if not row2:db.add(ClickerSetting(key='assistant_new_api_url',value=new_url))
        else:row2.value=new_url
        db.commit();return j({'ok':True})
    finally:db.close()
async def assistant_config(req):
    """Конфигурация Android-ассистента."""
    uid,_=auth(req);db=SessionLocal()
    try:
        row=db.query(ClickerSetting).filter_by(key='assistant_group_id').first()
        row2=db.query(ClickerSetting).filter_by(key='assistant_new_api_url').first()
        return j({'group_id':row.value if row else '','new_api_url':row2.value if row2 else '', 'is_super_admin':is_super_admin(db,uid), 'is_admin':is_admin(db,uid)})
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

# ========================= SCM PARTY MAFIA =========================
class MafiaRoom(Base):
    __tablename__='scm_mafia_rooms'
    id=Column(Integer, primary_key=True)
    code=Column(String(12), unique=True, nullable=False, index=True)
    name=Column(String(80), nullable=False)
    host_id=Column(Integer, nullable=False, index=True)
    status=Column(String(20), default='lobby', index=True)
    phase=Column(String(20), default='lobby')
    phase_ends_at=Column(DateTime, nullable=True)
    state_json=Column(Text, default='{}')
    winner=Column(String(30), default='')
    winner_title=Column(String(120), default='')
    winner_text=Column(String(255), default='')
    created_at=Column(DateTime, default=datetime.utcnow, index=True)
    updated_at=Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

class MafiaPurchase(Base):
    __tablename__='scm_mafia_purchases'
    id=Column(Integer, primary_key=True)
    user_id=Column(Integer, nullable=False, index=True)
    item_key=Column(String(60), nullable=False, index=True)
    currency=Column(String(20), nullable=False)
    price=Column(Integer, nullable=False)
    created_at=Column(DateTime, default=datetime.utcnow)

class MafiaStats(Base):
    __tablename__='scm_mafia_stats'
    id=Column(Integer, primary_key=True)
    user_id=Column(Integer, unique=True, nullable=False, index=True)
    games=Column(Integer, default=0)
    wins=Column(Integer, default=0)
    mafia_games=Column(Integer, default=0)
    mafia_wins=Column(Integer, default=0)
    don_games=Column(Integer, default=0)
    don_wins=Column(Integer, default=0)
    doctor_games=Column(Integer, default=0)
    doctor_wins=Column(Integer, default=0)
    commissar_games=Column(Integer, default=0)
    commissar_wins=Column(Integer, default=0)
    maniac_games=Column(Integer, default=0)
    maniac_wins=Column(Integer, default=0)
    civilian_games=Column(Integer, default=0)
    civilian_wins=Column(Integer, default=0)
    kills=Column(Integer, default=0)
    saves=Column(Integer, default=0)
    checks=Column(Integer, default=0)
    votes=Column(Integer, default=0)
    created_at=Column(DateTime, default=datetime.utcnow)
    updated_at=Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

# Титулы НЕ продаются. Они выдаются автоматически только за реальные
# результаты партий Mafia. Порог — количество завершённых партий/побед.
MAFIA_TITLE_DEFS = [
    # Мафия — партии за роль + отдельный титул за победы за мафию.
    {'key':'mafia_10','group':'Титулы мафии','name':'Новичок Тени','icon':'🎩','stat':'mafia_games','target':10},
    {'key':'mafia_50','group':'Титулы мафии','name':'Правая Рука','icon':'🔪','stat':'mafia_games','target':50},
    {'key':'mafia_100','group':'Титулы мафии','name':'Криминал','icon':'🕴️','stat':'mafia_games','target':100},
    {'key':'mafia_200','group':'Титулы мафии','name':'Опасный','icon':'💥','stat':'mafia_games','target':200},
    {'key':'mafia_500','group':'Титулы мафии','name':'Легенда Мафии','icon':'🔥','stat':'mafia_games','target':500},
    {'key':'mafia_1000','group':'Титулы мафии','name':'Крёстный Отец','icon':'👑','stat':'mafia_games','target':1000},
    {'key':'mafia_wins_100','group':'Титулы мафии','name':'Властелин Ночи','icon':'👑','stat':'mafia_team_wins','target':100},

    # Комиссар — партии за роль + отдельный титул за победы за комиссара.
    {'key':'commissar_10','group':'Титулы комиссара','name':'Сыщик','icon':'🛡️','stat':'commissar_games','target':10},
    {'key':'commissar_30','group':'Титулы комиссара','name':'Следователь','icon':'🔎','stat':'commissar_games','target':30},
    {'key':'commissar_75','group':'Титулы комиссара','name':'Око закона','icon':'👁️','stat':'commissar_games','target':75},
    {'key':'commissar_150','group':'Титулы комиссара','name':'Охотник','icon':'🎯','stat':'commissar_games','target':150},
    {'key':'commissar_300','group':'Титулы комиссара','name':'Гроза Мафии','icon':'⚡','stat':'commissar_games','target':300},
    {'key':'commissar_500','group':'Титулы комиссара','name':'Легендарный Комиссар','icon':'🏆','stat':'commissar_games','target':500},
    {'key':'commissar_wins_100','group':'Титулы комиссара','name':'Непогрешимый','icon':'👑','stat':'commissar_wins','target':100},

    # Доктор — партии за роль + 100 спасённых игроков.
    {'key':'doctor_10','group':'Титулы доктора','name':'Интерн','icon':'➕','stat':'doctor_games','target':10},
    {'key':'doctor_30','group':'Титулы доктора','name':'Целитель','icon':'💚','stat':'doctor_games','target':30},
    {'key':'doctor_75','group':'Титулы доктора','name':'Спасатель','icon':'🩺','stat':'doctor_games','target':75},
    {'key':'doctor_150','group':'Титулы доктора','name':'Ангел','icon':'🪽','stat':'doctor_games','target':150},
    {'key':'doctor_300','group':'Титулы доктора','name':'Хранитель жизни','icon':'🛡️','stat':'doctor_games','target':300},
    {'key':'doctor_500','group':'Титулы доктора','name':'Луч надежды','icon':'🌟','stat':'doctor_games','target':500},
    {'key':'doctor_saves_100','group':'Титулы доктора','name':'Святой','icon':'✝️','stat':'saves','target':100},

    # Мирный житель — партии за роль + 500 побед за мирных.
    {'key':'civilian_10','group':'Титулы мирного жителя','name':'Горожанин','icon':'🏙️','stat':'civilian_games','target':10},
    {'key':'civilian_30','group':'Титулы мирного жителя','name':'Активный','icon':'👤','stat':'civilian_games','target':30},
    {'key':'civilian_75','group':'Титулы мирного жителя','name':'Наблюдатель','icon':'👁️','stat':'civilian_games','target':75},
    {'key':'civilian_150','group':'Титулы мирного жителя','name':'Голос города','icon':'🗣️','stat':'civilian_games','target':150},
    {'key':'civilian_300','group':'Титулы мирного жителя','name':'Сердце команды','icon':'❤️','stat':'civilian_games','target':300},
    {'key':'civilian_500','group':'Титулы мирного жителя','name':'Мудрый','icon':'📖','stat':'civilian_games','target':500},
    {'key':'civilian_wins_500','group':'Титулы мирного жителя','name':'Легендарный Мирный','icon':'🕊️','stat':'civilian_wins','target':500},

    # Маньяк — партии за роль + 100 побед за маньяка.
    {'key':'maniac_10','group':'Титулы маньяка','name':'Тихий','icon':'🔪','stat':'maniac_games','target':10},
    {'key':'maniac_30','group':'Титулы маньяка','name':'Незаметный','icon':'🎭','stat':'maniac_games','target':30},
    {'key':'maniac_75','group':'Титулы маньяка','name':'Охотник','icon':'🎯','stat':'maniac_games','target':75},
    {'key':'maniac_150','group':'Титулы маньяка','name':'Кровавый','icon':'🩸','stat':'maniac_games','target':150},
    {'key':'maniac_300','group':'Титулы маньяка','name':'Безумец','icon':'☠️','stat':'maniac_games','target':300},
    {'key':'maniac_500','group':'Титулы маньяка','name':'Ночной кошмар','icon':'💀','stat':'maniac_games','target':500},
    {'key':'maniac_wins_100','group':'Титулы маньяка','name':'Один против всех','icon':'☠️','stat':'maniac_wins','target':100},

    # Общие титулы — только за завершённые партии и победы.
    {'key':'common_first','group':'Дополнительные титулы','name':'Первый шаг','icon':'🥉','stat':'games','target':1},
    {'key':'common_regular','group':'Дополнительные титулы','name':'Постоянный игрок','icon':'🎮','stat':'games','target':50},
    {'key':'common_lover','group':'Дополнительные титулы','name':'Любитель Mafia','icon':'🔥','stat':'games','target':100},
    {'key':'common_winner','group':'Дополнительные титулы','name':'Победитель','icon':'🏆','stat':'wins','target':50},
    {'key':'common_strategist','group':'Дополнительные титулы','name':'Стратег','icon':'♟️','stat':'wins','target':100},
    {'key':'common_master','group':'Дополнительные титулы','name':'Мастер игры','icon':'👑','stat':'wins','target':300},
    {'key':'common_living_legend','group':'Дополнительные титулы','name':'Живая легенда','icon':'💎','stat':'games_and_wins','target':1000,'secondary_target':300},
]


MAFIA_SHOP_DEFAULTS = {
    'frames': {'title':'Рамки профиля','enabled':True},
    'voice': {'title':'Эффекты голоса','enabled':True},
    'rooms': {'title':'Оформление игровой комнаты','enabled':True},
}
MAFIA_ITEMS=[
    # Рамки профиля
    {'key':'frame_red_moon','category':'frames','name':'Красная Луна','icon':'🌙','description':'Кинематографичная рамка профиля.','price':250,'premium':False,'image':'assets/mafia/shop/frames_red_moon.jpg'},
    {'key':'frame_royal','category':'frames','name':'Королевская','icon':'👑','description':'Королевская рамка профиля.','price':500,'premium':False,'image':'assets/mafia/shop/frames_royal.jpg'},
    {'key':'frame_neon','category':'frames','name':'Неон','icon':'💜','description':'Неоновая рамка профиля.','price':500,'premium':False,'image':'assets/mafia/shop/frames_neon.jpg'},
    {'key':'frame_ice_dragon','category':'frames','name':'Ледяной Дракон','icon':'🐉','description':'Рамка с ледяным драконом.','price':750,'premium':False,'image':'assets/mafia/shop/frames_ice_dragon.jpg'},
    {'key':'frame_forest','category':'frames','name':'Лесной','icon':'🍃','description':'Рамка в стиле леса.','price':750,'premium':False,'image':'assets/mafia/shop/frames_forest.jpg'},
    {'key':'frame_dark','category':'frames','name':'Темный','icon':'🖤','description':'Темная рамка профиля.','price':1000,'premium':False,'image':'assets/mafia/shop/frames_dark.jpg'},
    {'key':'frame_angelic','category':'frames','name':'Ангельская','icon':'😇','description':'Светлая ангельская рамка.','price':1000,'premium':False,'image':'assets/mafia/shop/frames_angelic.jpg'},
    {'key':'frame_fire_dragon','category':'frames','name':'Огненный Дракон','icon':'🔥','description':'Рамка с огненным драконом.','price':1200,'premium':False,'image':'assets/mafia/shop/frames_fire_dragon.jpg'},
    # Эффекты голоса
    {'key':'voice_red','category':'voice','name':'Красный голос','icon':'🩸','description':'Особая анимация твоего голоса.','price':750,'premium':False,'image':'assets/mafia/shop/voice_red_voice.jpg'},
    {'key':'voice_neon','category':'voice','name':'Неоновый голос','icon':'💜','description':'Неоновый эффект голоса.','price':750,'premium':False,'image':'assets/mafia/shop/voice_neon_voice.jpg'},
    {'key':'voice_bass','category':'voice','name':'Глубокий бас','icon':'🔊','description':'Глубокий басовый эффект.','price':1000,'premium':False,'image':'assets/mafia/shop/voice_deep_bass.jpg'},
    {'key':'voice_robot_blue','category':'voice','name':'Робот','icon':'🤖','description':'Роботизированный голос.','price':1000,'premium':False,'image':'assets/mafia/shop/voice_robot_1.jpg'},
    {'key':'voice_robot_white','category':'voice','name':'Робот','icon':'🤖','description':'Холодный роботизированный голос.','price':1000,'premium':False,'image':'assets/mafia/shop/voice_robot_2.jpg'},
    {'key':'voice_echo','category':'voice','name':'Эхо','icon':'〰️','description':'Эхо в голосовых сообщениях.','price':1200,'premium':False,'image':'assets/mafia/shop/voice_echo.jpg'},
    {'key':'voice_demonic','category':'voice','name':'Демонический','icon':'👹','description':'Демонический эффект голоса.','price':1500,'premium':False,'image':'assets/mafia/shop/voice_demonic.jpg'},
    {'key':'voice_angelic','category':'voice','name':'Ангельский','icon':'😇','description':'Ангельский эффект голоса.','price':1500,'premium':False,'image':'assets/mafia/shop/voice_angelic_voice.jpg'},
    {'key':'voice_radio','category':'voice','name':'Радио','icon':'📻','description':'Эффект радиосвязи.','price':2000,'premium':False,'image':'assets/mafia/shop/voice_radio.jpg'},
    # Оформление игровой комнаты — все 10 игровых тем
    {'key':'room_classic','category':'rooms','name':'Классика','icon':'🕯️','description':'Легендарная атмосфера мафии.','price':500,'premium':False,'image':'assets/mafia/shop/rooms_classic.jpg'},
    {'key':'room_library','category':'rooms','name':'Библиотека','icon':'📚','description':'Интеллект, стратегия и спокойствие.','price':500,'premium':False,'image':'assets/mafia/shop/rooms_library.jpg'},
    {'key':'room_casino','category':'rooms','name':'Казино','icon':'🎰','description':'Риск, азарт и большие ставки.','price':500,'premium':False,'image':'assets/mafia/shop/rooms_casino.jpg'},
    {'key':'room_bar','category':'rooms','name':'Бар','icon':'🍸','description':'Тёмные истории и опасные разговоры.','price':500,'premium':False,'image':'assets/mafia/shop/rooms_bar.jpg'},
    {'key':'room_yacht','category':'rooms','name':'Яхта','icon':'🛥️','description':'Роскошь, море и большие игры.','price':700,'premium':False,'image':'assets/mafia/shop/rooms_yacht.jpg'},
    {'key':'room_detective','category':'rooms','name':'Детектив','icon':'🕵️','description':'Улики, расследования и право где-то рядом.','price':700,'premium':False,'image':'assets/mafia/shop/rooms_detective.jpg'},
    {'key':'room_shadow_city','category':'rooms','name':'Теневой город','icon':'🌃','description':'Город, где каждый что-то скрывает.','price':700,'premium':False,'image':'assets/mafia/shop/rooms_shadow_city.jpg'},
    {'key':'room_vintage','category':'rooms','name':'Винтаж','icon':'🥃','description':'Элегантность прошлого и тайны настоящего.','price':700,'premium':False,'image':'assets/mafia/shop/rooms_vintage.jpg'},
    {'key':'room_asia','category':'rooms','name':'Азия','icon':'🏮','description':'Гармония и обман. Восток — дело тонкое.','price':700,'premium':False,'image':'assets/mafia/shop/rooms_asia.jpg'},
    {'key':'room_future','category':'rooms','name':'Будущее','icon':'🔵','description':'Новые технологии. Старые правила.','price':1000,'premium':False,'image':'assets/mafia/shop/rooms_future.jpg'},
]

def _mafia_config(db):
    raw=db.query(ClickerSetting).filter_by(key='mafia_config').first()
    cfg={}
    if raw:
        try: cfg=json.loads(raw.value or '{}')
        except Exception: cfg={}
    cats=dict(MAFIA_SHOP_DEFAULTS)
    for k,v in (cfg.get('shop_categories') or {}).items():
        if k in cats:
            cats[k].update({'title':str(v.get('title') or cats[k]['title']),'enabled':bool(v.get('enabled',cats[k]['enabled']))})
    prices=cfg.get('prices') or {}
    for item in MAFIA_ITEMS:
        if item['key'] in prices:
            try: item['price']=max(1,int(prices[item['key']]))
            except Exception: pass
    games=cfg.get('games') or {}
    mafia_game=games.get('mafia') or {}
    enabled=bool(mafia_game.get('enabled',True))
    min_players=max(6,min(10,int(mafia_game.get('min_players',6) or 6)))
    max_players=max(min_players,min(10,int(mafia_game.get('max_players',10) or 10)))
    orientation=str(mafia_game.get('orientation','auto') or 'auto').lower()
    if orientation not in ('auto','portrait','landscape'): orientation='auto'
    raw_timings=mafia_game.get('timings') or {}
    def _timing(key, default, minimum, maximum):
        try: return max(minimum, min(maximum, int(raw_timings.get(key, default))))
        except Exception: return default
    timings={
        'role_reveal':_timing('role_reveal',8,3,20),
        'night':_timing('night',45,15,180),
        'discussion':_timing('discussion',60,15,300),
        'vote':_timing('vote',30,10,180),
        'vote_result':_timing('vote_result',5,2,20),
    }
    return {'enabled':enabled,'min_players':min_players,'max_players':max_players,'shop_categories':cats,'games':games,'orientation':orientation,'timings':timings,'games_button_visible':bool(cfg.get('games_button_visible',True))}

def _mafia_items(db):
    cfg=_mafia_config(db); out=[]
    for item in MAFIA_ITEMS:
        # Титулы больше не являются товарами магазина — они выдаются за игру.
        if item['category']=='titles':
            continue
        if cfg['shop_categories'].get(item['category'],{}).get('enabled',True):
            out.append(dict(item, price=int(item['price'])))
    return out

def _mafia_room_items(db):
    # Скрытие категории в магазине влияет только на отображение.
    # Уже купленную тему игрок не теряет и может применять её в новой комнате.
    _mafia_config(db)
    return [x for x in MAFIA_ITEMS if x.get('category') == 'rooms']

def _mafia_room_theme(db, uid, key):
    key=str(key or '').strip()
    if not key:
        return None
    item=next((x for x in _mafia_room_items(db) if x.get('key')==key),None)
    if not item:
        return None
    owned=db.query(MafiaPurchase).filter_by(user_id=int(uid),item_key=key).first() is not None
    if not owned:
        return None
    return item

def _mafia_code(db):
    for _ in range(30):
        code=''.join(str(uuid.uuid4().int)[-1] for _ in range(6))
        if not db.query(MafiaRoom).filter_by(code=code).first(): return code
    return uuid.uuid4().hex[:6].upper()

def _mafia_auth(req, db):
    uid,u=auth(req)
    a=db.query(ClickerAccount).filter_by(user_id=uid).first()
    if not a:return None,None,j({'error':'Сначала откройте SCM Clicker и создайте аккаунт'},403)
    if getattr(a,'banned',False):return None,None,j({'error':'Ваш аккаунт заблокирован'},403)
    return uid,u,None

def _mafia_name(db,uid):
    a=db.query(ClickerAccount).filter_by(user_id=uid).first()
    return (a.display_name if a and a.display_name else f'Игрок {uid}')[:40]

def _mafia_roles(n):
    # Сбалансированные составы: на 6 игроках не даём маньяку слишком быстро
    # перевесить игру. Маньяк появляется с 7 игроков.
    if n<6:return []
    if n==6: roles=['don','mafia','commissar','doctor','civilian','civilian']
    elif n==7: roles=['don','mafia','commissar','doctor','maniac','civilian','civilian']
    elif n<=9: roles=['don','mafia','mafia','commissar','doctor','maniac']+['civilian']*max(0,n-6)
    elif n<=11: roles=['don','mafia','mafia','commissar','doctor','maniac']+['civilian']*max(0,n-6)
    else: roles=['don','mafia','mafia','mafia','commissar','doctor','maniac']+['civilian']*max(0,n-7)
    import random;random.shuffle(roles)
    return roles[:n]

# Presence / disconnect handling for live Mafia. A human player is considered
# connected while the client refreshes state/heartbeat. After the grace period
# the same player remains in the room and keeps the same role, but the bot takes
# over temporarily. When the human returns, control is restored automatically.
MAFIA_PRESENCE_TIMEOUT_SEC = 120
MAFIA_PRESENCE_CHECK_SEC = 5

def _mafia_touch_player(s, uid, now=None):
    now=float(now or time.time())
    p=_mafia_player(s,uid)
    if not p or p.get('bot'):
        return p
    was_bot=bool(p.get('bot_active'))
    p['last_seen']=now
    p['disconnected_at']=None
    p['bot_active']=False
    if was_bot:
        s.setdefault('chat',[]).append({'user_id':0,'name':'Система','text':f"{p.get('name','Игрок')} вернулся в игру — управление персонажем восстановлено.",'ts':int(now),'system':True})
        s['chat']=s['chat'][-80:]
    return p

def _mafia_update_presence(s, now=None):
    now=float(now or time.time())
    humans=[p for p in s.get('players',[]) if not p.get('bot')]
    stale=[]
    for p in humans:
        last=float(p.get('last_seen') or 0)
        if not last:
            # Old rooms get a grace period from the first server-side check.
            p['last_seen']=now
            continue
        if now-last >= MAFIA_PRESENCE_TIMEOUT_SEC:
            if not p.get('bot_active'):
                p['bot_active']=True
                p['disconnected_at']=now
                s.setdefault('chat',[]).append({'user_id':0,'name':'Система','text':f"{p.get('name','Игрок')} временно не отвечает. Бот продолжает игру за его персонажа.",'ts':int(now),'system':True})
                s['chat']=s['chat'][-80:]
            stale.append(p)
        elif p.get('bot_active'):
            # A watchdog/state call can observe a player again even before the
            # explicit touch endpoint runs; restore control immediately.
            p['bot_active']=False
            p['disconnected_at']=None
    return humans, stale

async def mafia_presence_watchdog():
    """Keep Mafia progressing even when nobody is actively polling the UI.
    Also replaces stale human players with a temporary role-preserving bot and
    ends a running room after all real humans have been gone for the grace period."""
    while True:
        db=SessionLocal()
        try:
            rooms=db.query(MafiaRoom).filter_by(status='running').all()
            changed=False
            now=time.time()
            for room in rooms:
                s=_mafia_load(room)
                humans, stale=_mafia_update_presence(s, now)
                # Once every real participant is stale, there is nobody to
                # return to the party. Stop the match rather than running a
                # bot-only game forever.
                if humans and len(stale)==len(humans):
                    _mafia_finish(room,s,('city','ИГРА ОКОНЧЕНА','Все реальные игроки вышли из игры.'))
                else:
                    _mafia_advance(room,s)
                _mafia_sync_reward(db,room,s)
                _mafia_save(room,s)
                changed=True
            if changed: db.commit()
        except Exception:
            db.rollback()
            log.exception('Mafia presence watchdog failed')
        finally:
            db.close()
        await asyncio.sleep(MAFIA_PRESENCE_CHECK_SEC)

def _mafia_load(room):
    try:s=json.loads(room.state_json or '{}')
    except:s={}
    s.setdefault('players',[]);s.setdefault('chat',[]);s.setdefault('actions',{});s.setdefault('votes',{})
    s.setdefault('stats_events',{})
    return s

def _mafia_save(room,s):
    room.state_json=json.dumps(s,ensure_ascii=False,separators=(',',':'))

def _mafia_player(s,uid):
    return next((p for p in s.get('players',[]) if int(p.get('user_id'))==int(uid)),None)

def _mafia_public(room,s,uid):
    me=_mafia_player(s,uid) or {}
    players=[]
    for p in s.get('players',[]):
        row={'user_id':p['user_id'],'name':p['name'],'alive':bool(p.get('alive',True)),'host':bool(p.get('host')),'bot':bool(p.get('bot') or p.get('bot_active')), 'bot_temporary':bool(p.get('bot_active'))}
        if int(p['user_id'])==int(uid): row['role']=p.get('role')
        players.append(row)
    vote_counts={}
    if room.phase=='day_vote':
        from collections import Counter
        vote_counts={str(k):v for k,v in Counter(int(x) for x in s.get('votes',{}).values() if x).items()}
    my_check=me.get('last_check') if me.get('last_check') else None
    if room.phase!='night' and room.phase!='day':
        my_check=None
    public={'id':room.id,'code':room.code,'name':room.name,'host_id':room.host_id,'status':room.status,'phase':room.phase,'phase_ends_at':(room.phase_ends_at.isoformat()+'Z') if room.phase_ends_at else None,'phase_remaining':max(0,int((room.phase_ends_at-datetime.utcnow()).total_seconds()+0.999)) if room.phase_ends_at else 0,'max_players':min(10,int(s.get('max_players',10))),'theme_key':s.get('theme_key') or 'default','theme_name':s.get('theme_name') or 'Стандарт','players':players,'chat':s.get('chat',[])[-80:],'winner':room.winner,'winner_title':room.winner_title,'winner_text':room.winner_text,'last_night_dead':[int(x) for x in (s.get('last_night_dead') or [])],'last_exiled':s.get('last_exiled'),'votes_cast':len(s.get('votes',{})),'alive_count':sum(1 for p in players if p['alive']),'vote_counts':vote_counts,'vote_result':s.get('vote_result') or {},'selected_vote_target':s.get('votes',{}).get(str(uid)),'phase_hint':s.get('phase_hint','')}
    return public, {'user_id':uid,'name':(me.get('name') or f'Игрок {uid}'),'alive':bool(me.get('alive',True)),'host':bool(me.get('host')),'role':me.get('role'),'can_act':bool(me.get('alive') and room.phase=='night' and me.get('role') in ('mafia','don','commissar','doctor','maniac')),'voted':str(uid) in s.get('votes',{}),'last_check':my_check,'bot_active':bool(me.get('bot_active')),'last_seen':me.get('last_seen')}

def _mafia_bot_players(s):
    return [p for p in s.get('players',[]) if p.get('bot') or p.get('bot_active')]

def _mafia_bot_target(s, bot, role):
    alive=[p for p in s.get('players',[]) if p.get('alive') and int(p.get('user_id',0))!=int(bot.get('user_id',0))]
    if not alive:return None
    role=role or bot.get('role')
    # Боты знают роли в своей логике, но выбирают цели с небольшим элементом случайности.
    if role in ('mafia','don'):
        pool=[p for p in alive if p.get('role') not in ('mafia','don')]
    elif role=='doctor':
        pool=[p for p in alive if p.get('role') in ('mafia','don') or p.get('role') in ('doctor','commissar','civilian')]
    elif role=='commissar':
        pool=[p for p in alive if p.get('role') not in ('commissar',)]
    elif role=='maniac':
        pool=alive
    else:
        pool=[p for p in alive if p.get('role') in ('mafia','don','maniac')] or alive
    if not pool:pool=alive
    import random
    return int(random.choice(pool).get('user_id'))

def _mafia_bot_night_actions(s):
    actions=s.setdefault('actions',{})
    for bot in _mafia_bot_players(s):
        if not bot.get('alive') or bot.get('role') not in ('mafia','don','commissar','doctor','maniac'):continue
        key=str(bot.get('user_id'))
        if key in actions:continue
        target=_mafia_bot_target(s,bot,bot.get('role'))
        if target is not None:actions[key]=target

def _mafia_bot_day_votes(s, now=None):
    now=float(now or time.time())
    votes=s.setdefault('votes',{})
    alive=[p for p in s.get('players',[]) if p.get('alive')]
    # Боты голосуют по очереди, чтобы игрок видел, как постепенно формируется решение.
    if now < float(s.get('bot_next_vote_at') or 0): return
    names={int(p['user_id']):p.get('name','Игрок') for p in alive}
    candidates_bots=[p for p in _mafia_bot_players(s) if p.get('alive') and str(p.get('user_id')) not in votes]
    if not candidates_bots:return
    bot=candidates_bots[0]
    candidates=[p for p in alive if int(p.get('user_id',0))!=int(bot.get('user_id',0))]
    if not candidates:return
    role=bot.get('role')
    if role in ('mafia','don'):
        pool=[p for p in candidates if p.get('role') not in ('mafia','don')] or candidates
    elif role=='maniac':
        pool=candidates
    else:
        pool=[p for p in candidates if p.get('role') in ('mafia','don','maniac')] or candidates
    import random
    target=random.choice(pool)
    votes[str(bot['user_id'])]=int(target.get('user_id'))
    suspicion=random.choice([
        'мне не нравится его поведение',
        'он слишком тихий',
        'он слишком активно уводит разговор в сторону',
        'его версия пока не сходится',
        'я бы проверил именно его',
    ])
    s.setdefault('chat',[]).append({'user_id':int(bot['user_id']),'name':bot.get('name','Бот'),'text':f"Я думаю, что {names.get(int(target['user_id']), 'этот игрок')} подозрителен: {suspicion}.",'ts':int(time.time()),'bot':True})
    s['chat']=s['chat'][-80:]
    s['bot_next_vote_at']=now+1.2

def _mafia_bot_discussion(s, now=None):
    now=float(now or time.time())
    if now < float(s.get('bot_next_discussion_at') or 0): return
    alive=[p for p in s.get('players',[]) if p.get('alive')]
    bots=[p for p in _mafia_bot_players(s) if p.get('alive')]
    if not bots:return
    counts=s.setdefault('bot_discussion_counts',{})
    bot=next((p for p in bots if int(counts.get(str(p['user_id']),0))<2),None)
    if not bot:return
    candidates=[p for p in alive if int(p.get('user_id',0))!=int(bot.get('user_id',0))]
    if not candidates:return
    import random
    target=random.choice(candidates)
    role=bot.get('role')
    if role in ('mafia','don'):
        texts=[
            f"Я пока присматриваюсь к {target.get('name','игрок')}. Не хочу спешить с выводами.",
            f"Мне кажется, {target.get('name','игрок')} сегодня ведёт себя странно. Надо послушать остальных.",
        ]
    else:
        texts=[
            f"Я думаю, что {target.get('name','игрок')} может быть подозрительным. Что думают остальные?",
            f"У меня пока версия на {target.get('name','игрок')}. Но готов изменить мнение после аргументов.",
        ]
    text=random.choice(texts)
    s.setdefault('chat',[]).append({'user_id':int(bot['user_id']),'name':bot.get('name','Бот'),'text':text,'ts':int(time.time()),'bot':True})
    s['chat']=s['chat'][-80:]
    counts[str(bot['user_id'])]=int(counts.get(str(bot['user_id']),0))+1
    s['bot_next_discussion_at']=now+6

def _mafia_add_bots(s, count):
    max_players=min(10,int(s.get('max_players',10)))
    free=max(0,max_players-len(s.get('players',[])))
    count=max(0,min(int(count),free))
    existing=sum(1 for p in s.get('players',[]) if p.get('bot'))
    names=['Алекс','Борис','Виктор','Гриша','Денис','Егор','Женя','Илья','Кирилл','Макс','Никита','Олег','Роман','Саша','Федор']
    for i in range(count):
        num=existing+i+1
        name=f'Бот {names[(num-1)%len(names)]}'
        bid=-100000-num
        while _mafia_player(s,bid):
            num+=1;bid=-100000-num
        s['players'].append({'user_id':bid,'name':name,'alive':True,'host':False,'bot':True})
    return count

def _mafia_win(s):
    alive=[p for p in s.get('players',[]) if p.get('alive')]
    mafia=sum(1 for p in alive if p.get('role') in ('mafia','don'))
    maniac=sum(1 for p in alive if p.get('role')=='maniac')
    others=len(alive)-mafia-maniac
    if maniac==1 and len(alive)==1:return ('maniac','МАНЬЯК ПОБЕДИЛ','Город принадлежит одному выжившему.')
    if mafia==0:return ('city','ГОРОД ПОБЕДИЛ','Мирные жители вычислили всю мафию.')
    # Строгое большинство: при равенстве сил мафия ещё НЕ победила.
    # Это не даёт партии закончиться сразу после первого ночного убийства +
    # одного дневного исключения в комнате на 6 игроков.
    if mafia>others+maniac:return ('mafia','МАФИЯ ПОБЕДИЛА','Город оказался во власти мафии.')
    return None

def _mafia_finish(room, s, win):
    room.status='finished'
    room.phase='finished'
    room.winner,room.winner_title,room.winner_text=win
    room.phase_ends_at=None

def _mafia_advance(room,s):
    now=datetime.utcnow()
    ts=time.time()
    phase=room.phase
    # Старые комнаты v32 с объединённой фазой "day" мягко переводим в новую схему.
    if phase=='day':
        phase='day_discussion';room.phase=phase
        room.phase_ends_at=now+timedelta(seconds=int((s.get('timings') or {}).get('discussion',60)))
        s['phase_started_at']=ts
        s['bot_next_discussion_at']=ts+3
        s['bot_discussion_counts']={}
        s['votes']={}
        s['phase_hint']=f"День: {int((s.get('timings') or {}).get('discussion',60))} секунд на обсуждение. Боты сначала выскажут версии, затем начнётся отдельное голосование."

    timings=s.get('timings') or {'role_reveal':8,'night':45,'discussion':60,'vote':30,'vote_result':5}
    # После выдачи роли показываем игроку полноценный экран роли, затем автоматически открываем ночь.
    if room.phase=='role_reveal':
        if now < (room.phase_ends_at or now): return
        room.phase='night';room.phase_ends_at=now+timedelta(seconds=int(timings.get('night',45)))
        s['phase_started_at']=ts;s['bot_next_actions_at']=ts+5;s['actions']={}
        s['last_night_dead']=[];s['phase_hint']='Ночь: специальные роли выбирают действия. Каждый видит только доступные ему действия.'
        return

    if room.phase=='night':
        if ts >= float(s.get('bot_next_actions_at') or 0):
            _mafia_bot_night_actions(s)
        night_actions=s.get('actions',{})
        alive=[p for p in s['players'] if p.get('alive')]
        needed={str(p['user_id']) for p in alive if p.get('role') in ('mafia','don','commissar','doctor','maniac')}
        done=set(night_actions)
        # Ночь всегда длится полное настроенное время. Даже если все боты и
        # игроки уже сделали выбор, не перескакиваем сразу в утро: игроку
        # нужен понятный таймер и время увидеть/осмыслить происходящее.
        if now < (room.phase_ends_at or now):
            return
        kills=[];heal=None
        for uid_s,target in night_actions.items():
            p=_mafia_player(s,int(uid_s))
            if not p or not p.get('alive') or not target:continue
            if p.get('role') in ('mafia','don','maniac'):kills.append((int(uid_s),p.get('role'),int(target)))
            elif p.get('role')=='doctor':
                heal=int(target);s.setdefault('stats_events',{}).setdefault(str(uid_s),{});s['stats_events'][str(uid_s)]['doctor_target']=heal
            elif p.get('role')=='commissar':
                s.setdefault('stats_events',{}).setdefault(str(uid_s),{});s['stats_events'][str(uid_s)]['checks']=int(s['stats_events'][str(uid_s)].get('checks',0))+1
        from collections import Counter
        mafia_targets=[t for _uid,r,t in kills if r in ('mafia','don')]
        target=Counter(mafia_targets).most_common(1)[0][0] if mafia_targets else None
        intended=set([target]) if target else set()
        for _uid,r,t in kills:
            if r=='maniac':intended.add(t)
        dead=[]
        if target and target!=heal:dead.append(target)
        for _uid,r,t in kills:
            if r=='maniac' and t!=heal and t not in dead:dead.append(t)
        events=s.setdefault('stats_events',{})
        if heal and heal in intended:
            for uid_s,data in events.items():
                if int((data or {}).get('doctor_target') or 0)==heal:
                    data['saves']=int(data.get('saves',0))+1;break
        for killer_uid,_role,t in kills:
            if t in dead:
                row=events.setdefault(str(killer_uid),{});row['kills']=int(row.get('kills',0))+1
        for data in events.values():data.pop('doctor_target',None)
        for t in dead:
            p=_mafia_player(s,t)
            if p:p['alive']=False
        s['last_night_dead']=dead;s['actions']={}
        win=_mafia_win(s)
        if win:
            _mafia_finish(room,s,win);return
        room.phase='day_discussion';room.phase_ends_at=now+timedelta(seconds=int((s.get('timings') or {}).get('discussion',60)))
        s['phase_started_at']=ts;s['bot_next_discussion_at']=ts+3;s['bot_discussion_counts']={};s['votes']={}
        s['phase_hint']='День: сначала обсуждение. Боты будут писать свои версии в чат. Затем откроется голосование.'
        return

    if room.phase=='day_discussion':
        _mafia_bot_discussion(s,ts)
        if now < (room.phase_ends_at or now):return
        room.phase='day_vote';room.phase_ends_at=now+timedelta(seconds=int((s.get('timings') or {}).get('vote',30)))
        s['phase_started_at']=ts;s['bot_next_vote_at']=ts+4;s['votes']={}
        s['phase_hint']='Голосование: выберите одного живого игрока. Боты голосуют по очереди после короткого обсуждения.'
        return

    if room.phase=='day_vote':
        _mafia_bot_day_votes(s,ts)
        if now < (room.phase_ends_at or now):return
        alive=[p for p in s['players'] if p.get('alive')]
        from collections import Counter
        votes=[int(v) for v in s.get('votes',{}).values() if v]
        counts=Counter(votes)
        top=counts.most_common()
        target=None;tie=False
        if top:
            best=top[0][1]
            leaders=[uid for uid,c in top if c==best]
            if len(leaders)==1:target=leaders[0]
            else:tie=True
        result={'target':target,'tie':tie,'counts':{str(k):int(v) for k,v in counts.items()}}
        if target:
            p=_mafia_player(s,target)
            if p:p['alive']=False;s['last_exiled']=target
            result['target_name']=p.get('name','Игрок') if p else 'Игрок'
            result['target_role']=p.get('role','civilian') if p else 'civilian'
            s.setdefault('chat',[]).append({'user_id':0,'name':'Система','text':f"По итогам голосования выбыл {result['target_name']}. Его роль будет раскрыта сейчас.",'ts':int(time.time()),'system':True})
        elif tie:
            s['last_exiled']=None
            s.setdefault('chat',[]).append({'user_id':0,'name':'Система','text':'Голоса разделились поровну. Никто не выбывает.','ts':int(time.time()),'system':True})
        else:
            s['last_exiled']=None
            s.setdefault('chat',[]).append({'user_id':0,'name':'Система','text':'Голосов недостаточно. Никто не выбывает.','ts':int(time.time()),'system':True})
        s['vote_result']=result;s['votes']={};s['chat']=s['chat'][-80:]
        room.phase='vote_result';room.phase_ends_at=now+timedelta(seconds=int((s.get('timings') or {}).get('vote_result',5)))
        s['phase_started_at']=ts;s['phase_hint']='Итог голосования: результат и роль выбывшего показаны ниже. Через несколько секунд начнётся новая ночь.'
        return

    if room.phase=='vote_result':
        if now < (room.phase_ends_at or now):return
        win=_mafia_win(s)
        if win:
            _mafia_finish(room,s,win);return
        room.phase='night';room.phase_ends_at=now+timedelta(seconds=int((s.get('timings') or {}).get('night',45)))
        s['phase_started_at']=ts;s['bot_next_actions_at']=ts+5;s['actions']={};s['last_night_dead']=[]
        s['phase_hint']='Ночь: каждый получает только доступные ему действия. Результат будет объявлен утром.'
        return

def _mafia_stats(db,uid):
    st=db.query(MafiaStats).filter_by(user_id=int(uid)).first()
    if not st:
        st=MafiaStats(user_id=int(uid));db.add(st);db.flush()
    return st

def _mafia_title_payload(db,uid):
    st=_mafia_stats(db,uid)
    vals={k:int(getattr(st,k,0) or 0) for k in ('games','wins','mafia_games','mafia_wins','don_games','don_wins','doctor_games','doctor_wins','commissar_games','commissar_wins','maniac_games','maniac_wins','civilian_games','civilian_wins','kills','saves','checks','votes')}
    vals['mafia_team_wins']=vals['mafia_wins']+vals['don_wins']
    titles=[]
    for t in MAFIA_TITLE_DEFS:
        stat=t['stat']
        if stat=='games_and_wins':
            games_value=vals.get('games',0)
            wins_value=vals.get('wins',0)
            value=min(games_value, wins_value)
            unlocked=games_value>=int(t['target']) and wins_value>=int(t.get('secondary_target',0))
            title=dict(t,value=value,secondary_value=wins_value,unlocked=unlocked)
        else:
            value=vals.get(stat,0)
            title=dict(t,value=value,unlocked=value>=int(t['target']))
        titles.append(title)
    unlocked=[t for t in titles if t['unlocked']]
    current=max(unlocked,key=lambda x:(int(x['target']),x['key'])) if unlocked else None
    return {'stats':vals,'titles':titles,'unlocked_count':len(unlocked),'current_title':current}

async def mafia_titles(req):
    db=SessionLocal()
    try:
        uid,u,err=_mafia_auth(req,db)
        if err:return err
        return j({'ok':True,**_mafia_title_payload(db,uid)})
    finally:db.close()

def _mafia_sync_reward(db,room,s):
    if not room.winner or s.get('rewarded'):return
    for p in s['players']:
        if p.get('bot'):continue
        if not p.get('alive') and p.get('role') not in ('mafia','don','maniac','commissar','doctor','civilian'):continue
        role=p.get('role')
        won=((room.winner=='mafia' and role in ('mafia','don')) or
             (room.winner=='city' and role not in ('mafia','don','maniac')) or
             (room.winner=='maniac' and role=='maniac'))
        reward=60 if won else 20
        if reward:core_delta(db,int(p['user_id']),reward,reason='mafia_reward')
        st=_mafia_stats(db,int(p['user_id']))
        st.games=int(st.games or 0)+1
        if won:st.wins=int(st.wins or 0)+1
        field={'mafia':'mafia_games','don':'don_games','doctor':'doctor_games','commissar':'commissar_games','maniac':'maniac_games','civilian':'civilian_games'}.get(role)
        winfield={'mafia':'mafia_wins','don':'don_wins','doctor':'doctor_wins','commissar':'commissar_wins','maniac':'maniac_wins','civilian':'civilian_wins'}.get(role)
        if field:setattr(st,field,int(getattr(st,field) or 0)+1)
        if winfield and won:setattr(st,winfield,int(getattr(st,winfield) or 0)+1)
        ev=(s.get('stats_events') or {}).get(str(p['user_id'])) or {}
        for metric in ('kills','saves','checks','votes'):
            amount=int(ev.get(metric,0) or 0)
            if amount:
                setattr(st,metric,int(getattr(st,metric) or 0)+amount)
    s['rewarded']=True

def _mafia_response(db,room,s,uid):
    _mafia_touch_player(s,uid)
    _mafia_update_presence(s)
    _mafia_advance(room,s);_mafia_sync_reward(db,room,s);_mafia_save(room,s);db.commit()
    pub,me=_mafia_public(room,s,uid);return j({'ok':True,'room':pub,'me':me,'e_balance':core_balance(db,uid)})

async def mafia_lobby(req):
    uid,u,err=None,None,None;db=SessionLocal()
    try:
        uid,u,err=_mafia_auth(req,db)
        if err:return err
        cfg=_mafia_config(db)
        if not cfg['enabled']: return j({'e_balance':core_balance(db,uid),'rooms':[],'disabled':True})
        active=db.query(MafiaRoom).filter(MafiaRoom.status.in_(['lobby','running'])).order_by(MafiaRoom.created_at.desc()).limit(30).all()
        return j({'e_balance':core_balance(db,uid),'orientation':cfg.get('orientation','auto'),'rooms':[{'id':r.id,'code':r.code,'name':r.name,'status':r.status,'players':len(_mafia_load(r).get('players',[])),'max_players':min(10,int(_mafia_load(r).get('max_players',10))),'theme_key':_mafia_load(r).get('theme_key') or 'default','theme_name':_mafia_load(r).get('theme_name') or 'Стандарт'} for r in active]})
    finally:db.close()

async def mafia_rooms(req):
    return await mafia_lobby(req)

async def mafia_create(req):
    db=SessionLocal()
    try:
        uid,u,err=_mafia_auth(req,db)
        if err:return err
        d=await req.json();cfg=_mafia_config(db)
        if not cfg['enabled']: return j({'error':'Игра временно отключена администратором'},403)
        name=str(d.get('name') or 'Красная Луна').strip()[:80]
        max_players=max(cfg['min_players'],min(cfg['max_players'],int(d.get('max_players') or cfg['min_players'])))
        theme_key=str(d.get('theme_key') or '').strip()
        theme=_mafia_room_theme(db,uid,theme_key) if theme_key else None
        if theme_key and not theme:
            return j({'error':'Эта тема игровой комнаты не куплена или отключена в магазине'},409)
        # leave any existing lobby room owned/joined by the user
        for old in db.query(MafiaRoom).filter(MafiaRoom.status=='lobby').all():
            s=_mafia_load(old)
            if any(int(p['user_id'])==uid for p in s['players']):
                return j({'error':'Вы уже находитесь в комнате','code':old.code},409)
        room=MafiaRoom(code=_mafia_code(db),name=name,host_id=uid,status='lobby',phase='lobby')
        room.state_json=json.dumps({'max_players':max_players,'theme_key':(theme.get('key') if theme else 'default'),'theme_name':(theme.get('name') if theme else 'Стандарт'),'players':[{'user_id':uid,'name':_mafia_name(db,uid),'alive':True,'host':True}],'chat':[],'actions':{},'votes':{}},ensure_ascii=False)
        db.add(room);db.commit();return _mafia_response(db,room,_mafia_load(room),uid)
    finally:db.close()

async def mafia_join(req):
    db=SessionLocal()
    try:
        uid,u,err=_mafia_auth(req,db)
        if err:return err
        d=await req.json();code=str(d.get('code') or '').strip();room=db.query(MafiaRoom).filter_by(code=code).first()
        if not room:return j({'error':'Комната не найдена'},404)
        s=_mafia_load(room);players=s['players']
        if room.status!='lobby':return j({'error':'Игра уже началась'},409)
        room_max=min(10,int(s.get('max_players',10)));
        if len(players)>=room_max:return j({'error':'Комната заполнена'},409)
        if _mafia_player(s,uid):return _mafia_response(db,room,s,uid)
        # remove user from another lobby room
        for old in db.query(MafiaRoom).filter(MafiaRoom.status=='lobby').all():
            if old.id==room.id:continue
            osx=_mafia_load(old)
            if _mafia_player(osx,uid):
                osx['players']=[p for p in osx['players'] if int(p['user_id'])!=uid];_mafia_save(old,osx)
        players.append({'user_id':uid,'name':_mafia_name(db,uid),'alive':True,'host':False});_mafia_save(room,s);db.commit();return _mafia_response(db,room,s,uid)
    finally:db.close()

async def mafia_leave(req):
    db=SessionLocal()
    try:
        uid,u,err=_mafia_auth(req,db)
        if err:return err
        rooms=db.query(MafiaRoom).filter(MafiaRoom.status.in_(['lobby','running','finished'])).all()
        for room in rooms:
            s=_mafia_load(room);p=_mafia_player(s,uid)
            if not p:continue
            if room.status=='running':return j({'error':'Нельзя выйти из текущей партии. Дождитесь окончания игры.'},409)
            s['players']=[x for x in s['players'] if int(x['user_id'])!=uid]
            if not s['players']:db.delete(room)
            else:
                if room.host_id==uid:room.host_id=int(s['players'][0]['user_id']);s['players'][0]['host']=True
                _mafia_save(room,s)
            db.commit();return j({'ok':True,'e_balance':core_balance(db,uid),'rooms':[]})
        return j({'ok':True,'e_balance':core_balance(db,uid)})
    finally:db.close()

async def mafia_bots(req):
    db=SessionLocal()
    try:
        uid,u,err=_mafia_auth(req,db)
        if err:return err
        d=await req.json()
        count=int(d.get('count') or 0)
        if count<1:return j({'error':'Укажите количество ботов'},400)
        room=None
        for r in db.query(MafiaRoom).filter_by(status='lobby').all():
            if _mafia_player(_mafia_load(r),uid):room=r;break
        if not room:return j({'error':'Сначала создайте или войдите в комнату'},404)
        if room.host_id!=uid:return j({'error':'Только создатель комнаты может добавить ботов'},403)
        s=_mafia_load(room)
        added=_mafia_add_bots(s,count)
        if not added:return j({'error':'В комнате нет свободных мест'},409)
        _mafia_save(room,s);db.commit()
        return _mafia_response(db,room,s,uid)
    except (TypeError,ValueError):
        return j({'error':'Некорректное количество ботов'},400)
    finally:db.close()

async def mafia_start(req):
    db=SessionLocal()
    try:
        uid,u,err=_mafia_auth(req,db)
        if err:return err
        room=None
        for r in db.query(MafiaRoom).filter_by(status='lobby').all():
            if _mafia_player(_mafia_load(r),uid):room=r;break
        if not room:return j({'error':'Вы не в комнате'},404)
        if room.host_id!=uid:return j({'error':'Только создатель комнаты может начать игру'},403)
        s=_mafia_load(room)
        room_max=min(10,int(s.get('max_players',10)))
        if not 6<=len(s['players'])<=room_max:return j({'error':f'Для старта нужно от 6 до {room_max} игроков'},409)
        roles=_mafia_roles(len(s['players']))
        for p,r in zip(s['players'],roles):p['role']=r;p['alive']=True;p['host']=int(p['user_id'])==uid
        cfg=_mafia_config(db);timings=dict(cfg.get('timings') or {})
        room.status='running';room.phase='role_reveal';room.phase_ends_at=datetime.utcnow()+timedelta(seconds=int(timings.get('role_reveal',8)));s['timings']=timings;s['phase_started_at']=time.time();s['bot_next_actions_at']=time.time()+5;s['phase_hint']='Ваша роль выдана. Изучите её — затем автоматически начнётся ночь.';s['actions']={};s['votes']={};s['round']=1;s['last_night_dead']=[]
        room.winner=room.winner_title=room.winner_text='';_mafia_save(room,s);db.commit();return _mafia_response(db,room,s,uid)
    finally:db.close()

async def mafia_heartbeat(req):
    db=SessionLocal()
    try:
        uid,u,err=_mafia_auth(req,db)
        if err:return err
        room=None
        for r in db.query(MafiaRoom).filter_by(status='running').all():
            s=_mafia_load(r)
            if _mafia_player(s,uid): room=r;break
        if not room:
            return j({'ok':True,'room':None})
        s=_mafia_load(room)
        p=_mafia_touch_player(s,uid)
        if p: _mafia_update_presence(s)
        _mafia_save(room,s);db.commit()
        return j({'ok':True,'room_id':room.id,'bot_active':bool(p.get('bot_active')) if p else False})
    finally: db.close()

async def mafia_state(req):
    db=SessionLocal()
    try:
        uid,u,err=_mafia_auth(req,db)
        if err:return err
        room=None
        for r in db.query(MafiaRoom).filter(MafiaRoom.status.in_(['lobby','running','finished'])).order_by(MafiaRoom.updated_at.desc()).limit(50).all():
            if _mafia_player(_mafia_load(r),uid):room=r;break
        if not room:return j({'ok':True,'e_balance':core_balance(db,uid),'room':None})
        s=_mafia_load(room);return _mafia_response(db,room,s,uid)
    finally:db.close()

async def mafia_action(req):
    db=SessionLocal()
    try:
        uid,u,err=_mafia_auth(req,db)
        if err:return err
        d=await req.json();target=int(d.get('target_id') or 0)
        room=None
        for r in db.query(MafiaRoom).filter_by(status='running').all():
            if _mafia_player(_mafia_load(r),uid):room=r;break
        if not room:return j({'error':'Активная партия не найдена'},404)
        s=_mafia_load(room);me=_mafia_player(s,uid);tp=_mafia_player(s,target)
        if room.phase!='night' or not me or not me.get('alive') or me.get('role') not in ('mafia','don','commissar','doctor','maniac'):return j({'error':'Сейчас это действие недоступно'},409)
        if not tp or not tp.get('alive') or target==uid:return j({'error':'Недопустимая цель'},409)
        if me.get('role')=='commissar':me['last_check']={'target':target,'role':tp.get('role')}
        s.setdefault('actions',{})[str(uid)]=target
        return _mafia_response(db,room,s,uid)
    finally:db.close()

async def mafia_vote(req):
    db=SessionLocal()
    try:
        uid,u,err=_mafia_auth(req,db)
        if err:return err
        d=await req.json();target=int(d.get('target_id') or 0)
        room=None
        for r in db.query(MafiaRoom).filter_by(status='running').all():
            if _mafia_player(_mafia_load(r),uid):room=r;break
        if not room:return j({'error':'Активная партия не найдена'},404)
        s=_mafia_load(room);me=_mafia_player(s,uid);tp=_mafia_player(s,target)
        if room.phase!='day_vote' or not me or not me.get('alive'):return j({'error':'Сейчас голосование недоступно'},409)
        if not tp or not tp.get('alive') or target==uid:return j({'error':'Недопустимая цель'},409)
        if str(uid) not in s.setdefault('votes',{}):
            row=s.setdefault('stats_events',{}).setdefault(str(uid),{})
            row['votes']=int(row.get('votes',0))+1
        s['votes'][str(uid)]=target
        return _mafia_response(db,room,s,uid)
    finally:db.close()

async def mafia_chat(req):
    db=SessionLocal()
    try:
        uid,u,err=_mafia_auth(req,db)
        if err:return err
        d=await req.json();textv=str(d.get('text') or '').strip()[:300];attachment=str(d.get('attachment_url') or '').strip()[:500]
        if not textv and not attachment:return j({'error':'Пустое сообщение'},400)
        if attachment and not attachment.startswith('/assets/uploads/voice/'):
            return j({'error':'Недопустимое голосовое вложение'},400)
        room=None
        for r in db.query(MafiaRoom).filter(MafiaRoom.status.in_(['lobby','running'])).all():
            if _mafia_player(_mafia_load(r),uid):room=r;break
        if not room:return j({'error':'Комната не найдена'},404)
        s=_mafia_load(room);p=_mafia_player(s,uid)
        if not p:return j({'error':'Игрок не найден'},404)
        s.setdefault('chat',[]).append({'user_id':uid,'name':p.get('name','Игрок'),'text':textv,'attachment_url':attachment,'ts':int(time.time())});s['chat']=s['chat'][-80:]
        return _mafia_response(db,room,s,uid)
    finally:db.close()

async def mafia_voice_upload(req):
    uid,u=auth(req);db=SessionLocal()
    try:
        if not db.query(ClickerAccount).filter_by(user_id=uid).first():return j({'error':'Аккаунт не найден'},403)
        room=None
        for r in db.query(MafiaRoom).filter(MafiaRoom.status.in_(['lobby','running'])).all():
            if _mafia_player(_mafia_load(r),uid):room=r;break
        if not room:return j({'error':'Вы не находитесь в комнате Mafia'},403)
    finally:db.close()
    reader=await req.multipart();field=await reader.next()
    if field is None or field.name!='file':return j({'error':'Файл не передан'},400)
    ext=os.path.splitext(field.filename or '')[1].lower() or '.webm'
    if ext not in VOICE_UPLOAD_EXT:return j({'error':'Недопустимый формат голосового сообщения'},400)
    os.makedirs(VOICE_UPLOAD_DIR,exist_ok=True);fname=f"mafia_{uuid.uuid4().hex}{ext}";fpath=os.path.join(VOICE_UPLOAD_DIR,fname)
    size=0;MAX=8*1024*1024
    with open(fpath,'wb') as f:
        while True:
            chunk=await field.read_chunk(65536)
            if not chunk:break
            size+=len(chunk)
            if size>MAX:
                f.close();os.remove(fpath);return j({'error':'Голосовое слишком длинное (максимум 8 МБ)'},400)
            f.write(chunk)
    return j({'ok':True,'url':f'/assets/uploads/voice/{fname}'})

async def mafia_shop(req):
    db=SessionLocal()
    try:
        uid,u,err=_mafia_auth(req,db)
        if err:return err
        owned={x.item_key for x in db.query(MafiaPurchase).filter_by(user_id=uid).all()}
        cfg=_mafia_config(db)
        return j({'e_balance':core_balance(db,uid),'categories':cfg['shop_categories'],'items':[dict(x,owned=x['key'] in owned) for x in _mafia_items(db)]})
    finally:db.close()

async def mafia_shop_buy(req):
    db=SessionLocal()
    try:
        uid,u,err=_mafia_auth(req,db)
        if err:return err
        d=await req.json();key=str(d.get('key') or '');item=next((x for x in _mafia_items(db) if x['key']==key),None)
        if not item:return j({'error':'Предмет не найден'},404)
        if item['premium']:
            return j({'error':'Это Premium-предмет. Его оплата будет выполнена через Telegram Stars / Premium checkout. Е-баллы здесь не списываются.','premium':True},409)
        if db.query(MafiaPurchase).filter_by(user_id=uid,item_key=key).first():return j({'error':'Этот предмет уже куплен'},409)
        bal=core_balance(db,uid)
        if bal<item['price']:return j({'error':f"Недостаточно E-баллов. Нужно {item['price']} E."},409)
        core_delta(db,uid,-item['price'],reason='mafia_shop')
        db.add(MafiaPurchase(user_id=uid,item_key=key,currency='E',price=item['price']))
        db.commit();return j({'ok':True,'message':'Предмет куплен','e_balance':core_balance(db,uid)})
    finally:db.close()


# Create additive Mafia tables after their model definitions.
Base.metadata.create_all(engine)


# Live Mafia voice: WebRTC signaling only. Audio itself never goes through the
# server; browsers exchange media directly when possible. The server only
# authenticates room members and relays SDP/ICE messages and speaking state.
MAFIA_VOICE_PEERS={}

async def mafia_voice_ws(req):
    db=SessionLocal(); room_id=0; uid=0; ws=None
    try:
        uid,u,err=_mafia_auth(req,db)
        if err:
            ws=web.WebSocketResponse();await ws.prepare(req);await ws.close(code=4401,message=b'Unauthorized');return ws
        try: room_id=int(req.query.get('room_id') or 0)
        except Exception: room_id=0
        room=db.query(MafiaRoom).filter_by(id=room_id).first()
        if not room or room.status not in ('lobby','running'):
            ws=web.WebSocketResponse();await ws.prepare(req);await ws.close(code=4404,message=b'Room not found');return ws
        s=_mafia_load(room);me=_mafia_player(s,uid)
        if not me:
            ws=web.WebSocketResponse();await ws.prepare(req);await ws.close(code=4403,message=b'Not a room member');return ws
        ws=web.WebSocketResponse(heartbeat=25,autoping=True)
        await ws.prepare(req)
        room_peers=MAFIA_VOICE_PEERS.setdefault(room_id,{})
        old=room_peers.get(uid)
        if old and old is not ws:
            try: await old.close(code=4000,message=b'Replaced')
            except Exception: pass
        peers=[{'user_id':int(k),'name':str(v.get('name') or f'Игрок {k}') } for k,v in room_peers.items() if int(k)!=int(uid)]
        room_peers[uid]={'ws':ws,'name':me.get('name') or f'Игрок {uid}'}
        await ws.send_json({'type':'peers','peers':peers})
        for pid,pdata in list(room_peers.items()):
            if int(pid)==int(uid): continue
            try: await pdata['ws'].send_json({'type':'peer_joined','user_id':int(uid),'name':me.get('name') or f'Игрок {uid}'})
            except Exception: pass
        async for msg in ws:
            if msg.type==web.WSMsgType.TEXT:
                try:m=json.loads(msg.data)
                except Exception:continue
                typ=str(m.get('type') or '')
                if typ=='signal':
                    try:to=int(m.get('to') or 0)
                    except Exception:continue
                    target=room_peers.get(to)
                    if target:
                        payload={'type':'signal','from':int(uid),'name':me.get('name') or f'Игрок {uid}','kind':m.get('kind'),'data':m.get('data')}
                        try:await target['ws'].send_json(payload)
                        except Exception:pass
                elif typ=='speaking':
                    payload={'type':'speaking','user_id':int(uid),'name':me.get('name') or f'Игрок {uid}','speaking':bool(m.get('speaking'))}
                    for pid,pdata in list(room_peers.items()):
                        if int(pid)==int(uid):continue
                        try:await pdata['ws'].send_json(payload)
                        except Exception:pass
                elif typ=='ready':
                    pass
                elif typ=='leave':
                    break
            elif msg.type in (web.WSMsgType.CLOSE,web.WSMsgType.ERROR):
                break
    except Exception:
        log.exception('mafia voice websocket failed')
    finally:
        try:
            room_peers=MAFIA_VOICE_PEERS.get(room_id,{})
            entry=room_peers.get(uid)
            if entry and entry.get('ws') is ws:
                room_peers.pop(uid,None)
                for pid,pdata in list(room_peers.items()):
                    try:await pdata['ws'].send_json({'type':'peer_left','user_id':int(uid)})
                    except Exception:pass
                if not room_peers:MAFIA_VOICE_PEERS.pop(room_id,None)
        except Exception:pass
        db.close()
    return ws

def make_app():
    app=web.Application(middlewares=[cors_middleware])
    app.router.add_options('/{path:.*}', lambda r: web.Response(status=204))
    routes=[
      ('GET','/api/health',lambda r:j({'ok':True,'service':'scm-clicker','build':'assistant-integrated','bot_username':os.getenv('BOT_USERNAME',''),'miniapp_url':os.getenv('MINIAPP_URL',os.getenv('BOTHOST_PUBLIC_URL',''))})),('GET','/api/avatar/{user_id}',avatar),('GET','/api/auth/session',auth_session),('GET','/api/assistant/pair/create',assistant_pair_create),('POST','/api/assistant/pair/claim',assistant_pair_claim),('GET','/api/assistant/pair/exchange',assistant_pair_exchange),('GET','/api/assistant/topic/messages',assistant_topic_messages),('POST','/api/assistant/topic/send',assistant_topic_send),('POST','/api/assistant/topic/send_voice',assistant_topic_send_voice),('POST','/api/assistant/topic/send_file',assistant_topic_send_file),('POST','/api/assistant/radio/start',assistant_radio_start),('POST','/api/assistant/radio/stop',assistant_radio_stop),('GET','/api/assistant/radio/status',assistant_radio_status),('POST','/api/assistant/radio/heartbeat',assistant_radio_heartbeat),('POST','/api/assistant/radio/leave',assistant_radio_leave),('GET','/api/assistant/radio/presence',assistant_radio_presence),('POST','/api/assistant/heartbeat',assistant_heartbeat),('GET','/api/assistant/online_count',assistant_online_count),('GET','/api/assistant/update_check',assistant_update_check),('GET','/api/assistant/update_download',assistant_update_download),('GET','/api/assistant/gather',assistant_gather_get),('POST','/api/assistant/gather/import',assistant_gather_import),('POST','/api/assistant/gather/add',assistant_gather_add),('POST','/api/assistant/gather/check',assistant_gather_check),('POST','/api/assistant/gather/remove',assistant_gather_remove),('POST','/api/assistant/gather/clear',assistant_gather_clear),('GET','/api/me',me),('POST','/api/click',click),('GET','/api/upgrades',upgrades),('POST','/api/upgrade',upgrade),('GET','/api/gifts',gifts),('POST','/api/gifts/buy',gift_buy),('GET','/api/gifts/history',gift_history),('POST','/api/gifts/favorite',gift_favorite),('GET','/api/friends',friends),('POST','/api/friends/add',add_friend),('GET','/api/friends/pending',friend_pending),('POST','/api/friends/respond',friend_respond),('POST','/api/friends/remove',friend_remove),('POST','/api/rate',rate_player),('POST','/api/subscribe',toggle_subscribe),('GET','/api/private/users',private_users),('GET','/api/players',players),('GET','/api/players/profile',player_profile),('GET','/api/private/messages',private_get),('POST','/api/private/messages',private_post),('POST','/api/private/upload',private_upload),('POST','/api/upload/voice',voice_upload),('POST','/api/private/clear',private_clear),('POST','/api/transfer',transfer),('GET','/api/leaderboard',leaderboard),('GET','/api/events',events),('POST','/api/events/join',event_join),('POST','/api/events/register',event_register),('POST','/api/daily-bonus',daily_bonus),('GET','/api/achievements',achievements),('POST','/api/achievements/activate',achievement_activate),('GET','/api/activity',activity_feed),('GET','/api/notifications',notifications),('POST','/api/notifications/clear',notifications_clear),('GET','/api/chat',chat_get),('POST','/api/chat',chat_post),('POST','/api/chat/delete',chat_delete),('GET','/api/tasks',tasks),('POST','/api/tasks/claim',task_claim),('GET','/api/vip',vip),('POST','/api/vip/buy',vip_buy),('GET','/api/ecash/packages',ecash_packages),('POST','/api/ecash/buy',ecash_buy),('GET','/api/ecash/rate',ecash_rate),('POST','/api/ecash/request',ecash_manual_request),('GET','/api/tours',tours),('POST','/api/tours/join',tour_join),('GET','/api/mafia/lobby',mafia_lobby),('GET','/api/mafia/rooms',mafia_rooms),('POST','/api/mafia/rooms/create',mafia_create),('POST','/api/mafia/rooms/join',mafia_join),('POST','/api/mafia/rooms/bots',mafia_bots),('POST','/api/mafia/rooms/leave',mafia_leave),('POST','/api/mafia/rooms/start',mafia_start),('GET','/api/mafia/state',mafia_state),('POST','/api/mafia/heartbeat',mafia_heartbeat),('POST','/api/mafia/action',mafia_action),('POST','/api/mafia/vote',mafia_vote),('POST','/api/mafia/chat',mafia_chat),('POST','/api/mafia/voice',mafia_voice_upload),('GET','/api/mafia/voice/ws',mafia_voice_ws),('GET','/api/mafia/shop',mafia_shop),('GET','/api/mafia/titles',mafia_titles),('POST','/api/mafia/shop/buy',mafia_shop_buy),
      
      ('GET','/api/admin/games',admin_games),('POST','/api/admin/games',admin_games_save),('GET','/api/admin/dashboard',admin_dashboard),('GET','/api/admin/users',admin_users),('POST','/api/admin/users/adjust',admin_user_adjust),('POST','/api/admin/users/set-admin',admin_user_set_admin),('POST','/api/admin/users/set-banned',admin_user_set_banned),('GET','/api/admin/catalog',admin_catalog),('GET','/api/admin/upgrades',admin_upgrades),('POST','/api/admin/gifts/save',admin_gift_save),('POST','/api/admin/gifts/toggle',admin_gift_toggle),('POST','/api/admin/ecash/save',admin_ecash_package_save),('POST','/api/admin/ecash/toggle',admin_ecash_package_toggle),('POST','/api/admin/upgrades/save',admin_upgrade_save),('POST','/api/admin/upgrades/toggle',admin_upgrade_toggle),('GET','/api/admin/upgrade-levels',admin_upgrade_levels),('POST','/api/admin/upgrade-levels/save',admin_upgrade_level_save),('POST','/api/admin/upgrade-levels/delete',admin_upgrade_level_delete),('GET','/api/admin/achievements',admin_achievements),('POST','/api/admin/achievements/save',admin_achievement_save),('POST','/api/admin/achievements/delete',admin_achievement_delete),('GET','/api/admin/settings',admin_settings),('POST','/api/admin/settings',admin_settings_save),('GET','/api/admin/assistant-settings',admin_assistant_settings),('POST','/api/admin/assistant-settings',admin_assistant_settings_save),('POST','/api/admin/assistant/radio/block',admin_assistant_radio_block),('GET','/api/assistant/config',assistant_config),('GET','/api/admin/events',admin_events),('POST','/api/admin/events/save',admin_event_save),('POST','/api/admin/events/toggle',admin_event_toggle),('POST','/api/admin/events/delete',admin_event_delete),('GET','/api/admin/events/participants',admin_event_participants),('GET','/api/admin/event-registrations',admin_event_registrations),('GET','/api/admin/ecash-requests',admin_ecash_requests),('POST','/api/admin/ecash-requests/approve',admin_ecash_request_approve),('POST','/api/admin/ecash-requests/clarify',admin_ecash_request_clarify),('POST','/api/admin/ecash-requests/cancel',admin_ecash_request_cancel),('GET','/api/admin/tours',admin_tours),('POST','/api/admin/tours/save',admin_tour_save),('POST','/api/admin/tours/toggle',admin_tour_toggle),('GET','/api/admin/tasks',admin_tasks),('POST','/api/admin/tasks/save',admin_task_save),('POST','/api/admin/tasks/toggle',admin_task_toggle),('GET','/api/admin/vip',admin_vip),('POST','/api/admin/vip/save',admin_vip_save),('POST','/api/admin/vip/toggle',admin_vip_toggle),('GET','/api/admin/finance',admin_finance),('GET','/api/admin/payments',admin_payments),('GET','/api/admin/security',admin_security),('GET','/api/admin/notifications',admin_notifications),('POST','/api/admin/notifications',admin_create_notification),('POST','/api/admin/notifications/delete',admin_notification_delete),('POST','/api/admin/notifications/clear-old',admin_notification_clear_old),('POST','/api/admin/upload',admin_upload),('GET','/api/admin/gift-library',admin_gift_library)]
    for method,path,fn in routes:getattr(app.router,f'add_{method.lower()}')(path,fn)
    root=os.path.dirname(__file__)
    for sub in ('','events','gifts/E','gifts/E-Cash','private','voice'):
        os.makedirs(os.path.join(root,'assets','uploads',sub),exist_ok=True)
    os.makedirs(os.path.join(root,'assets','avatars'),exist_ok=True)
    app.router.add_static('/assets/',os.path.join(root,'assets'),show_index=False)
    app.router.add_static('/gift_library/',GIFT_LIBRARY_ROOT,show_index=False)
    async def index(req):return web.FileResponse(os.path.join(root,'index.html'),headers={'Cache-Control':'no-cache, no-store, must-revalidate'})
    app.router.add_get('/',index);app.router.add_get('/index.html',index);return app
