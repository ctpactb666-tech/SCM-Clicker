"""
utils.py - Утилиты для SCM Party Bot
"""

import re
import asyncio
import logging
from datetime import datetime
from typing import Optional, List, Dict
from functools import wraps
from aiogram.types import Message
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

logger = logging.getLogger(__name__)


# ===== ВАЛИДАЦИЯ =====

def validate_input(text: str, min_val: int = 0, max_val: int = 10000) -> Optional[int]:
    """Валидирует числовой ввод в заданном диапазоне"""
    try:
        value = int(text.strip())
        if min_val <= value <= max_val:
            return value
        return None
    except (ValueError, TypeError, AttributeError):
        return None


def sanitize_text(text: str) -> str:
    """Очищает текст от опасных символов и экранирует Markdown-разметку.

    Имена и юзернеймы приходят напрямую из профиля Telegram - пользователь может
    поставить туда что угодно, включая _, *, ` - эти символы ломают парсинг
    Markdown ("Can't find end of the entity") если не экранировать их.
    """
    if not text:
        return ""
    text = re.sub(r'[<>"\'{}()]', '', text)
    # Экранируем спецсимволы легаси-Markdown (_, *, `, [)
    text = re.sub(r'([_*`\[])', r'\\\1', text)
    if len(text) > 500:
        text = text[:500] + "..."
    return text.strip()


def validate_participant_data(data: dict) -> bool:
    """Валидирует данные участника перед сохранением"""
    required_fields = ['user_id', 'name']
    for field in required_fields:
        if field not in data:
            return False

    if not isinstance(data['user_id'], int):
        return False

    return True


def is_admin(user_id: int) -> bool:
    """Проверяет является ли пользователь администратором - либо "супер-админ"
    из .env (ADMIN_IDS), либо администратор, добавленный динамически через
    бота (НЕ ТРОГАТЬ -> Добавить администратора, хранится в settings под
    ключом 'dynamic_admin_ids').

    БАГ, который это чинит: раньше КАЖДЫЙ вызов открывал новое подключение
    к базе и делал запрос - а эта функция вызывается ~285 раз по всему
    коду, буквально на каждую команду/кнопку. После переезда бота на
    сетевой PostgreSQL (~90 мс на один запрос) это стало ощутимой частью
    общей задержки бота. Список динамических админов меняется КРАЙНЕ редко
    (только когда кто-то явно добавляет/убирает админа через панель) -
    поэтому кэшируем его на короткое время (60 сек) вместо запроса на
    каждый вызов. Худший случай - новый админ подождёт до минуты, прежде
    чем бот его "узнает" - совершенно приемлемо для того, как редко это
    происходит."""
    from config import config
    if user_id in config.ADMIN_IDS:
        return True
    dynamic_ids = _get_dynamic_admin_ids_cached()
    return user_id in dynamic_ids

_dynamic_admin_ids_cache = {'ids': set(), 'fetched_at': 0.0}

def _get_dynamic_admin_ids_cached() -> set:
    import time
    now = time.monotonic()
    if now - _dynamic_admin_ids_cache['fetched_at'] > 60:
        from database import Database
        with Database() as db:
            dynamic_str = db.get_setting('dynamic_admin_ids', '')
        dynamic_ids = {int(x) for x in dynamic_str.split(',') if x.strip().lstrip('-').isdigit()} if dynamic_str else set()
        _dynamic_admin_ids_cache['ids'] = dynamic_ids
        _dynamic_admin_ids_cache['fetched_at'] = now
    return _dynamic_admin_ids_cache['ids']

def invalidate_dynamic_admin_cache():
    """Вызывать сразу после изменения dynamic_admin_ids (добавление/удаление
    администратора) - чтобы новый список подхватился немедленно, а не ждать
    до минуты."""
    _dynamic_admin_ids_cache['fetched_at'] = 0.0


def is_super_admin(user_id: int) -> bool:
    """Только "исходные" администраторы из .env (ADMIN_IDS) - им ОДНИМ
    доступно управление списком администраторов (кнопки "Добавить
    администратора"/"Удалить админа" в НЕ ТРОГАТЬ), чтобы динамически
    добавленный админ не мог сам себя или кого-то ещё бесконтрольно
    повышать/понижать. Динамически добавленные админы этих кнопок вообще
    не видят в меню - is_super_admin используется при построении клавиатуры,
    а не только для проверки при нажатии."""
    from config import config
    return user_id in config.ADMIN_IDS


# ===== АНТИ-СПАМ =====

user_request_tracker: Dict[tuple[str, int], List[datetime]] = {}


