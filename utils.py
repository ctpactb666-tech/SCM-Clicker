"""
utils.py - Утилиты для SCM Party Bot
"""

from __future__ import annotations

import re
import asyncio
import logging
from threading import Lock
from datetime import datetime
from typing import Optional, List, Dict, TYPE_CHECKING
from functools import wraps
if TYPE_CHECKING:
    from aiogram.types import Message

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
    поэтому кэшируем его на короткое время (5 сек) вместо запроса на
    каждый вызов. Худший случай - новый админ подождёт до пяти секунд, прежде
    чем бот его "узнает" - совершенно приемлемо для того, как редко это
    происходит."""
    from config import config
    if user_id in config.ADMIN_IDS:
        return True
    dynamic_ids = _get_dynamic_admin_ids_cached()
    return user_id in dynamic_ids

_dynamic_admin_ids_cache = {'ids': set(), 'fetched_at': float('-inf')}
_admin_cache_lock = Lock()
_admin_cache_generation = 0

def _get_dynamic_admin_ids_cached() -> set:
    import time
    from database import Database
    while True:
        now = time.monotonic()
        with _admin_cache_lock:
            if now - _dynamic_admin_ids_cache['fetched_at'] <= 5:
                return set(_dynamic_admin_ids_cache['ids'])
            generation = _admin_cache_generation
        # No network I/O under the process lock. A concurrent revocation
        # invalidates this read before it can republish obsolete permissions.
        with Database() as db:
            dynamic_str = db.get_setting('dynamic_admin_ids', '')
        dynamic_ids = {int(x) for x in dynamic_str.split(',') if x.strip().isdigit() and int(x)>0}
        with _admin_cache_lock:
            if generation != _admin_cache_generation:
                continue
            if now >= _dynamic_admin_ids_cache['fetched_at']:
                _dynamic_admin_ids_cache.update(ids=dynamic_ids,fetched_at=now)
            return set(_dynamic_admin_ids_cache['ids'])

def invalidate_dynamic_admin_cache():
    """Вызывать сразу после изменения dynamic_admin_ids (добавление/удаление
    администратора) - чтобы новый список подхватился немедленно, а не ждать
    до пяти секунд."""
    global _admin_cache_generation
    with _admin_cache_lock:
        _admin_cache_generation += 1
        _dynamic_admin_ids_cache.update(ids=set(),fetched_at=float('-inf'))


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


# ===== ДОСТУП ПО РЕГИСТРАЦИИ =====
# Compatibility only: old membership results never control SCM access.
_subscription_cache = {}


async def check_subscription(bot, user_id: int, chat_id=None, *, force_refresh=False, enforce=False) -> tuple:
    """Legacy call name; access now requires a saved SCM nickname and tag.

    Telegram group lookup is deliberately not used: the closed group already
    handles admission. CHECK_SUBSCRIPTION and stale membership caches cannot
    admit an unregistered user or lock out a registered one.
    """
    from account_access import bot_access_reason
    from db_offload import run_background_db
    reason = await run_background_db(bot_access_reason, user_id)
    return not bool(reason), reason


def require_subscription(func):
    """Compatibility decorator for the SCM registration gate."""
    @wraps(func)
    async def wrapper(message: Message, *args, **kwargs):
        allowed, reason = await check_subscription(message.bot, message.from_user.id)
        if not allowed:
            from account_access import registration_keyboard, REGISTRATION_REQUIRED
            await message.answer(reason, parse_mode=None,
                                 reply_markup=registration_keyboard() if reason == REGISTRATION_REQUIRED else None)
            return
        return await func(message, *args, **kwargs)
    return wrapper
