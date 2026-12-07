

import os
import json
from dotenv import load_dotenv
from typing import List, Dict


load_dotenv()


def parse_web_port(value: str) -> int:
    """Validate the listening port without exposing environment values."""
    try:
        port = int(value)
    except (TypeError, ValueError):
        raise ValueError('PORT/WEB_PORT must be an integer between 1 and 65535') from None
    if not 1 <= port <= 65535:
        raise ValueError('PORT/WEB_PORT must be an integer between 1 and 65535')
    return port


class Config:
    # Токен бота
    BOT_TOKEN = os.getenv('BOT_TOKEN')


    # Администраторы
    ADMIN_IDS: List[int] = []
    admin_ids_str = os.getenv('ADMIN_IDS', '')
    if admin_ids_str:
        ADMIN_IDS = [int(id.strip()) for id in admin_ids_str.split(',') if id.strip()]


    # Привязка к группе
    REQUIRED_CHAT_ID = os.getenv('REQUIRED_CHAT_ID', '')
    REQUIRED_CHAT_ID_INT = int(REQUIRED_CHAT_ID) if REQUIRED_CHAT_ID.strip().lstrip('-').isdigit() else None

    # Тема (топик) в группе для приветствий, голосований за время и финального списка
    TOPIC_ID = int(os.getenv('TOPIC_ID', 2))

    # Тема (топик) "Ники и теги" в группе, откуда бот берёт ник/тег автоматически
    NICKNAME_TOPIC_ID = int(os.getenv('NICKNAME_TOPIC_ID', 5))
    REQUIRED_CHAT_LINK = os.getenv('REQUIRED_CHAT_LINK', '')
    REQUIRED_CHAT_NAME = os.getenv('REQUIRED_CHAT_NAME', 'SCM Party Group')
    CHECK_SUBSCRIPTION = os.getenv('CHECK_SUBSCRIPTION', 'True').lower() == 'true'


    # Ссылка на игру
    GAME_LINK = os.getenv('GAME_LINK', 'https://sundaycity.onelink.me/5es1/tg')
    GAME_BUTTON_TEXT = os.getenv('GAME_BUTTON_TEXT', '🎮 ЗАЙТИ В ИГРУ')

    # Telegram Mini App SCM Clicker. URL должен быть HTTPS (например GitHub Pages).
    MINIAPP_URL = os.getenv('MINIAPP_URL', '').strip()
    if not MINIAPP_URL or 'YOUR_BOTHOST_PUBLIC_DOMAIN' in MINIAPP_URL:
        MINIAPP_URL = os.getenv('BOTHOST_PUBLIC_URL', 'https://bot-1787818964-2094-ivan-amen.bothost.tech/').strip()
    MINIAPP_BUTTON_TEXT = os.getenv('MINIAPP_BUTTON_TEXT', '🪙 SCM Clicker')
    # Публичный адрес API. Нужен, если Mini App лежит на GitHub Pages/другом
    # домене, а Python API работает на Bothost.
    MINIAPP_API_URL = os.getenv('MINIAPP_API_URL', os.getenv('BOTHOST_PUBLIC_URL', '')).strip().rstrip('/')
    WEB_HOST = os.getenv('WEB_HOST', '0.0.0.0')
    WEB_PORT = parse_web_port(os.getenv('PORT', os.getenv('WEB_PORT', '8080')))



    # База данных
    DATABASE_URL = os.getenv('DATABASE_URL', 'sqlite:///data/party.db')


    # Настройки SCM Party
    PARTY_TITLE = os.getenv('PARTY_TITLE', '🔥 SCM PARTY')
    PARTY_DATE = os.getenv('PARTY_DATE', 'Сегодня в 21:00 (МСК)')


    # Лимиты
    MAX_DONAT = int(os.getenv('MAX_DONAT', 15))
    MAX_RUBY = int(os.getenv('MAX_RUBY', 4))
    MAX_GUEST = int(os.getenv('MAX_GUEST', 3))
    PRICE_PER_TICKET = int(os.getenv('PRICE_PER_TICKET', 120))

    # Модуль активности группы (трекинг + отметка "Я активный" при входе, без
    # мьюта/автокика - удаление неактивных теперь только вручную у админа)
    ACTIVITY_MODULE_ENABLED = os.getenv('ACTIVITY_MODULE_ENABLED', 'True').lower() == 'true'
    ACTIVITY_INACTIVITY_DAYS = int(os.getenv('ACTIVITY_INACTIVITY_DAYS', 7))

    # БАГ, который это чинит: сервер (bothost.ru) работает по своему системному
    # времени (на практике - UTC), которое НЕ совпадает с реальным временем
    # админа - разница была в 2-3 часа. Из-за этого сравнение "уже наступило
    # ли 09:00" (публикация ежедневной отметки "Я здесь") делалось по
    # серверному времени, а не по московскому - кнопка публиковалась на 2-3
    # часа позже, чем задумано. Этот часовой пояс - единственный источник
    # "реального времени" для подобных сравнений по всему боту (см.
    # now_local() в handlers.py) - меняйте BOT_TIMEZONE в .env, если сервер/
    # аудитория бота не по Москве.
    BOT_TIMEZONE = os.getenv('BOT_TIMEZONE', 'Europe/Moscow')


    # Настройки оплаты
    CURRENT_PAYMENT_METHOD = os.getenv('CURRENT_PAYMENT_METHOD', 'sbp')
    PAYMENT_PHONE = os.getenv('PAYMENT_PHONE', '')
    PAYMENT_ACCOUNT = os.getenv('PAYMENT_ACCOUNT', '')
    PAYMENT_METHODS = {
        'sbp': 'СБП (Система быстрых платежей)',
        'self_employed': 'Самозанятый',
        'ip': 'ИП (Индивидуальный предприниматель)'
    }


    # Настройки порогов с защитой от ошибок
    try:
        DONAT_THRESHOLDS = {int(k): v for k, v in json.loads(os.getenv('DONAT_THRESHOLDS', '{"36": 3, "51": 4,"153": 10, "200": 15}')).items()}
    except:
        DONAT_THRESHOLDS = {36: 3, 51: 4, 153: 10, 200: 15}


    try:
        RUBY_THRESHOLDS = {int(k): v for k, v in json.loads(os.getenv('RUBY_THRESHOLDS', '{"1": 200, "2": 400,"3": 600, "5": 1000}')).items()}
    except:
        RUBY_THRESHOLDS = {1: 200, 2: 400, 3: 600, 5: 1000}


    # Настройки ПД
    CONSENT_TEXT = os.getenv('CONSENT_TEXT', 'Я даю согласие на обработку моих персональн ых данных')
    CONSENT_STORAGE_PERIOD = os.getenv('CONSENT_STORAGE_PERIOD', '5 лет')


    # Приветствие
    WELCOME_MESSAGE = os.getenv('WELCOME_MESSAGE', 'Добро пожаловать на SCM Party! 🎉')
    WELCOME_GIF = os.getenv('WELCOME_GIF', 'https://media.giphy.com/media/3o7btPCcdNniyf0 ArS/giphy.gif')

    # Фоновое фото сообщений удалено. Совместимость для старых обработчиков:
    # значение всегда False, даже если на хостинге осталась переменная.
    USE_BACKGROUND = False
    WELCOME_VIDEO_PATH = os.getenv('WELCOME_VIDEO_PATH', 'data/welcome.mp4')

    # Режим отладки
    DEBUG = os.getenv('DEBUG', 'False').lower() == 'true'