def check_rate_limit(user_id: int, limit: int = 5, window: int = 60, scope: str = "default") -> bool:
    """Проверяет лимит запросов независимо для разных действий.

    Раньше один общий список использовался и для изменения ника/тега, и для
    отправки чека. Несколько попыток в теме ников могли неожиданно заблокировать
    чек спонсора на 5 минут. scope сохраняет обратную совместимость и разделяет
    независимые пользовательские действия.
    """
    now = datetime.now()
    key = (str(scope), int(user_id))
    if key not in user_request_tracker:
        user_request_tracker[key] = []

    user_request_tracker[key] = [
        t for t in user_request_tracker[key]
        if (now - t).total_seconds() < window
    ]

    if len(user_request_tracker[key]) >= limit:
        return False

    user_request_tracker[key].append(now)
    return True


# ===== СТАТУС РУБИНОВ =====

def get_ruby_status(amount: int) -> str:
    """Возвращает статус/титул в зависимости от количества рубинов"""
    if amount >= 1000:
        return "💎 ЛЕГЕНДАРНЫЙ СПОНСОР 💎"
    elif amount >= 600:
        return "🏆 ЭЛИТНЫЙ СПОНСОР"
    elif amount >= 400:
        return "🥇 ЗОЛОТОЙ СПОНСОР"
    elif amount >= 200:
        return "🥈 СЕРЕБРЯНЫЙ СПОНСОР"
    else:
        return "🥉 СПОНСОР"


# ===== ДЕКОРАТОРЫ =====

def admin_only(func):
    """Декоратор: доступ только для администраторов"""
    @wraps(func)
    async def wrapper(message: Message, *args, **kwargs):
        if not is_admin(message.from_user.id):
            await message.answer(
                "⛔ *Доступ запрещен*\n\n"
                "Эта команда доступна только администраторам SCM Party.",
                parse_mode="Markdown"
            )
            return
        return await func(message, *args, **kwargs)
    return wrapper


def validate_data(func):
    """Декоратор: базовая защита от повторной/некорректной отправки данных"""
    @wraps(func)
    async def wrapper(callback_or_message, *args, **kwargs):
        user = getattr(callback_or_message, 'from_user', None)
        if user and not check_rate_limit(user.id, limit=10, window=60):
            if hasattr(callback_or_message, 'answer'):
                try:
                    await callback_or_message.answer(
                        "⏳ Слишком много запросов. Подождите немного.",
                        show_alert=True
                    )
                except TypeError:
                    await callback_or_message.answer(
                        "⏳ Слишком много запросов. Подождите немного."
                    )
            return
        return await func(callback_or_message, *args, **kwargs)
    return wrapper


# ===== ПРОВЕРКА ПОДПИСКИ =====

# Проверка членства требует сетевого вызова Telegram getChatMember и раньше
# выполнялась при КАЖДОМ открытии профиля/команды. На обычном соединении это
# легко добавляет 0.3-2+ секунды к любой кнопке. Членство не меняется каждую
# секунду, поэтому короткий кэш резко ускоряет повторные переходы, сохраняя
# достаточно быстрое обнаружение выхода из группы.
_subscription_cache = {}  # (chat_id, user_id) -> (is_subscribed, error_msg, monotonic_ts)
_SUBSCRIPTION_CACHE_TTL = 120.0

def _subscription_db_snapshot(user_id, include_override):
    """Return primitives only; DB sessions must stay in their worker thread."""
    from database import Database
    with Database() as db:
        participant = db.get_participant(user_id)
        external_member = bool(participant and getattr(participant, 'external_member', False))
        override = db.get_setting('required_chat_id', '') if include_override else ''
    return external_member, override


def _subscription_gate_setting(key):
    from database import Database
    with Database() as db:
        return db.get_setting(key, '')


def _subscription_denied_details():
    from config import config
    from database import Database
    with Database() as db:
        return (
            db.get_setting('required_chat_link', '') or config.REQUIRED_CHAT_LINK,
            db.get_setting('required_chat_name', '') or config.REQUIRED_CHAT_NAME,
        )