config = Config()


def get_min_tickets(party_count: int) -> int:
    """Получить минимальное количество билетов в зависимости от количества вечеринок"""
    thresholds = sorted(config.DONAT_THRESHOLDS.items())
    for count, min_tickets in thresholds:
        if party_count <= count:
            return min_tickets
    return max(config.DONAT_THRESHOLDS.values())


def get_min_ruby(party_count: int) -> int:
    """Получить минимальное количество рубинов в зависимости от количества вечеринок"""
    thresholds = sorted(config.RUBY_THRESHOLDS.items())
    for count, min_ruby in thresholds:
        if party_count <= count:
            return min_ruby
    return max(config.RUBY_THRESHOLDS.values())





# SCM Clicker / SCM Core integration. The bot remains the source of truth for
# game nickname/tag and Party data. E-Cash is intentionally not stored here.
SCM_ROOT_ADMINS = [
    int(x.strip()) for x in os.getenv('SCM_ROOT_ADMINS', os.getenv('ADMIN_IDS', '')).split(',')
    if x.strip().isdigit()
]
SCM_CORE_BRIDGE_ENABLED = os.getenv('SCM_CORE_BRIDGE_ENABLED', 'True').lower() == 'true'


def build_miniapp_url() -> str:
    """Собирает финальный URL SCM Clicker Mini App (с параметром api=, если
    API размещён отдельно от самого index.html). Используется защищённой
    inline WebApp-кнопкой, которую бот отправляет после нажатия «🎮 SCM Clicker»
    в широкой строке главной reply-клавиатуры."""
    miniapp_url = config.MINIAPP_URL
    if config.MINIAPP_API_URL:
        from urllib.parse import quote
        separator = '&' if '?' in miniapp_url else '?'
        miniapp_url = f"{miniapp_url}{separator}api={quote(config.MINIAPP_API_URL, safe='')}"
    return miniapp_url