async def check_subscription(bot, user_id: int, chat_id=None) -> tuple:
    """Проверяет подписан ли пользователь на обязательную группу.
    chat_id, если не передан явно, берётся с учётом ручной привязки из админ-панели
    (см. get_required_chat_id в handlers.py) - иначе используется REQUIRED_CHAT_ID из .env."""
    from config import config
    from db_offload import run_background_db

    if not config.CHECK_SUBSCRIPTION:
        return True, ""

    # БАГ, который это чинит: администраторы (и супер-админы из .env, и
    # динамически добавленные модераторы) должны иметь возможность управлять
    # ботом, даже не будучи участником самой группы SCM Party - иначе
    # владелец бота технически не может им пользоваться без захода в чужую
    # группу. is_admin() уже сама проверяет и .env-список, и динамических
    # модераторов - не завязываемся тут отдельно на config.ADMIN_IDS напрямую
    # (это тот самый повторяющийся баг, отмеченный в README).
    if await run_background_db(is_admin, user_id):
        return True, ""

    external_member, override = await run_background_db(
        _subscription_db_snapshot, user_id, chat_id is None)
    if external_member:
        return True, ""

    if chat_id is None:
        chat_id = int(override) if override else (config.REQUIRED_CHAT_ID_INT or config.REQUIRED_CHAT_ID)

    if not chat_id:
        return True, ""

    # Не дёргаем Telegram API повторно при каждом нажатии кнопки.
    import time as _time
    cache_key = (str(chat_id), int(user_id))
    cached = _subscription_cache.get(cache_key)
    now_mono = _time.monotonic()
    if cached and now_mono - cached[2] < _SUBSCRIPTION_CACHE_TTL:
        return cached[0], cached[1]

    try:
        # БАГ, который это чинит: bot.get_chat_member() без таймаута мог
        # виснуть на минуту+ при сетевых проблемах между bothost.ru и
        # Telegram (реальный случай в логах: "Request timeout error"). Пока
        # этот запрос висел, обработка апдейтов остальных пользователей
        # вставала следом за ним - выглядело как полное зависание бота.
        # Ограничиваем явным таймаутом: если Telegram не ответил за 8 секунд -
        # считаем как временную сетевую проблему (тот же фолбэк, что и при
        # любой другой ошибке ниже) и не держим весь бот в подвешенном
        # состоянии дольше нескольких секунд.
        chat_member = await asyncio.wait_for(
            bot.get_chat_member(chat_id=chat_id, user_id=user_id),
            timeout=8
        )

        if chat_member.status in ['member', 'administrator', 'creator']:
            result = (True, "")
        else:
            result = (False, f"❌ Вы не подписаны на {config.REQUIRED_CHAT_NAME}!")
        _subscription_cache[cache_key] = (result[0], result[1], now_mono)
        return result

    except Exception as e:
        # Нельзя считать пользователя подписанным, когда Telegram не ответил:
        # это обход обязательной проверки членства через сетевой сбой.
        logger.warning("Проверка подписки не удалась для %s: %s", user_id, e)
        return False, (
            "⚠️ Сейчас не удалось проверить подписку через Telegram. "
            "Попробуйте повторить проверку чуть позже."
        )


def require_subscription(func):
    """Декоратор: требует подписку на группу перед выполнением команды"""
    @wraps(func)
    async def wrapper(message: Message, *args, **kwargs):
        from config import config
        from db_offload import run_background_db

        if not config.CHECK_SUBSCRIPTION:
            return await func(message, *args, **kwargs)

        override = await run_background_db(_subscription_gate_setting, 'required_chat_id')
        if not override and not config.REQUIRED_CHAT_ID:
            return await func(message, *args, **kwargs)

        is_subscribed, error_msg = await check_subscription(
            message.bot,
            message.from_user.id
        )

        if not is_subscribed:
            chat_link, chat_name = await run_background_db(_subscription_denied_details)

            # Telegram rejects URL="#" and crashes the handler when there
            # is no configured invite link. Show only a valid link button.
            from urllib.parse import urlsplit
            buttons = []
            try:
                parsed_link = urlsplit(chat_link.strip())
                if parsed_link.scheme in ("https", "http") and parsed_link.netloc:
                    buttons.append([InlineKeyboardButton(
                        text=f"📢 Подписаться на {chat_name}",
                        url=chat_link.strip()
                    )])
            except (ValueError, AttributeError):
                pass
            buttons.append([InlineKeyboardButton(
                text="✅ Проверить подписку",
                callback_data="check_subscription"
            )])
            keyboard = InlineKeyboardMarkup(inline_keyboard=buttons)

            await message.answer(
                f"{error_msg}\n\n"
                f"🔗 Для участия в SCM Party необходимо быть подписанным на {chat_name}.\n\n"
                f"📌 Нажмите кнопку ниже, чтобы подписаться, затем проверьте подписку.",
                reply_markup=keyboard,
                parse_mode="Markdown"
            )
            return

        return await func(message, *args, **kwargs)
    return wrapper
