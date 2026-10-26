from roster_pagination import split_roster_message
from aiogram import Router, types, F, BaseMiddleware
from aiogram.filters import Command, StateFilter, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message, CallbackQuery, ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardMarkup, InlineKeyboardButton, ErrorEvent, FSInputFile
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import TelegramRetryAfter, TelegramBadRequest
from aiogram.utils.keyboard import InlineKeyboardBuilder
from typing import Dict, Optional, List
import random
import json
import logging
import re
import asyncio
import hashlib
import hmac
import secrets
import os
import tempfile
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from io import BytesIO
from pathlib import Path
from html import escape as html_escape
# openpyxl - опциональная зависимость (только для "📊 Экспорт в Excel").
# Импорт обёрнут в try/except: если библиотеку забыли поставить на сервере
# (pip install -r requirements.txt не прогнали после обновления) - это НЕ
# должно ронять весь бот при старте (именно так уже падал старт целиком -
# ModuleNotFoundError на этом импорте убивал импорт handlers.py, а значит
# и bot.py, и АБСОЛЮТНО ВСЕ кнопки переставали отвечать). Теперь при
# отсутствии библиотеки только сама кнопка Excel-экспорта покажет вежливую
# ошибку - остальной бот работает как обычно.
try:
    import openpyxl
    import openpyxl.styles
    OPENPYXL_AVAILABLE = True
except ImportError:
    OPENPYXL_AVAILABLE = False

from database import Database
from keyboards import Keyboards
from background import send_message_with_background, send_callback_with_background
from config import config, get_min_tickets, get_min_ruby
from models import Participant, ParticipantRole, SessionLocal

from utils import (
    validate_input, sanitize_text, validate_participant_data,
    check_rate_limit, get_ruby_status, admin_only, validate_data,
    require_subscription, check_subscription, is_admin, is_super_admin,
    invalidate_dynamic_admin_cache
)

logger = logging.getLogger(__name__)

def format_help_text_html(text: str) -> str:
    """Безопасная HTML-разметка для статических разделов справки.

    Сохраняет заголовки *жирным* и буквальные команды с подчёркиванием
    (например, /delete_me), не заставляя Telegram парсить Markdown v1.
    """
    escaped = html_escape(text.replace("\\_", "_"))
    return re.sub(r"\*([^*\n]+)\*", r"<b>\1</b>", escaped)


def sanitize_for_code_span(text: str) -> str:
    """Готовит текст для вставки внутрь Markdown-кода в одинарных `бэктиках`
    (тап по такому тексту в Telegram = копирование целиком) - НЕ то же самое,
    что sanitize_text().

    БАГ, который это чинит: sanitize_text() экранирует _/*/` обратным
    слэшем - правильно для ОБЫЧНОГО текста вне кода, но ВНУТРИ `бэктиков`
    экранирование не действует (Markdown-код всегда показывает содержимое
    буквально) - Telegram и показывал, и копировал лишний слэш вместе с
    текстом. Если в игровом нике/теге был символ "_" (частый случай) -
    скопированный текст не совпадал с настоящим тегом человека, из-за чего
    друга в игре не находило. Здесь просто убираем опасные символы и сам
    символ бэктика (его в принципе нельзя корректно экранировать внутри
    одинарных бэктиков), но НЕ трогаем _ и *."""
    if not text:
        return ""
    text = re.sub(r'[<>"\'{}()`]', '', text)
    if len(text) > 500:
        text = text[:500] + "..."
    return text.strip()

def now_local() -> datetime:
    """Текущее время в часовом поясе админа (config.BOT_TIMEZONE, по
    умолчанию Europe/Moscow) - НЕ то же самое, что datetime.now(), который
    отдаёт системное время СЕРВЕРА (на bothost.ru это оказалось UTC,
    отличается от Москвы на 2-3 часа). Использовать именно эту функцию везде,
    где важно реальное время суток относительно человека (например "уже
    наступило ли 09:00 для публикации ежедневной отметки?") - а не просто
    измерение прошедшей длительности (там любая точка отсчёта одинаково
    годится, datetime.now() для интервалов оставлять как есть, менять не
    нужно). Возвращает НАИВНЫЙ datetime (без tzinfo) - чтобы использоваться
    везде так же, как обычный datetime.now(), без переделки остального кода
    под timezone-aware сравнения."""
    return datetime.now(ZoneInfo(config.BOT_TIMEZONE)).replace(tzinfo=None)

async def safe_send_message(bot, chat_id: int, text: str, **kwargs) -> bool:
    """Обёртка над bot.send_message для МАССОВЫХ рассылок (напоминание за 30 минут,
    прощальное сообщение при завершении сбора и т.п.).

    БАГ, который это чинит: нигде в проекте не было обработки TelegramRetryAfter
    (flood control Telegram) - при рассылке многим участникам подряд без пауз бот
    иногда попадал под ограничение API, ловил исключение, и это исключение просто
    ЛОГИРОВАЛОСЬ как "не удалось отправить" - сообщение молча терялось НАВСЕГДА для
    этого участника, ни разу не повторяясь. Отсюда и жалобы "у одних дошло, у
    других задержка/вообще не пришло" при рассылках по всем участникам разом.

    Здесь: если Telegram просит подождать (RetryAfter) - ждём и пробуем ОДИН раз
    ещё, вместо того чтобы сразу терять сообщение. Возвращает True/False - дошло
    или нет (после повтора)."""
    try:
        await bot.send_message(chat_id, text, **kwargs)
        return True
    except TelegramRetryAfter as e:
        try:
            await asyncio.sleep(e.retry_after + 0.5)
            await bot.send_message(chat_id, text, **kwargs)
            return True
        except Exception as e2:
            logger.warning(f"Не удалось отправить {chat_id} даже после повтора (RetryAfter): {e2}")
            return False
    except Exception as e:
        logger.warning(f"Не удалось отправить сообщение {chat_id}: {e}")
        return False

async def send_freeform_text_safe(bot, chat_id: int, text: str, **kwargs) -> bool:
    """Как safe_send_message, но для СВОБОДНОГО текста, который печатает админ
    (рассылка и т.п.) - пробует отправить с Markdown-разметкой, и если Telegram
    не смог её распарсить, отправляет тот же текст уже без форматирования,
    вместо того чтобы тихо потерять сообщение.

    БАГ, который это чинит: легаси-Markdown Telegram считает `_` переключателем
    курсива - если в тексте админа их нечётное количество (например одно
    упоминание вида "@scm_maria" - одно подчёркивание), ВЕСЬ текст не парсится
    целиком ("Can't find end of the entity"), и раньше это либо ронялось
    необработанным исключением (глобальное "Произошла ошибка" пользователю),
    либо в рассылке по многим получателям молча проваливало доставку ВСЕМ
    подряд одинаково, без единой подсказки, в чём причина."""
    ok = await safe_send_message(bot, chat_id, text, parse_mode="Markdown", **kwargs)
    if ok:
        return True
    return await safe_send_message(bot, chat_id, text, **kwargs)

CAPTION_LIMIT = 1024  # лимит Telegram для подписи к фото/видео/файлу - у обычного текстового сообщения лимит 4096, у подписи к медиа он куда меньше

async def send_broadcast_message(bot, chat_id: int, text: str, photo: str = None,
                                  video: str = None, document: str = None, **kwargs) -> bool:
    """Как send_freeform_text_safe, но умеет прикладывать фото, видео или файл
    (для рассылки) - подпись (caption) точно так же подстраховывается от
    сломанной Markdown-разметки: пробуем с форматированием, при ошибке - без
    него.

    БАГ, который это чинит: подпись к медиа у Telegram ограничена 1024
    символами (у обычного текстового сообщения - 4096) - при более длинном
    тексте рассылки с прикреплённым файлом/фото/видео ВСЕ отправки подряд
    падали с "Bad Request: message caption is too long", рассылка не уходила
    вообще никому. Теперь: если текст умещается в лимит подписи - как раньше,
    одним сообщением с медиа и подписью. Если не умещается - медиа уходит
    без подписи (или с короткой), а полный текст - отдельным сообщением
    следом (уже с лимитом обычного текста, 4096)."""
    try:
        caption = text if text and len(text) <= CAPTION_LIMIT else None
        followup_text = text if (text and len(text) > CAPTION_LIMIT) else None

        if photo:
            try:
                await bot.send_photo(chat_id, photo, caption=caption, parse_mode="Markdown" if caption else None, **kwargs)
            except Exception:
                await bot.send_photo(chat_id, photo, caption=caption, **kwargs)
        elif video:
            try:
                await bot.send_video(chat_id, video, caption=caption, parse_mode="Markdown" if caption else None, **kwargs)
            except Exception:
                await bot.send_video(chat_id, video, caption=caption, **kwargs)
        elif document:
            try:
                await bot.send_document(chat_id, document, caption=caption, parse_mode="Markdown" if caption else None, **kwargs)
            except Exception:
                await bot.send_document(chat_id, document, caption=caption, **kwargs)
        else:
            return await send_freeform_text_safe(bot, chat_id, text, **kwargs)

        if followup_text:
            await send_freeform_text_safe(bot, chat_id, followup_text, **{k: v for k, v in kwargs.items() if k != 'reply_markup'})
        return True
    except Exception as e:
        logger.warning(f"Не удалось отправить рассылку {chat_id}: {e}")
        return False

async def notify_pending_users_collection_started(bot, text: str, deep_link: str = None, *, collection_slot: int = 1) -> int:
    """Рассылает в личку всем, кто сейчас в «⏳ Ожидают выбора роли», что открылся
    сбор - чтобы узнавали не только из поста в группе (который легко пропустить),
    но и напрямую от бота. Используется и для основного сбора SCM Party
    (Авторежим, ручная публикация анонса), и для сборов пользователей за алмазы."""
    with Database() as db:
        pending_ids = [
            p.user_id for p in db.get_participants_by_role(ParticipantRole.PENDING)
            # БАГ, который это чинит: у "Без регистрации" участников (добавлены
            # вручную через "🚫 Без ID", синтетический отрицательный ID) физически
            # нет своего Telegram-чата - resolve_chat_id() для них (abs(user_id))
            # возвращал маленькое бессмысленное число (id=1, 2, 3...), и бот
            # честно пытался слать туда сообщение, каждый раз падая с "chat not
            # found". Отфильтровываем их сразу - слать всё равно некому.
            if not is_synthetic_no_id(p.user_id)
        ]
    if deep_link:
        # БАГ, который это чинит: кнопка вела на url=t.me/ЭтотЖеБот?start=join -
        # диплинк на диплинк на бота, чат с которым у человека УЖЕ открыт (это
        # личное уведомление шлётся прямо в его ЛС с ботом). Telegram-клиент в
        # этом случае может просто "мигнуть" чатом и ничего не сделать - команда
        # /start до бота не долетает, кнопка выглядит нерабочей ("нажимаешь -
        # появляется и исчезает"). В группе (см. announce_publish и т.п.) такая
        # ссылка нужна и работает нормально - там она реально переводит из
        # группы в личку. А тут, раз мы и так уже в личке с ботом, используем
        # обычную callback-кнопку - она не зависит от особенностей навигации
        # клиента и срабатывает надёжно.
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🎟 Участвовать", callback_data="scm_choose:2" if collection_slot == 2 else "pj_join")]])

    # Раньше анонс сбора дублировался в общий чат Clicker (publish_collection_to_clicker_chat).
    # По просьбе - взаимодействие сбора с общим чатом Clicker убрано: общий чат
    # там всё равно не умеет показывать кнопки, и это создавало сообщение без
    # возможности участвовать. Анонс уходит личными сообщениями Telegram (см.
    # ниже) и, дополнительно, личным уведомлением 🔔 внутри самого Clicker
    # (с той же кнопкой "Участвовать") - на случай, если человек сейчас в
    # приложении, а не в чате с ботом.
    clean_text = str(text or '').replace('**', '').replace('*', '')

    sent = 0
    for uid in pending_ids:
        ok = await send_freeform_text_safe(bot, resolve_chat_id(uid), text, reply_markup=kb)
        if ok:
            sent += 1
        await asyncio.sleep(0.05)
    return sent

async def safe_edit_text(message, text, **kwargs):
    """Безопасная замена message.edit_text(). Если новый текст и клавиатура совпадают
    с уже показанными (например, человек повторно нажал ту же кнопку) - Telegram
    отвечает ошибкой 'message is not modified'. Раньше это роняло весь хендлер и
    показывало пользователю общую 'Произошла ошибка' - теперь просто игнорируем
    именно эту ошибку, а остальные пробрасываем дальше как есть.

    БАГ, который это чинит: если message на самом деле фото/видео/файл с
    подписью (не обычное текстовое сообщение) - у Telegram для этого ДРУГОЙ
    метод API (edit_caption, не edit_text), и попытка вызвать edit_text на
    медиа-сообщении падает с "Bad Request: there is no text in the message to
    edit". Реальный случай - экран предпросмотра рассылки: если черновик
    хоть раз был с фото/видео, то самое сообщение с кнопками - медиа с
    подписью, и следующий edit_text на нём (например "Рассылка
    отправляется...") падал именно так. Теперь сама функция определяет,
    что перед ней, и вызывает нужный метод."""
    is_media_message = bool(getattr(message, 'photo', None) or getattr(message, 'video', None) or getattr(message, 'document', None) or getattr(message, 'animation', None))
    try:
        if is_media_message:
            await message.edit_caption(caption=text, **kwargs)
        else:
            await message.edit_text(text, **kwargs)
    except Exception as e:
        if "not modified" not in str(e).lower():
            raise

async def safe_callback_answer(callback: CallbackQuery, *args, **kwargs):
    """Безопасная замена callback.answer(). У callback-запроса от Telegram
    есть ограниченное время жизни - если перед этим вызовом что-то в
    хендлере (например edit_text/send сообщения) подвисло на сетевых
    проблемах хостинга и съело почти весь запас времени, к моменту вызова
    сам callback уже "протухает", и Telegram отвечает 'query is too old and
    response timeout expired or query ID is invalid'. Реальный случай в
    логах: Duration 15474 ms - практически совпадает с таймаутом сессии
    бота. К этому моменту основная работа хендлера (например обновление
    списка с чекбоксами) уже успешно сделана - непойманное исключение тут
    только зря показывает админу "Произошла ошибка", хотя по факту всё
    отработало. Достаточно просто проигнорировать именно эту ошибку -
    подтверждать нажатие уже поздно и не критично (кнопка у админа сама
    перестанет крутиться через несколько секунд по таймауту клиента)."""
    try:
        await callback.answer(*args, **kwargs)
    except Exception as e:
        msg = str(e).lower()
        if "query is too old" not in msg and "query id is invalid" not in msg and "response timeout expired" not in msg:
            raise

async def update_all_admin_receipt_copies(bot, admin_messages_raw, base_caption, suffix_text):
    """Чек рассылается КАЖДОМУ админу отдельным сообщением с одинаковой подписью.
    Раньше при нажатии 'Подтвердить'/'Отклонить' обновлялась только копия того
    админа, который нажал - у остальных кнопки продолжали висеть, будто чек ещё
    не обработан, хотя на самом деле уже обработан (повторное нажатие просто
    вернёт ошибку "уже обработано"). Теперь убираем кнопки и дописываем статус
    СРАЗУ у всех админов."""
    try:
        admin_messages = json.loads(admin_messages_raw) if admin_messages_raw else {}
    except (json.JSONDecodeError, TypeError):
        admin_messages = {}

    new_caption = (base_caption or "") + suffix_text

    async def _update_one_copy(admin_id_str, message_id):
        try:
            admin_id = int(admin_id_str)
        except (TypeError, ValueError):
            return
        try:
            await asyncio.wait_for(
                bot.edit_message_caption(
                    chat_id=admin_id,
                    message_id=message_id,
                    caption=new_caption,
                    reply_markup=None,
                    parse_mode="Markdown"
                ),
                timeout=7
            )
        except Exception as e:
            logger.debug(f"Не удалось обновить копию чека у админа {admin_id} (не критично): {e}")

    if admin_messages:
        await asyncio.gather(
            *[_update_one_copy(admin_id_str, message_id)
              for admin_id_str, message_id in admin_messages.items()]
        )

def admin_display_name(user) -> str:
    """Читаемое имя админа для подписи под решением по чеку - 'Имя (@username)',
    либо просто 'Имя', если юзернейма нет. user - aiogram User (from_user)."""
    label = user.full_name
    if user.username:
        label += f" (@{user.username})"
    return label

# ===== ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ =====

# ID последнего экрана вкладки - эфемерное UI-состояние, ему не место в
# сетевом PostgreSQL. Раньше каждое нажатие Профиль/Список/Статистика делало
# SELECT + COMMIT в settings (last_tab_msgs_<id>), добавляя лишнюю сетевую
# задержку. После рестарта эти ID не критичны: максимум останется одно старое
# сообщение в чате.
_last_tab_messages: dict[int, list[int]] = {}

def get_role_emoji(role: ParticipantRole) -> str:
    if role == ParticipantRole.DONAT:
        return "💰"
    elif role == ParticipantRole.RUBY:
        return "💎"
    elif role == ParticipantRole.GUEST:
        return "🎲"
    else:
        return "⏳"

def get_role_name(role: ParticipantRole) -> str:
    if role == ParticipantRole.DONAT:
        return "Донатер"
    elif role == ParticipantRole.RUBY:
        return "Спонсор"
    elif role == ParticipantRole.GUEST:
        return "Гость"
    else:
        return "Ожидает"

def role_pref_label(role_pref: str) -> str:
    return "💰 Донатер" if role_pref == 'donat' else "💎 Спонсор"

async def clear_previous_tab(message: Message, user_id: int = None):
    """Удаляет предыдущий экран 'вкладки' (Профиль/Список/Статистика/Поддержка/Помощь),
    которую этот человек открывал последней - чтобы при частом
    переключении между вкладками чат не захламлялся старыми ответами бота."""
    user_id = user_id or message.from_user.id
    old_ids = _last_tab_messages.get(int(user_id), [])
    if not old_ids:
        return
    for mid in old_ids:
        try:
            await message.bot.delete_message(message.chat.id, int(mid))
        except Exception:
            pass

async def track_tab_messages(message: Message, message_ids: list, user_id: int = None):
    """Запоминает id сообщений(-я), которыми ответили на открытие вкладки -
    их удалит clear_previous_tab при следующем переключении вкладки."""
    user_id = user_id or message.from_user.id
    _last_tab_messages[int(user_id)] = [int(i) for i in message_ids]

def back_to_menu_row() -> list:
    """Строка с кнопкой возврата в главное меню - добавляется отдельной строкой
    в конец клавиатуры экранов, у которых иначе нет способа быстро вернуться."""
    return [InlineKeyboardButton(text="🔙 Главное меню", callback_data="back_to_main_menu")]

def admin_badge(user_id: int) -> str:
    """Значок супер-админа или модератора в списках."""
    if is_super_admin(user_id):
        return "👑 "
    if is_admin(user_id):
        return "Ⓜ️ "
    return ""

def generate_synthetic_user_id() -> int:
    """ID для участника "без регистрации" (занимает место без реального
    Telegram-аккаунта, например оплатил лично/наличными в обход бота) -
    отдельный убывающий счётчик (-1, -2, -3, ...), который никогда не
    пересечётся ни с реальными Telegram ID (десятизначные положительные),
    ни со вторыми профилями (тоже отрицательные, но производные от реальных
    ID - тоже десятизначные по модулю)."""
    with Database() as db:
        current = db.get_setting('next_synthetic_user_id', '0')
        next_id = int(current) - 1
        db.set_setting('next_synthetic_user_id', str(next_id))
    return next_id

def resolve_chat_id(user_id: int) -> int:
    """Второй профиль хранится с отрицательным "виртуальным" ID (см. database.py),
    но реального отдельного Telegram-чата для него нет - сообщение всегда нужно
    слать в чат владельца, то есть по абсолютному значению ID."""
    return abs(user_id)

def get_party_count() -> int:
    with Database() as db:
        count = db.get_setting('party_count', '51')
        return int(count)

def get_party_date() -> str:
    """Дата/время SCM Party. Можно поменять из админки без перезапуска бота -
    хранится в Settings, по умолчанию берётся config.PARTY_DATE."""
    with Database() as db:
        return db.get_setting('party_date', config.PARTY_DATE)

def compute_party_datetime(time_str: str, now: Optional[datetime] = None):
    """Считает АБСОЛЮТНОЕ дата-время вечеринки по строке 'ЧЧ:ММ'.

    БАГ, который это чинит: сторожевой цикл (game_reminder_watchdog) раньше на
    КАЖДОМ тике заново считал party_dt как "сегодня в ЧЧ:ММ". Если админ вводил
    время вида '01:00' вечером того же дня (вечеринка после полуночи) - party_dt
    получался уже в прошлом ОТНОСИТЕЛЬНО ТЕКУЩЕГО МОМЕНТА, и на ближайшем тике
    (в течение минуты) бот СРАЗУ отправлял "Игра окончена" и сбрасывал всех
    участников - хотя набор только что открылся и время ещё не наступило.

    Решение "сегодня или уже завтра" принимается ОДИН РАЗ, здесь, в момент
    сохранения времени - если указанный час:минута уже наступили относительно
    now, считаем, что это следующие сутки. Дальше сторожевой цикл читает уже
    готовое абсолютное время и ничего не пересчитывает - см. party_datetime."""
    m = re.match(r'^(\d{1,2}):(\d{2})$', time_str.strip()) if time_str else None
    if not m:
        return None
    now = now or datetime.now()
    candidate = now.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate

def set_party_time(db, time_str: str):
    """Сохраняет выбранное время вечеринки (из анонса или голосования) и СРАЗУ ЖЕ
    обновляет party_date этим же временем - иначе получается рассинхрон: анонс
    показывает новое время, а все уведомления участникам (подтверждение оплаты,
    поздравление гостя и т.д.) продолжают показывать старую дату/время из .env,
    потому что читают отдельную настройку party_date.

    Также считает и сохраняет АБСОЛЮТНОЕ party_datetime (см. compute_party_datetime) -
    исторически использовалось сторожевым циклом для напоминаний/автозакрытия по
    времени - те убраны (закрытие сбора теперь привязано к моменту отправки
    "Войти в игру", см. close_collection_after_invite), но party_datetime всё
    ещё может быть полезен для отображения/статистики, оставлен."""
    db.set_setting('party_time', time_str)
    db.set_setting('party_date', f"Сегодня в {time_str} (МСК)")
    party_dt = compute_party_datetime(time_str)
    db.set_setting('party_datetime', party_dt.isoformat() if party_dt else '')

def mark_collection_closed_early(db):
    """Больше ничего не делает - раньше помечала флаги сторожевого цикла
    (напоминание/автозакрытие по времени) как отработанные, чтобы не слать
    "призрачные" сообщения для уже закрытого сбора. Эти флаги/сообщения
    убраны совсем - закрытие теперь либо ручное, либо через 5 минут после
    "Войти в игру" (см. close_collection_after_invite, сам проверяет
    collection_open перед закрытием). Функция оставлена как no-op, чтобы не
    удалять её вызовы по всему коду ручного закрытия/завершения сбора."""
    pass

def mark_collection_opened(db):
    """Открывает сбор (collection_open='1') И сбрасывает достижение "Гость
    без очереди" в Clicker (ключ 'guest') всем игрокам - по просьбе: при
    каждом НОВОМ сборе привилегию гостя можно получить заново, а не один
    раз навсегда. Активация самого достижения (см. clicker_api.py,
    achievement_activate) отправляет игроку уведомление с просьбой нажать
    "🎖 Гость без очереди" в самом боте - именно там (не в кликере)
    происходит реальная проверка мест и списание баллов/назначение роли, во
    избежание рассинхрона двух копий одной и той же лимитной логики."""
    db.set_setting('collection_open', '1')
    try:
        from clicker_api import SessionLocal as ClickerSessionLocal, ClickerAchievement
        cdb = ClickerSessionLocal()
        try:
            cdb.query(ClickerAchievement).filter_by(key='guest').delete(synchronize_session=False)
            cdb.commit()
        finally:
            cdb.close()
    except Exception as e:
        logging.warning(f"Не удалось сбросить достижение 'guest' в Clicker при открытии сбора: {e}")

def get_active_payment_info() -> Dict[str, str]:
    """Возвращает актуальные реквизиты оплаты: сначала из БД (если админ их менял), иначе из .env"""
    with Database() as db:
        method = db.get_setting('payment_method', config.CURRENT_PAYMENT_METHOD)
        details = db.get_setting(f'payment_details_{method}', '')

    if not details:
        # Фолбэк на старые настройки из .env, если в БД ещё ничего не сохранено
        details = config.PAYMENT_PHONE or config.PAYMENT_ACCOUNT or ''

    method_name = config.PAYMENT_METHODS.get(method, method)
    return {
        'method': method,
        'method_name': method_name,
        'details': details or 'Не указаны'
    }

def get_min_tickets_effective() -> int:
    """Мин. билетов для донатеров - НЕЗАВИСИМАЯ настройка, не связана с количеством
    вечеринок. Если админ явно не задал значение (min_tickets_override) - используется
    дефолт 3. Меняется отдельно через «Настроить пороги»."""
    with Database() as db:
        override = db.get_setting('min_tickets_override', '')
    if override:
        try:
            return int(override)
        except ValueError:
            pass
    return 3

def get_min_ruby_effective() -> int:
    """Мин. рубинов для спонсоров - независимая настройка, аналогично билетам донатеров."""
    with Database() as db:
        override = db.get_setting('min_ruby_override', '')
    if override:
        try:
            return int(override)
        except ValueError:
            pass
    return 200

def get_max_donat() -> int:
    with Database() as db:
        val = db.get_setting('max_donat', '')
    try:
        return int(val) if val else config.MAX_DONAT
    except ValueError:
        return config.MAX_DONAT

def get_max_ruby() -> int:
    with Database() as db:
        val = db.get_setting('max_ruby', '')
    try:
        return int(val) if val else config.MAX_RUBY
    except ValueError:
        return config.MAX_RUBY

def get_max_guest() -> int:
    with Database() as db:
        val = db.get_setting('max_guest', '')
    try:
        return int(val) if val else config.MAX_GUEST
    except ValueError:
        return config.MAX_GUEST

def is_collection_test_mode() -> bool:
    """Идёт ли сейчас ТЕСТОВЫЙ сбор (см. "🧪 Тестовый сбор" в панели админа) -
    регистрация без оплаты и без чека, чтобы просто прикинуть количество
    желающих перед реальным сбором."""
    with Database() as db:
        return db.get_setting('collection_test_mode', '0') == '1'

def current_role_selection_keyboard(user_id: int = None) -> ReplyKeyboardMarkup:
    """role_selection_keyboard(), но сама читает текущие лимиты - при "Ручном
    сборе" только с одной ролью (например только дилеры) кнопка недоступной
    роли (лимит = 0) физически не показывается участнику.

    show_guest дополнительно требует, чтобы в сборе вообще были донатеры
    (max_donat > 0) - "Хочу быть гостем" не имеет смысла в сборе "только
    спонсоры": гость дополняет собой донатеров в игре, а не спонсоров.

    user_id - если передан, дополнительно проверяет баланс системы "+": при
    100+ баллах и свободных гостевых местах показывает "🎖 Гость без очереди".
    Плюс отдельный лимит - сколько мест из гостевых вообще можно занять
    за баллы (get_plus_guest_slot_limit) - если он уже выбран весь, кнопка
    не показывается, даже если общие гостевые места ещё свободны (они
    зарезервированы под обычных гостей)."""
    show_guest_no_queue = False
    if user_id is not None and get_max_guest() > 0 and not is_collection_test_mode():
        chat_id = get_shared_e_balance_chat_id()
        if chat_id:
            with Database() as db:
                points = db.get_user_plus_total(chat_id, user_id)
                current_guest_count = len(db.get_participants_by_role(ParticipantRole.GUEST))
                plus_guest_used = len([p for p in db.get_participants_by_role(ParticipantRole.GUEST) if p.guest_via_plus])
            show_guest_no_queue = (
                points >= get_plus_redeem_cost()
                and current_guest_count < get_max_guest()
                and plus_guest_used < get_plus_guest_slot_limit()
            )
    return Keyboards.role_selection_keyboard(
        show_donat=get_max_donat() > 0,
        show_ruby=get_max_ruby() > 0,
        show_guest=get_max_guest() > 0 and get_max_donat() > 0,
        show_guest_no_queue=show_guest_no_queue
    )

def get_activity_module_enabled() -> bool:
    """Включён ли модуль активности (капча + трекинг + автокик) - настройка в
    базе, можно переключать на лету кнопкой в админке, без переразвёртывания
    бота. Если ещё ни разу не переключали - берётся дефолт из .env."""
    with Database() as db:
        val = db.get_setting('activity_module_enabled', '')
    if val == '':
        return config.ACTIVITY_MODULE_ENABLED
    return val == '1'

def set_activity_module_enabled(enabled: bool):
    with Database() as db:
        db.set_setting('activity_module_enabled', '1' if enabled else '0')


def get_max_tickets() -> int:
    """Общий лимит билетов для донатеров - НЕЗАВИСИМАЯ настройка, не путать с
    max_donat (это лимит МЕСТ/людей-донатеров, а не билетов - один донатер
    может купить больше одного билета). Если явно не задано - по умолчанию
    берём столько же, сколько мест донатерам (1 билет на человека), дальше
    админ меняет отдельно через «Настроить пороги»."""
    with Database() as db:
        val = db.get_setting('max_tickets', '')
    try:
        return int(val) if val else get_max_donat()
    except ValueError:
        return get_max_donat()

def get_price_per_ticket() -> int:
    """Цена одного билета - раньше была захардкожена в .env (PRICE_PER_TICKET)
    и её нельзя было менять без переразвёртывания бота. Теперь это независимая
    настройка, спрашивается в мастере «Авторежим» и хранится в Settings; если явно
    не задана - используется значение из .env как запасной вариант."""
    with Database() as db:
        val = db.get_setting('price_per_ticket', '')
    try:
        return int(val) if val else config.PRICE_PER_TICKET
    except ValueError:
        return config.PRICE_PER_TICKET

_collection_two_slots_update_lock = asyncio.Lock()


def format_collection_two_capacity_message(snapshot: dict) -> str:
    """Second-collection public scoreboard. Reservations are not approvals."""
    if snapshot.get("slot") != 2:
        raise ValueError("Недопустимый сбор для табло мест")
    dealers, sponsors = snapshot["donat"], snapshot["ruby"]
    tickets, guests = snapshot["tickets"], snapshot["guest"]

    def role_line(icon, name, row):
        status = "мест нет" if row["free"] == 0 else f"свободно {row['free']}"
        return (f"{icon} {name}: занято {row['occupied']}/{row['limit']} "
                f"(подтверждено {row['confirmed']}, ожидают {row['unconfirmed']}; {status})")

    ticket_free = "билетов нет" if tickets["free"] == 0 else f"осталось {tickets['free']}"
    lines = [
        "🔵 СВОБОДНЫЕ МЕСТА SCM PARTY — СБОР №2",
        "━━━━━━━━━━━━━━━━━━━━━━",
        role_line("🎟", "Дилеры", dealers),
        (f"🎫 Билеты: заявлено {tickets['registered']}/{tickets['limit']}, "
         f"докупки на проверке/в ожидании: {tickets['pending_topups']} ({ticket_free})"),
        role_line("💎", "Спонсоры", sponsors),
        f"💎 Заявлено алмазов: {snapshot['diamonds_registered']}",
        (f"🎲 Гости: подтверждено {guests['confirmed']}/{guests['limit']}, "
         f"ожидают выбора {guests['candidates']}"),
        "",
        "Место дилера/спонсора резервируется при вводе количества — "
        "ещё до отправки и подтверждения чека.",
    ]
    return "\n".join(lines)


async def update_collection_two_slots_message(bot) -> bool:
    """Publish live slot-2 counts in its own topic, replacing only its old board.

    Never mutates application records or touches the first collection's message.
    A failed Telegram request cannot roll back successful paid registrations.
    """
    async with _collection_two_slots_update_lock:
        try:
            with Database() as db:
                snapshot = db.get_collection_two_capacity()
                raw = db.get_setting("collection_two_slots_message", "")
        except Exception:
            logger.exception("Не удалось получить свободные места сбора №2")
            return False
        if snapshot.get("status") != "open":
            try:
                previous = json.loads(raw or "{}")
                if not isinstance(previous, dict):
                    previous = {}
            except (TypeError, ValueError):
                previous = {}
            old_chat, old_id = previous.get("chat_id"), previous.get("message_id")
            if type(old_chat) is int and type(old_id) is int and old_id > 0:
                try:
                    await asyncio.wait_for(bot.delete_message(old_chat, old_id), timeout=12)
                except Exception:
                    logger.warning("Не удалось удалить табло завершённого сбора №2", exc_info=True)
                    return False
                try:
                    with Database() as db:
                        slot = db.get_collection_slot(2)
                        if (slot and slot.status != "open"
                                and db.get_setting("collection_two_slots_message", "") == raw):
                            db.set_setting("collection_two_slots_message", "")
                except Exception:
                    logger.exception("Не удалось очистить ID старого табло №2")
                    return False
            return True
        chat_id, topic_id = snapshot.get("chat_id"), snapshot.get("topic_id")
        if not chat_id or not topic_id:
            logger.warning("Для табло мест сбора №2 не привязан топик")
            return False
        try:
            old = json.loads(raw or "{}")
            if not isinstance(old, dict):
                old = {}
        except (ValueError, TypeError):
            old = {}
        try:
            sent = await asyncio.wait_for(
                bot.send_message(
                    chat_id, format_collection_two_capacity_message(snapshot),
                    message_thread_id=topic_id, parse_mode=None,
                ),
                timeout=12,
            )
        except Exception:
            logger.exception("Не удалось опубликовать табло мест сбора №2")
            return False
        try:
            with Database() as db:
                current = db.get_collection_slot(2)
                if current and current.status == "open" and (
                    current.chat_id, current.topic_id) == (chat_id, topic_id):
                    db.set_setting("collection_two_slots_message", json.dumps({
                        "chat_id": chat_id, "topic_id": topic_id,
                        "message_id": sent.message_id,
                    }))
                else:
                    # A new collection may have started during Telegram send.
                    # Do not overwrite its board pointer with stale content.
                    return False
        except Exception:
            logger.exception("Не удалось запомнить табло мест сбора №2")
            return False
        prev_id = old.get("message_id")
        if (type(prev_id) is int and prev_id > 0
                and old.get("chat_id") == chat_id
                and old.get("topic_id") == topic_id
                and prev_id != sent.message_id):
            try:
                await bot.delete_message(chat_id, prev_id)
            except Exception:
                logger.warning("Не удалось удалить старое табло №2 %s", prev_id)
        return True


_party_slots_update_lock = asyncio.Lock()

async def update_party_slots_message(bot):
    """Надёжно переопубликовывает актуальные остатки в Party-топике.

    Обновления сериализованы lock-ом: если два чека подтверждаются почти
    одновременно, второе обновление ждёт первое и пересчитывает уже свежую БД.
    Сначала публикуется НОВОЕ сообщение, затем удаляется старое — поэтому
    временная ошибка Telegram больше не оставит топик вообще без табло.
    """
    async with _party_slots_update_lock:
        chat_id = get_welcome_chat_id()
        topic_id = get_welcome_topic_id()
        if not chat_id:
            logger.warning("Не обновлены свободные места: welcome_chat_id не настроен")
            return False

        with Database() as db:
            collection_open = db.get_setting('collection_open', '0') == '1'
            old_message_id = db.get_setting('slots_message_id', '')

        if not collection_open:
            if old_message_id:
                try:
                    await bot.delete_message(chat_id, int(old_message_id))
                except Exception as e:
                    logger.debug(f"Не удалось удалить старое сообщение о местах при закрытии сбора: {e}")
                with Database() as db:
                    db.set_setting('slots_message_id', '')
            return True

        with Database() as db:
            participants = db.get_all_participants()

        donat_count = len([p for p in participants if p.role == ParticipantRole.DONAT])
        ruby_count = len([p for p in participants if p.role == ParticipantRole.RUBY])

        donat_pending_rows = [
            p for p in participants
            if p.role == ParticipantRole.PENDING
            and p.pending_role == ParticipantRole.DONAT
            and p.receipt_status == 'pending'
        ]
        ruby_pending_rows = [
            p for p in participants
            if p.role == ParticipantRole.PENDING
            and p.pending_role == ParticipantRole.RUBY
            and p.receipt_status == 'pending'
        ]
        donat_pending = len(donat_pending_rows)
        ruby_pending = len(ruby_pending_rows)

        max_donat = get_max_donat()
        max_ruby = get_max_ruby()
        max_tickets = get_max_tickets()

        confirmed_tickets = sum(int(p.tickets or 0) for p in participants if p.role == ParticipantRole.DONAT)
        pending_tickets = sum(int(p.pending_tickets or 0) for p in donat_pending_rows)
        occupied_tickets = confirmed_tickets + pending_tickets

        def slots_line(emoji, label, confirmed, pending, mx, empty_word="мест"):
            occupied = confirmed + pending
            left = max(mx - occupied, 0)
            status = f"осталось {left}" if left > 0 else f"{empty_word} нет"
            pending_note = f", на проверке {pending}" if pending > 0 else ""
            return f"{emoji} *{label}:* {confirmed}/{mx}{pending_note} ({status})"

        def tickets_line():
            left = max(max_tickets - occupied_tickets, 0)
            status = f"осталось {left}" if left > 0 else "билетов нет"
            pending_note = f", на проверке {pending_tickets}" if pending_tickets > 0 else ""
            return f"🎫 *Билетов:* {confirmed_tickets}/{max_tickets}{pending_note} ({status})"

        lines = []
        if max_donat > 0:
            lines.append(slots_line('💰', 'Дилеры', donat_count, donat_pending, max_donat))
            lines.append(tickets_line())
        if max_ruby > 0:
            lines.append(slots_line('💎', 'Спонсоры', ruby_count, ruby_pending, max_ruby))

        text = (
            "📊 *СВОБОДНЫЕ МЕСТА SCM PARTY* 📊\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"
            + (f"🕺 *Вечеринок:* {get_party_count()}\n\n" if max_donat > 0 else "")
            + "\n".join(lines)
        )

        # ВАЖНО: сначала отправляем новое, а старое удаляем только после
        # успешной публикации. Иначе любой timeout Telegram оставлял топик
        # без актуального сообщения.
        try:
            sent = await asyncio.wait_for(
                bot.send_message(
                    chat_id,
                    text,
                    message_thread_id=topic_id,
                    parse_mode="Markdown"
                ),
                timeout=12
            )
        except TelegramRetryAfter as e:
            try:
                await asyncio.sleep(float(e.retry_after) + 0.3)
                sent = await asyncio.wait_for(
                    bot.send_message(
                        chat_id,
                        text,
                        message_thread_id=topic_id,
                        parse_mode="Markdown"
                    ),
                    timeout=12
                )
            except Exception as retry_error:
                logger.exception("Не удалось переопубликовать свободные места после RetryAfter: %s", retry_error)
                return False
        except Exception as e:
            logger.exception(
                "Не удалось переопубликовать свободные места в Party-топик chat=%s topic=%s: %s",
                chat_id, topic_id, e
            )
            return False

        with Database() as db:
            db.set_setting('slots_message_id', str(sent.message_id))

        if old_message_id and str(old_message_id) != str(sent.message_id):
            try:
                await bot.delete_message(chat_id, int(old_message_id))
            except Exception as e:
                logger.debug(f"Не удалось удалить предыдущее сообщение о местах {old_message_id}: {e}")

        logger.info(
            "Свободные места обновлены: chat=%s topic=%s message=%s; dealers=%s+%s/%s; tickets=%s+%s/%s; sponsors=%s+%s/%s",
            chat_id, topic_id, sent.message_id,
            donat_count, donat_pending, max_donat,
            confirmed_tickets, pending_tickets, max_tickets,
            ruby_count, ruby_pending, max_ruby
        )
        return True

async def notify_guests_selected(bot, confirmed_ids: list, source: str):
    """Общий хвост для обоих способов выбора гостей (авто-рандомайзер И
    ручная вставка списка админом) - объявление в группу, личное поздравление
    каждому выбранному гостю, финальный список + кнопка "Пригласить в игру"
    всем админам. source - "рандомайзер" или "ручной список", только для
    текста сообщений."""
    with Database() as db:
        eligible = db.get_eligible_participants()
        donat_list = [(p.name, p.username) for p in eligible if p.role == ParticipantRole.DONAT]
        ruby_list = [(p.name, p.username) for p in eligible if p.role == ParticipantRole.RUBY]
        guest_list = [(p.name, p.username) for p in eligible if p.role == ParticipantRole.GUEST]
        chosen_names = [p.name for p in eligible if p.user_id in confirmed_ids]
        max_guest = get_max_guest()

    for uid in confirmed_ids:
        try:
            await bot.send_message(
                resolve_chat_id(uid),
                "🎉 *ПОЗДРАВЛЯЕМ!*\n\n"
                "Вы стали гостем SCM Party! 🎲\n"
                f"📅 {get_party_date()}\n\n"
                "🔥 Ждём вас на вечеринке!",
                parse_mode="Markdown"
            )
        except Exception as e:
            logger.warning(f"Не удалось уведомить гостя {uid} ({source}): {e}")

    welcome_chat_id = get_welcome_chat_id()
    if welcome_chat_id and chosen_names:
        try:
            names_block = "\n".join(f"🎲 {sanitize_text(n)}" for n in chosen_names)
            await bot.send_message(
                welcome_chat_id,
                f"🎉 *Гостевые места разыграны!*\n\n{names_block}\n\n"
                "Поздравляем, ждём вас на вечеринке! 🔥",
                message_thread_id=get_welcome_topic_id(),
                parse_mode="Markdown"
            )
        except Exception as e:
            logger.warning(f"Не удалось объявить выбранных гостей в группе: {e}")

    def fmt(rows):
        if not rows:
            return "_никого_"
        lines = []
        for name, username in rows:
            line = f"• {sanitize_text(name)}"
            if username:
                line += f" (@{sanitize_text(username)})"
            lines.append(line)
        return "\n".join(lines)

    source_label = "АВТОМАТИЧЕСКИ (РАНДОМАЙЗЕР)" if source == "рандомайзер" else "ПО ВАШЕМУ СПИСКУ"
    admin_text = (
        f"🎰 *ГОСТИ ВЫБРАНЫ {source_label}!*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"Донатеры и спонсоры заполнены - {len(confirmed_ids)} гостевых мест "
        f"из {max_guest}.\n\n"
        f"💰 *Донатеры ({len(donat_list)}):*\n{fmt(donat_list)}\n\n"
        f"💎 *Спонсоры ({len(ruby_list)}):*\n{fmt(ruby_list)}\n\n"
        f"🎲 *Гости ({len(guest_list)}):*\n{fmt(guest_list)}\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "🎮 *Кнопка «Пригласить в игру» ниже:* выберите (или впишите вручную) "
        "собирателя - главного по сбору, кто первым заходит в игру и всех "
        "принимает. Его данные и ссылка «Войти в игру» уйдут всем участникам "
        "лично и отдельным сообщением в группу."
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎮 Пригласить в игру", callback_data="admin_invite")]
    ])
    for admin_id_str in get_all_admin_ids():
        admin_id = int(admin_id_str)
        try:
            await bot.send_message(admin_id, admin_text, reply_markup=kb, parse_mode="Markdown")
        except Exception as e:
            logger.warning(f"Не удалось уведомить админа {admin_id} о выбранных гостях: {e}")

    if confirmed_ids:
        await update_party_slots_message(bot)

async def maybe_trigger_auto_randomizer(bot):
    """Как только места И донатеров, И спонсоров заполнились ВПЕРВЫЕ за
    текущий сбор:
    - если в мастере «Авторежим»/«Ручной сбор» включили рандомайзер гостей
      (auto_randomizer_enabled) - автоматически разыгрывает гостевые места
      среди тех, кто уже написал боту и ждёт роли (⏳ «Ожидают выбора роли»);
    - если НЕ включили - вместо этого шлёт админам кнопку "📋 Скиньте список
      гостей" (см. admin_manual_guest_list_start) для ручного ввода списка.
    В обоих случаях дальше - общий хвост notify_guests_selected() (объявление
    в группу, личные поздравления, финальный список + "Пригласить в игру").

    Срабатывает максимум один раз за сбор - флаг 'randomizer_triggered' сбрасывается
    заново при каждой публикации нового автосбора (см. admin_auto_mode_confirm)."""
    with Database() as db:
        already = db.get_setting('randomizer_triggered', '0') == '1'
        if already:
            return

        donat_count = len(db.get_participants_by_role(ParticipantRole.DONAT))
        ruby_count = len(db.get_participants_by_role(ParticipantRole.RUBY))
        max_d = get_max_donat()
        max_r = get_max_ruby()
        if donat_count < max_d or ruby_count < max_r:
            return  # места ещё не все заняты - рано

        enabled = db.get_setting('auto_randomizer_enabled', '0') == '1'
        db.set_setting('randomizer_triggered', '1')

        if not enabled:
            # БАГ, который это чинит: раньше pending_count/available считались по
            # ВСЕМ, кто просто ещё не выбрал роль - включая тех, кто на самом
            # деле не в игре или не хочет участвовать вообще. Теперь только
            # среди тех, кто сам явно нажал "🎲 Хочу быть гостем" (is_guest=True).
            pending_count = len([p for p in db.get_participants_by_role(ParticipantRole.PENDING) if p.is_guest])

        if enabled:
            max_guest = get_max_guest()
            current_guest_count = len(db.get_participants_by_role(ParticipantRole.GUEST))
            free_slots = max_guest - current_guest_count
            available = [p for p in db.get_participants_by_role(ParticipantRole.PENDING) if p.is_guest]

            confirmed_ids = []
            if free_slots > 0 and available:
                pick_count = min(free_slots, len(available))
                chosen = random.sample(available, pick_count)
                for p in chosen:
                    try:
                        db.assign_primary_guest(p.user_id)
                    except ValueError:
                        continue
                    confirmed_ids.append(p.user_id)

    if not enabled:
        welcome_chat_id = get_welcome_chat_id()
        if welcome_chat_id:
            try:
                await bot.send_message(
                    welcome_chat_id,
                    "🎰 *Дилеры и спонсоры в сборе!*",
                    message_thread_id=get_welcome_topic_id(),
                    parse_mode="Markdown"
                )
            except Exception as e:
                logger.warning(f"Не удалось объявить заполнение мест в группе: {e}")

        text = (
            "📋 *МЕСТА ДИЛЕРОВ И СПОНСОРОВ ЗАПОЛНЕНЫ*\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "Рандомайзер гостей не подключён для этого сбора - выберите "
            "гостей сами и пришлите список.\n\n"
            f"Кандидатов (⏳ ожидают роли): {pending_count}\n\n"
            "Нажмите кнопку ниже, чтобы прислать список."
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="📋 Скиньте список гостей", callback_data="admin_manual_guest_list_start")]
        ])
        for admin_id_str in get_all_admin_ids():
            admin_id = int(admin_id_str)
            try:
                await bot.send_message(admin_id, text, reply_markup=kb, parse_mode="Markdown")
            except Exception as e:
                logger.warning(f"Не удалось предложить ручной список гостей админу {admin_id}: {e}")
        return

    welcome_chat_id = get_welcome_chat_id()
    if welcome_chat_id:
        try:
            await bot.send_message(
                welcome_chat_id,
                "🎰 *Дилеры и спонсоры в сборе - запускается рандомайзер на гостей!*",
                message_thread_id=get_welcome_topic_id(),
                parse_mode="Markdown"
            )
        except Exception as e:
            logger.warning(f"Не удалось объявить запуск рандомайзера в группе: {e}")

    await notify_guests_selected(bot, confirmed_ids, source="рандомайзер")

def get_party_info() -> Dict:
    with Database() as db:
        party_count = get_party_count()
        min_tickets = get_min_tickets_effective()
        min_ruby = get_min_ruby_effective()

        donat_count = len(db.get_participants_by_role(ParticipantRole.DONAT))
        ruby_count = len(db.get_participants_by_role(ParticipantRole.RUBY))
        guest_count = len(db.get_participants_by_role(ParticipantRole.GUEST))
        total_participants = donat_count + ruby_count

        return {
            'party_count': party_count,
            'min_tickets': min_tickets,
            'min_ruby': min_ruby,
            'total_donat': donat_count,
            'total_ruby': ruby_count,
            'total_guest': guest_count,
            'total_participants': total_participants,
            'max_donat': get_max_donat(),
            'max_ruby': get_max_ruby()
        }

def validate_nickname(nickname: str) -> bool:
    # Только английские буквы и цифры (без подчёркивания - оно ломает Markdown-разметку Telegram)
    pattern = r'^[a-zA-Z0-9]{2,30}$'
    return bool(re.match(pattern, nickname))

def validate_tag(tag: str) -> bool:
    # Только английские буквы и цифры (без подчёркивания - оно ломает Markdown-разметку Telegram)
    pattern = r'^[a-zA-Z0-9]{2,20}$'
    return bool(re.match(pattern, tag))

# Парсер строк вида "+ник Kriss_Goldman  тег 6d8t9" из темы "Ники и теги" - первичная регистрация
# Ник разрешён с пробелами (например "dhhd Анонс") - берём всё до слова "тег" нежадно
NICKNAME_TAG_PATTERN = re.compile(r'\+\s*ник\s+(.+?)\s+тег\s*:?\s*(\S+)', re.IGNORECASE)
# "*ник Kriss_Goldman  тег 6d8t9" - смена ника/тега: старое сообщение в теме удаляется, новое сохраняется
NICKNAME_TAG_CHANGE_PATTERN = re.compile(r'\*\s*ник\s+(.+?)\s+тег\s*:?\s*(\S+)', re.IGNORECASE)

# Паттерн проверки времени в формате ЧЧ:ММ
TIME_HHMM_PATTERN = re.compile(r'^([01]?\d|2[0-3]):([0-5]\d)$')

def get_nickname_chat_id() -> Optional[int]:
    """chat_id 'комнаты', откуда бот читает +ник/*ник. Если админ привязал отдельную
    комнату через кнопку 'Привязка к комнате' - берём её, иначе используем основную
    группу (REQUIRED_CHAT_ID из .env), как было раньше."""
    with Database() as db:
        val = db.get_setting('nickname_chat_id', '')
    if val:
        try:
            return int(val)
        except ValueError:
            pass
    return config.REQUIRED_CHAT_ID_INT

def get_nickname_topic_id() -> int:
    """id темы (топика) внутри комнаты, откуда бот читает +ник/*ник."""
    with Database() as db:
        val = db.get_setting('nickname_topic_id', '')
    if val:
        try:
            return int(val)
        except ValueError:
            pass
    return config.NICKNAME_TOPIC_ID

def get_required_chat_id():
    """chat_id группы, подписку на которую бот требует для использования (шлюз @require_subscription).
    Если админ поменял её через 'Изменить группу подписки' - берём override, иначе REQUIRED_CHAT_ID из .env."""
    with Database() as db:
        override = db.get_setting('required_chat_id', '')
    if override:
        try:
            return int(override)
        except ValueError:
            return override
    return config.REQUIRED_CHAT_ID_INT or config.REQUIRED_CHAT_ID or None

def get_required_chat_link() -> str:
    """Ссылка обязательной группы.
    Если админ явно привязал группу только по ID, ссылка может быть пустой:
    в этом случае НЕ подставляем старую ссылку из .env."""
    with Database() as db:
        link = db.get_setting('required_chat_link', '')
        link_disabled = db.get_setting('required_chat_link_disabled', '')
    if link_disabled == '1':
        return ''
    return link or config.REQUIRED_CHAT_LINK

def get_required_chat_name() -> str:
    """Название обязательной группы с учётом ручной привязки."""
    with Database() as db:
        name = db.get_setting('required_chat_name', '')
    return name or config.REQUIRED_CHAT_NAME

def get_welcome_chat_id() -> Optional[int]:
    """chat_id комнаты, куда бот отправляет приветствие. Если привязана отдельная
    комната кнопкой 'Комната приветствия' - используем её, иначе - основную группу."""
    with Database() as db:
        val = db.get_setting('welcome_chat_id', '')
    if val:
        try:
            return int(val)
        except ValueError:
            pass
    return config.REQUIRED_CHAT_ID_INT

def get_welcome_topic_id() -> Optional[int]:
    """id темы для отправки приветствия."""
    with Database() as db:
        val = db.get_setting('welcome_topic_id', '')
    if val:
        try:
            return int(val)
        except ValueError:
            pass
    return config.TOPIC_ID

def get_collection_two_topic() -> tuple:
    """Read slot 2 from the authoritative configuration, not two stale keys."""
    with Database() as db:
        slot = db.get_collection_slot(2)
        if slot is not None:
            return (slot.chat_id, slot.topic_id)
        # Older versions stored room binding only in Settings.
        chat_raw = db.get_setting('collection_two_chat_id', '')
        topic_raw = db.get_setting('collection_two_topic_id', '')
    try:
        return (int(chat_raw), int(topic_raw)) if chat_raw and topic_raw else (None, None)
    except (ValueError, TypeError):
        return None, None


def get_broadcast_pin_chat_id() -> Optional[int]:
    """chat_id темы, куда ВСЕГДА дублируются 📣 Рассылка и 🔄 Рассылка
    обновлений - отдельно от welcome_chat_id (основная группа/приветствия) и
    от рассылки лично каждому. По умолчанию - основной чат SCM Party
    (-1003786224111), перепривязывается через "Привязка к группе" -> "📌
    Привязка чата рассылок"."""
    with Database() as db:
        val = db.get_setting('broadcast_pin_chat_id', '')
    if val:
        try:
            return int(val)
        except ValueError:
            pass
    return -1003786224111

def get_broadcast_pin_topic_id() -> int:
    with Database() as db:
        val = db.get_setting('broadcast_pin_topic_id', '')
    if val:
        try:
            return int(val)
        except ValueError:
            pass
    return 327246

def get_giveaway_chat_id() -> Optional[int]:
    """chat_id топика для розыгрыша - привязывается через "👑 Супер админ панель" ->
    "👥 Привязка к группе" -> "🎁 Привязка топика (розыгрыш)" (тот же общий
    механизм, что и у остальных привязок - см. ROOM_BINDING_KINDS)."""
    with Database() as db:
        val = db.get_setting('giveaway_chat_id', '')
    if val:
        try:
            return int(val)
        except ValueError:
            pass
    return None

def get_giveaway_topic_id() -> Optional[int]:
    with Database() as db:
        val = db.get_setting('giveaway_topic_id', '')
    if val:
        try:
            return int(val)
        except ValueError:
            pass
    return None

def get_plus_points_chat_id() -> Optional[int]:
    """chat_id темы, где работает система "Е"/"E" - привязывается через
    "👑 Супер админ панель" -> "👥 Привязка к группе" -> "⭐️ Привязка топика
    (Е-баллы)" (тот же общий механизм, что и у остальных привязок - см.
    ROOM_BINDING_KINDS). Если не привязано - система работает в общем чате
    привязанной группы (get_welcome_chat_id), без ограничения по теме."""
    with Database() as db:
        val = db.get_setting('plus_points_chat_id', '')
    if val:
        try:
            return int(val)
        except ValueError:
            pass
    return None

def get_plus_points_topic_id() -> Optional[int]:
    with Database() as db:
        val = db.get_setting('plus_points_topic_id', '')
    if val:
        try:
            return int(val)
        except ValueError:
            pass
    return None


async def send_broadcast_pin_copy(bot, text: str, photo: str = None, video: str = None, document: str = None):
    """Дублирует рассылку/обновление в закреплённый топик (см.
    get_broadcast_pin_chat_id/topic_id) - предыдущее сообщение там ВСЕГДА
    удаляется перед отправкой нового (в этом топике должно быть только самое
    свежее объявление, не копиться история). Отправляет напрямую (не через
    send_broadcast_message) - нужен именно объект отправленного сообщения
    (message_id), чтобы было что удалить в следующий раз, а
    send_broadcast_message/send_freeform_text_safe возвращают только bool
    (их использует много других мест, менять их сигнатуру ради этой одной
    фичи не стоит)."""
    chat_id = get_broadcast_pin_chat_id()
    topic_id = get_broadcast_pin_topic_id()
    if not chat_id:
        return

    caption = text if text and len(text) <= CAPTION_LIMIT else None
    followup_text = text if (text and len(text) > CAPTION_LIMIT) else None
    sent = None

    try:
        if photo:
            try:
                sent = await bot.send_photo(chat_id, photo, caption=caption, parse_mode="Markdown" if caption else None, message_thread_id=topic_id)
            except Exception:
                sent = await bot.send_photo(chat_id, photo, caption=caption, message_thread_id=topic_id)
        elif video:
            try:
                sent = await bot.send_video(chat_id, video, caption=caption, parse_mode="Markdown" if caption else None, message_thread_id=topic_id)
            except Exception:
                sent = await bot.send_video(chat_id, video, caption=caption, message_thread_id=topic_id)
        elif document:
            try:
                sent = await bot.send_document(chat_id, document, caption=caption, parse_mode="Markdown" if caption else None, message_thread_id=topic_id)
            except Exception:
                sent = await bot.send_document(chat_id, document, caption=caption, message_thread_id=topic_id)
        else:
            try:
                sent = await bot.send_message(chat_id, text, parse_mode="Markdown", message_thread_id=topic_id)
            except Exception:
                sent = await bot.send_message(chat_id, text, message_thread_id=topic_id)

        if followup_text:
            try:
                await bot.send_message(chat_id, followup_text, parse_mode="Markdown", message_thread_id=topic_id)
            except Exception:
                await bot.send_message(chat_id, followup_text, message_thread_id=topic_id)
    except Exception as e:
        logger.warning(f"Не удалось продублировать рассылку в закреплённый топик: {e}")
        return

    with Database() as db:
        old_msg_id = db.get_setting('broadcast_pin_last_message_id', '')
        if sent:
            db.set_setting('broadcast_pin_last_message_id', str(sent.message_id))

    # Новое сообщение уже отправлено (и уже сохранено как "последнее") -
    # только теперь удаляем старое: тот же безопасный порядок "сначала
    # отправить, потом удалить", что и везде в этом боте (см. "Грабли" в
    # README) - иначе в топике на миг не осталось бы вообще ничего.
    if old_msg_id and sent:
        try:
            await bot.delete_message(chat_id, int(old_msg_id))
        except Exception:
            pass

def get_topic_link(topic_id: int) -> Optional[str]:
    """
    Строит корректную ссылку на конкретную тему (топик) в группе.

    Для приватных супергрупп (без публичного @username, как у большинства
    закрытых чатов) обычная инвайт-ссылка + "/topic_id" НЕ работает.
    Нужен специальный формат: https://t.me/c/<числовой_id_без_-100>/<topic_id>
    """
    chat_id_str = str(get_nickname_chat_id()) if get_nickname_chat_id() else None
    if chat_id_str and chat_id_str.startswith('-100'):
        internal_id = chat_id_str[4:]
        return f"https://t.me/c/{internal_id}/{topic_id}"

    # Фолбэк: если группа публичная (есть @username в ссылке) - обычный формат тоже работает
    if config.REQUIRED_CHAT_LINK:
        return f"{config.REQUIRED_CHAT_LINK.rstrip('/')}/{topic_id}"

    return None

# ===== СОСТОЯНИЯ =====

class CollectionTwoQuantityStates(StatesGroup):
    waiting_quantity = State()


class RegistrationStates(StatesGroup):
    waiting_choice = State()
    waiting_ruby_amount = State()
    waiting_ticket_count = State()
    waiting_receipt = State()
    waiting_topup_donat_amount = State()
    waiting_update_ruby_amount = State()
    waiting_second_profile_nickname = State()
    waiting_second_profile_tag = State()
    waiting_change_nickname = State()
    waiting_change_tag = State()
    waiting_usercol_time_options = State()
    waiting_usercol_vote_duration = State()
    waiting_usercol_max_participants = State()
    waiting_usercol_ruby_amount = State()
    waiting_usercol_receipt = State()

class AdminStates(StatesGroup):
    waiting_edit_announce = State()
    waiting_announce_time = State()
    waiting_broadcast_text = State()
    waiting_broadcast_text_after_media = State()
    waiting_update_broadcast_text = State()
    waiting_external_user_id = State()
    waiting_invite_by_id = State()
    waiting_guest_winners_paste = State()
    waiting_invite_manual_nick = State()
    waiting_invite_manual_tag = State()
    waiting_manual_guest_list = State()
    waiting_external_nickname = State()
    waiting_external_tag = State()
    waiting_external_amount = State()
    waiting_topup_target = State()
    waiting_topup_target_amount = State()
    waiting_topup_noreg_amount = State()
    waiting_complete_captcha = State()
    waiting_close_captcha = State()
    waiting_reset_password = State()
    waiting_auto_announce = State()
    waiting_auto_time = State()
    waiting_auto_payment_phone = State()
    waiting_auto_payment_bank = State()
    waiting_auto_payment_comment = State()
    waiting_auto_max_donat = State()
    waiting_auto_max_tickets = State()
    waiting_auto_min_tickets = State()
    waiting_auto_price_per_ticket = State()
    waiting_auto_max_ruby = State()
    waiting_auto_min_ruby = State()
    waiting_auto_max_guest = State()
    waiting_auto_party_count = State()
    waiting_edit_settings = State()
    # ----- Ручной сбор (дилеры/спонсоры/оба, вручную настроенные пороги) -----
    waiting_manual_announce = State()
    waiting_manual_time = State()
    waiting_manual_payment_phone = State()
    waiting_manual_payment_bank = State()
    waiting_manual_payment_comment = State()
    waiting_manual_party_count = State()
    waiting_manual_price_per_ticket = State()
    waiting_manual_max_donat = State()
    waiting_manual_max_tickets = State()
    waiting_manual_min_tickets = State()
    waiting_manual_max_ruby = State()
    waiting_manual_min_ruby = State()
    waiting_manual_max_guest = State()
    waiting_add_participant = State()
    waiting_invite_collector_search = State()  # "Пригласить в игру" - поиск собирателя по ID/тегу
    waiting_set_thresholds = State()  # общий редактор числовых порогов/лимитов (см. admin_edit_thresholds)
    waiting_set_party_count = State()
    waiting_edit_payment = State()
    waiting_edit_payment_bank = State()
    waiting_invite_message = State()
    waiting_guest_random_count = State()
    waiting_room_binding = State()
    waiting_required_chat_edit = State()
    waiting_addcol_tag = State()
    waiting_addcol_amount = State()
    waiting_announcement_edit = State()
    waiting_add_admin_id = State()
    waiting_plus_reset_target = State()
    waiting_plus_reset_reason = State()
    waiting_plus_redeem_cost = State()
    waiting_plus_guest_ratio = State()
    waiting_plus_guest_extra = State()
    waiting_salary_add_target = State()
    waiting_salary_amount = State()
    waiting_admin_send_target = State()
    waiting_admin_send_amount = State()
    waiting_admin_send_comment = State()
    waiting_delete_participant_search = State()
    waiting_bot_user_search = State()
    waiting_admin_directory_search = State()
    waiting_plus_amount_or_reason = State()
    waiting_import_json = State()

class GiveawayStates(StatesGroup):
    """Мастер создания розыгрыша (админ) + покупка билетов розыгрыша
    (обычный участник) - отдельная группа состояний, задействует оба типа
    пользователей."""
    waiting_media = State()
    waiting_description = State()
    waiting_day = State()
    waiting_month = State()
    waiting_year = State()
    waiting_time = State()
    waiting_payment_phone = State()
    waiting_payment_bank = State()
    waiting_payment_comment = State()
    waiting_total_tickets = State()
    waiting_min_tickets = State()
    waiting_raffle_threshold = State()
    # ----- покупка билетов участником -----
    waiting_buy_tickets_amount = State()
    waiting_buy_receipt_photo = State()
    # ----- ручное добавление админом -----
    waiting_manual_add_nick = State()
    waiting_manual_add_tag = State()
    waiting_manual_add_tickets = State()

router = Router()
router.message.filter(F.chat.type == "private")
router.callback_query.filter(F.message.chat.type == "private")

# Отдельный роутер ТОЛЬКО для сообщений из группы (тема "Ники и теги").
# Нужен отдельно, потому что у основного router все .message()-хендлеры
# ограничены личными чатами (см. фильтр выше) - без этого разделения
# ЛЮБОЙ участник группы мог бы вызвать /admin, /profile или кнопки меню
# прямо в общем чате, и бот ответил бы туда же, раскрыв личные данные
# или админ-панель всей группе.
group_router = Router()

# ВРЕМЕННЫЙ диагностический роутер - ловит ВСЁ, что не поймали остальные роутеры,
# и пишет в лог что именно это было. Нужен для отладки "кнопки не отвечают".
# Подключается ПОСЛЕДНИМ в bot.py/server.py.
debug_router = Router()

class BlockedUserMiddleware(BaseMiddleware):
    """Prevent blocked Telegram users from using SCM commands/callbacks."""
    async def __call__(self, handler, event, data):
        user = getattr(event, 'from_user', None)
        if not user or user.is_bot:
            return await handler(event, data)
        # Group chatter is extremely frequent: check the ban only when a
        # message attempts a nickname registration. Private events and all
        # Telegram callback actions must always be checked.
        if isinstance(event, Message) and event.chat.type != "private":
            if not event.text or not (
                NICKNAME_TAG_PATTERN.search(event.text)
                or NICKNAME_TAG_CHANGE_PATTERN.search(event.text)
                or re.match(r"^\s*[+*]\s*ник\b", event.text, re.IGNORECASE)
                or re.fullmatch(r"\s*-\s*ник\s*", event.text, re.IGNORECASE)
                or re.match(r"\s*/delete_me(?:@\w+)?(?:\s|$)", event.text, re.IGNORECASE)
            ):
                return await handler(event, data)
        with Database() as db:
            blocked = db.is_user_blocked(user.id)
        if not blocked:
            return await handler(event, data)
        if isinstance(event, CallbackQuery):
            await event.answer("⛔ Доступ к SCM Party заблокирован администратором.", show_alert=True)
        elif isinstance(event, Message) and event.chat.type == "private":
            await event.answer("⛔ Ваш доступ к SCM Party заблокирован. Обратитесь к администратору.")
        return None


# ===== ЕЖЕДНЕВНАЯ ОТМЕТКА "Я ЗДЕСЬ" =====
# Публикуется автоматически раз в сутки (см. watchdog) в тему привязанной
# группы (get_welcome_chat_id/topic - та же, что и остальной модуль
# активности) с кнопкой "✅ Я здесь". Нажатие - явный, надёжный сигнал
# присутствия, в отличие от пассивного трекинга по сообщениям (человек мог
# прочитать и промолчать, или наоборот - написать случайное сообщение мимо
# темы). Статистика (render_activity_list) показывает оба сигнала рядом.

def is_checkin_gate_enabled() -> bool:
    """Жёсткий барьер: пока человек не нажал "☀️ Я здесь" сегодня, его
    сообщения в группе удаляются, с одним напоминанием нажать кнопку. Не
    путать с самим модулем активности (get_activity_module_enabled) - это
    отдельный, более строгий тумблер поверх него: можно вести отметки без
    барьера (просто статистика), а можно и с ним."""
    with Database() as db:
        return db.get_setting('checkin_gate_enabled', '0') == '1'

def get_last_checkin_post_date() -> str:
    with Database() as db:
        return db.get_setting('last_checkin_post_date', '')

def get_last_checkin_post_at() -> Optional[datetime]:
    with Database() as db:
        val = db.get_setting('last_checkin_post_at', '')
    if not val:
        return None
    try:
        return datetime.fromisoformat(val)
    except ValueError:
        return None

def checkin_keyboard(chat_id: int, date_str: str, checked_count: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text=f"✅ Я здесь ({checked_count})", callback_data=f"daily_checkin_{date_str}")
    ]])

async def maybe_post_daily_checkin(bot):
    """Публикует новое сообщение с кнопкой "✅ Я здесь", если модуль
    активности включён, группа привязана и прошло ≥24 часов с прошлой
    публикации (не привязано к конкретному часу суток - просто ровно раз в
    сутки от момента последнего поста, БАГ, который это чинит: раньше было
    жёстко привязано к конкретному часу "ЧЧ:ММ" - убрано по прямой просьбе,
    теперь чисто интервал). Старое сообщение удаляется - чтобы в теме не
    копились неактуальные кнопки."""
    if not get_activity_module_enabled():
        return

    chat_id = get_welcome_chat_id()
    if not chat_id:
        return

    now = now_local()
    last_post_at = get_last_checkin_post_at()
    if last_post_at and (now - last_post_at) < timedelta(hours=24):
        return

    today_str = now.strftime('%Y-%m-%d')

    with Database() as db:
        old_msg_id = db.get_setting('last_checkin_message_id', '')
        db.set_setting('last_checkin_post_date', today_str)
        db.set_setting('last_checkin_post_at', now.isoformat())

    if old_msg_id:
        try:
            await bot.delete_message(chat_id, int(old_msg_id))
        except Exception:
            pass

    try:
        sent = await bot.send_message(
            chat_id,
            "☀️ *Доброе утро!*\n\nОтметьтесь, если сегодня на связи 👇",
            message_thread_id=get_welcome_topic_id(),
            reply_markup=checkin_keyboard(chat_id, today_str, 0),
            parse_mode="Markdown"
        )
        with Database() as db:
            db.set_setting('last_checkin_message_id', str(sent.message_id))
    except Exception as e:
        logger.warning(f"Не удалось опубликовать ежедневную отметку 'Я здесь': {e}")

@group_router.callback_query(F.data.startswith("daily_checkin_"))
async def handle_daily_checkin(callback: CallbackQuery):
    date_str = callback.data[len("daily_checkin_"):]
    chat_id = callback.message.chat.id

    with Database() as db:
        marked = db.mark_daily_checkin(chat_id, callback.from_user.id, date_str)
        db.touch_chat_member_activity(
            chat_id, callback.from_user.id,
            callback.from_user.full_name, callback.from_user.username
        )
        checked_count = len(db.get_today_checkin_user_ids(chat_id, date_str))
        # Если этому человеку до этого удаляли сообщение и слали
        # напоминание "🔒 ..., отметьтесь" - оно своё отслужило, убираем его
        # из чата, раз он всё-таки нажал кнопку.
        nudge_message_id = db.pop_gate_nudge_message_id(chat_id, callback.from_user.id, date_str)

    if nudge_message_id:
        try:
            await callback.bot.delete_message(chat_id, nudge_message_id)
        except Exception as e:
            logger.debug(f"Не удалось удалить напоминание про 'Я здесь' после отметки: {e}")

    if not marked:
        await callback.answer("Вы уже отмечены сегодня 🙂")
        return

    try:
        await callback.message.edit_reply_markup(
            reply_markup=checkin_keyboard(chat_id, date_str, checked_count)
        )
    except Exception:
        pass
    await callback.answer("✅ Отмечено, увидимся сегодня!")

@debug_router.callback_query()
async def debug_catch_all_callback(callback: CallbackQuery):
    chat = callback.message.chat if callback.message else None
    logger.warning(
        f"🔍 DEBUG необработанный callback_query: data={callback.data!r} "
        f"chat_id={chat.id if chat else None} chat_type={chat.type if chat else None} "
        f"from_user={callback.from_user.id}"
    )

@debug_router.message()
async def debug_catch_all_message(message: Message):
    logger.warning(
        f"🔍 DEBUG необработанное сообщение: chat_id={message.chat.id} "
        f"chat_type={message.chat.type} thread_id={message.message_thread_id} "
        f"text={message.text!r} from_user={message.from_user.id if message.from_user else None}"
    )
    # В личке отвечаем вежливой подсказкой вместо тишины (человек прислал стикер,
    # голосовое, файл или что-то ещё, для чего нет отдельного хендлера) - раньше
    # бот в такой ситуации просто молчал, что выглядело как "завис"/не отвечает.
    # В группах ничего не шлём - там долетающие сюда сообщения это обычная
    # посторонняя переписка людей, а не обращение к боту, отвечать на неё не нужно.
    if message.chat.type == "private":
        try:
            await message.answer(
                "🤔 Не понял это сообщение. Воспользуйтесь кнопками меню ниже, "
                "или наберите /start, чтобы открыть меню заново."
            )
        except Exception as e:
            logger.warning(f"Не удалось ответить на нераспознанное сообщение: {e}")

temp_data: Dict[int, dict] = {}

# ===== ПРОВЕРКА ПОДПИСКИ =====

@router.callback_query(F.data == "check_subscription")
async def check_subscription_callback(callback: CallbackQuery):
    user_id = callback.from_user.id

    is_subscribed, error_msg = await check_subscription(
        callback.bot,
        user_id
    )

    if is_subscribed:
        await safe_edit_text(callback.message, 
            f"✅ *Вы подписаны на {get_required_chat_name()}!*\n\n"
            "Теперь вы можете участвовать в SCM Party.\n"
            "Нажмите /start чтобы продолжить.",
            parse_mode="Markdown"
        )
        await callback.answer("✅ Подписка подтверждена!")
    else:
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(
                    text=f"📢 Подписаться на {get_required_chat_name()}",
                    url=get_required_chat_link() if get_required_chat_link() else "#"
                )],
                [InlineKeyboardButton(
                    text="🔄 Проверить еще раз",
                    callback_data="check_subscription"
                )]
            ]
        )

        await safe_edit_text(callback.message, 
            f"{error_msg}\n\n"
            f"🔗 Подпишитесь на {get_required_chat_name()} и нажмите 'Проверить еще раз'.",
            reply_markup=keyboard,
            parse_mode="Markdown"
        )
        # Сообщение могло не измениться (человек всё ещё не подписан, как и в прошлый раз) -
        # edit в этом случае тихо ничего не делает, поэтому явно подсказываем всплывашкой
        await callback.answer("❌ Подписка всё ещё не найдена. Подпишитесь и попробуйте снова.", show_alert=True)

# ===== ПРИВЕТСТВИЕ =====

async def maybe_send_welcome_video(message: Message):
    """Приветственное видео при /start - файл лежит на диске (data/welcome.mp4
    по умолчанию, путь настраивается через WELCOME_VIDEO_PATH в .env), сам в
    коде/репозитории не хранится. Если файла нет - просто ничего не
    отправляем и не падаем, /start продолжает работать как обычно (текстовое
    приветствие ниже не зависит от видео)."""
    video_path = Path(config.WELCOME_VIDEO_PATH)
    if not video_path.exists():
        return
    try:
        await message.answer_video(
            FSInputFile(str(video_path)),
            caption="🎉 Добро пожаловать в SCM Party!"
        )
    except Exception as e:
        logger.warning(f"Не удалось отправить приветственное видео: {e}")


@router.message(Command("start"))
@require_subscription
async def cmd_start(message: Message, state: FSMContext, command: CommandObject = None):
    try:
        await state.clear()
        user_id = message.from_user.id
        await maybe_send_welcome_video(message)
        deep_link_arg = command.args if command else None
        auto_join = deep_link_arg == "join"

        if deep_link_arg and deep_link_arg.startswith("usercol"):
            try:
                collection_id = int(deep_link_arg[len("usercol"):])
            except ValueError:
                collection_id = None
            if collection_id:
                await usercol_join_entry(message, state, collection_id)
                return

        if deep_link_arg and deep_link_arg.startswith("giveaway"):
            # Кликнули "🎫 Купить" прямо в сообщении розыгрыша в группе -
            # сразу открываем покупку билетов, минуя главное меню.
            await handle_giveaway_buy_start(message, state)
            return

        with Database() as db:
            participant = db.get_participant(user_id)

            if participant:
                is_admin_user = is_admin(user_id)
                keyboard = await main_keyboard_for(user_id, is_admin_user)

                await message.answer(
                    f"👋 *С возвращением, {sanitize_text(participant.name)}!*\n\n"
                    "Вы уже зарегистрированы на SCM Party.\n"
                    "Для просмотра профиля используйте /profile\n\n"
                    "👇 Выберите действие:",
                    reply_markup=keyboard,
                    parse_mode="Markdown"
                )
                if auto_join:
                    # Пришли по ссылке "Перейти к боту для участия" из анонса -
                    # не заставляем ещё раз тапать "Участвовать" отдельно, сразу
                    # делаем то же самое, что делает эта кнопка.
                    await process_join(message, state)
                return

        is_admin_user = is_admin(user_id)
        keyboard = await main_keyboard_for(user_id, is_admin_user)

        await message.answer(
            "🎉 *ДОБРО ПОЖАЛОВАТЬ НА SCM PARTY!* 🎉\n\n"
            "📋 *Как принять участие:*\n\n"
            "1️⃣ Если вы ещё не писали в теме «Ники и теги» в нашей группе — "
            "напишите там строку вида:\n"
            "`+ник ВАШНИК  тег ВАШТЕГ`\n"
            "_(захотите поменять позже — напишите `*ник НОВЫЙНИК тег НОВЫЙТЕГ`, "
            "старая запись удалится сама)_\n\n"
            "✅ *Если вы уже писали в теме «Ники и теги» — повторно регистрироваться "
            "не нужно, вы уже в списке ожидания!* Сразу переходите к шагу 2.\n\n"
            "2️⃣ Нажмите «🎟 УЧАСТВОВАТЬ» в меню ниже — бот сам подтянет ваш ник и тег\n\n"
            "3️⃣ Выберите роль: Донатер / Спонсор\n\n"
            "👇 Нажмите «🎟 УЧАСТВОВАТЬ» в меню ниже, чтобы начать:",
            reply_markup=keyboard,
            parse_mode="Markdown"
        )
        if auto_join:
            # Новый человек, ещё не регистрировался - если он уже писал `+ник` в
            # группе раньше, process_join сама подтянет его и сразу приведёт к
            # выбору роли. Если ника/тега ещё нет - process_join сама покажет
            # подсказку "сначала напишите +ник" (это не дублирует приветствие
            # выше, а просто идёт следующим шагом).
            await process_join(message, state)

    except Exception as e:
        logger.error(f"Ошибка в cmd_start: {e}")
        await message.answer("❌ Произошла ошибка. Попробуйте позже.")

# ===== АВТОСБОР НИКА/ТЕГА ИЗ ТЕМЫ "НИКИ И ТЕГИ" =====

# ===== СИСТЕМА "Е" (репутация в группе) =====
# Пользователь отвечает на чьё-то сообщение буквой "Е"/"E" (кириллица и
# латиница, любой регистр) - получателю (тому, чьё сообщение процитировали)
# начисляется +1 к балансу. Накопив 100 - можно один раз обменять их на
# место гостя без очереди (минуя рандомайзер/ручной список), если в текущем
# сборе вообще есть гостевые места.
#
# БАГ (по просьбе), который это чинит: раньше триггером был текст "+"/"+1" -
# слишком короткий и общий символ, пересекался с другими ботами в группе
# (и просто с обычной перепиской, где кто-то мог написать "+" не по этому
# поводу). Заменили на отдельную букву - гораздо менее вероятно, что она
# случайно совпадёт с чем-то ещё.
#
# Лимиты:
# - Не больше PLUS_DAILY_LIMIT (5) начислений в день ВСЕГО с одного человека
#   (на приём ограничений нет - получать можно сколько угодно раз в день).
# - Не больше ОДНОГО начисления в сутки от одного и того же человека
#   ОДНОМУ И ТОМУ ЖЕ получателю - иначе весь дневной лимit можно было бы
#   слить на одного человека разом.
#
# Регистрируем этот хендлер РАНЬШЕ общего "слушателя" сообщений в группе
# (handle_nickname_topic_message ниже) - иначе тот перехватывает ЛЮБОЕ
# сообщение в группе первым, и до этого кода дело бы не доходило (аиогром
# проверяет по порядку регистрации).

PLUS_DAILY_LIMIT = 3
PLUS_SALARIED_DAILY_LIMIT = 10  # зарплатным админам - больше, чем обычным участникам
PLUS_TRIGGER_TEXTS = {"Е", "е", "E", "e"}  # кириллица + латиница, оба регистра
PLUS_MENTION_PATTERN = re.compile(r'^@(\w+)\s+([ЕеEe])$')  # "@username Е" - дарить без ответа на сообщение

def get_plus_daily_limit_for(chat_id: int, giver_id: int) -> int:
    """Дневной лимит на ВЫДАЧУ баллов - у зарплатных админов группы выше
    (10), чем у обычных участников (3) - см. просьбу про "Зарплатные админы
    могут отправлять... по 10 е баллов в сутки"."""
    with Database() as db:
        if db.is_salaried_admin(chat_id, giver_id):
            return PLUS_SALARIED_DAILY_LIMIT
    return PLUS_DAILY_LIMIT

def resolve_plus_display_name(db, chat_id: int, user_id: int) -> str:
    """Отображаемое имя для системы "Е" - максимально надёжно, а не только
    из ChatMember (модуль активности группы).

    БАГ, который это чинит: все места системы "+" брали имя ТОЛЬКО из
    ChatMember (таблица модуля активности - GroupActivityMiddleware, пополняется
    обычными сообщениями в группе). Если модуль активности выключен
    ("👥 Активность пользователей" -> "🔴/🟢 Модуль") или человек просто ещё
    не успел написать ни одного сообщения после включения модуля - записи о
    нём там ПРОСТО НЕТ, даже если он давно зарегистрирован на SCM Party
    (обычные рейтинги "Общий"/"Донатеры" и т.д. берут имя оттуда, из
    Participant, независимо от модуля активности - отсюда и разница: там
    имена есть всегда, а в "Е-баллах" вместо имени вылезал голый ID).
    Теперь: сначала ChatMember (обычно самое свежее - юзернейм/имя из
    недавнего сообщения), если пусто - Participant (имя при регистрации на
    сбор), и только если вообще нигде нет - голый ID."""
    m = db.get_chat_member_activity(chat_id, user_id)
    if m and (m.username or m.full_name):
        return f"@{m.username}" if m.username else m.full_name
    p = db.get_participant(user_id)
    if p and p.name:
        return p.name
    return str(user_id)

def get_shared_e_balance_chat_id() -> int:
    """Same PlusPoint chat ID used by Clicker and guest payments."""
    with Database() as db:
        return db.get_guest_wallet_chat_id()


def get_plus_redeem_cost() -> int:
    """Порог баллов для обмена на место гостя без очереди - раньше был
    зашит константой PLUS_REDEEM_COST=100 прямо в коде, теперь настраивается
    из панели (👑 Супер админ панель -> ➕ Управление системой + ->
    ✏️ Редактор лимита для гостя), без правки кода/переразвёртывания."""
    with Database() as db:
        val = db.get_setting('plus_redeem_cost', '')
    try:
        return int(val) if val else 100
    except ValueError:
        return 100

def get_plus_guest_ratio_percent() -> int:
    """Доля гостевых мест сбора, которую можно занять обменом Е-баллов - в
    процентах от max_guest, по умолчанию 50% (округление вниз). Например:
    1 гость -> 0 за баллы, 2 гостя -> 1 за баллы, 4 гостя -> 2 за баллы.
    Настраивается: "👑 Супер админ панель" -> "➕ Управление системой +" ->
    "🎯 Лимиты гостем"."""
    with Database() as db:
        val = db.get_setting('plus_guest_ratio_percent', '')
    try:
        return int(val) if val else 50
    except ValueError:
        return 50

def get_plus_guest_extra_slots() -> int:
    """Разовая ДОБАВКА мест за Е-баллы к текущему сбору (сверх автоматической
    доли по проценту) - "🎛 Управление SCM вечеринок" -> "➕ Система +" ->
    "➕ Добавить в текущий сбор". Обнуляется при закрытии/завершении сбора -
    действует только на ТЕКУЩИЙ, не сохраняется на будущее (в отличие от
    самого процента в get_plus_guest_ratio_percent, который постоянный)."""
    with Database() as db:
        val = db.get_setting('plus_guest_extra_slots', '')
    try:
        return int(val) if val else 0
    except ValueError:
        return 0

def get_plus_guest_slot_limit() -> int:
    """Итоговый лимит гостевых мест за Е-баллы в ТЕКУЩЕМ сборе: автоматическая
    доля от max_guest (по проценту) + разовая добавка, если админ её ставил."""
    max_g = get_max_guest()
    ratio_percent = get_plus_guest_ratio_percent()
    base = (max_g * ratio_percent) // 100
    return base + get_plus_guest_extra_slots()

async def _reply_and_autodelete(message: Message, text: str, delay: float):
    """Отправляет ответ на сообщение и сам удаляет его через delay секунд -
    чтобы служебные реакции бота (лимит исчерпан, начислено и т.д.) не
    засоряли чат навсегда. Не блокирует сам хендлер на время ожидания
    (asyncio.create_task, а не await) - иначе бот "подвисал" бы на пару
    секунд перед тем, как обработать следующее сообщение в группе."""
    try:
        sent = await message.reply(text)
    except Exception as e:
        logger.warning(f"Не удалось отправить авто-удаляемое сообщение: {e}")
        return

    async def _delete_later():
        await asyncio.sleep(delay)
        try:
            await sent.delete()
        except Exception:
            pass

    asyncio.create_task(_delete_later())

async def _delete_message_later(message: Message, delay: float):
    """Удаляет САМО сообщение (не ответ бота, а исходное - например "Е" от
    того, кто ставит балл) через delay секунд - тоже в фоне, не блокируя
    хендлер. Отдельно от _reply_and_autodelete, потому что тут нечего
    отправлять - сообщение уже существует, просто планируем его удаление."""
    async def _delete():
        await asyncio.sleep(delay)
        try:
            await message.delete()
        except Exception:
            pass

    asyncio.create_task(_delete())

async def _process_plus_gift(message: Message, target, chat_id: int):
    """Общее ядро начисления балла - вызывается ОБОИМИ триггерами (ответ
    буквой "Е" и упоминание "@username Е"), чтобы проверки лимита/себе/
    удаление сообщения не дублировались и не расходились между ними.
    target - aiogram User того, кому дарят (уже найден вызывающим кодом,
    по-разному для двух триггеров: через reply_to_message или через resolve
    username -> user_id)."""
    if not target or target.is_bot:
        return

    # По просьбе - само сообщение с "Е"/"E" от того, кто ставит балл, тоже
    # убираем из чата (через 5 сек) - при ЛЮБОМ исходе (успех или отказ по
    # лимиту), чтобы не копились голые буквы "Е"/упоминания в переписке.
    await _delete_message_later(message, delay=5)

    giver_id = message.from_user.id
    receiver_id = target.id
    if giver_id == receiver_id:
        await _reply_and_autodelete(message, "❌ Нельзя начислить балл самому себе", delay=2)
        return

    day_start = now_local().replace(hour=0, minute=0, second=0, microsecond=0)
    with Database() as db:
        # Обычным участникам - не больше 1 раза в сутки одному и тому же
        # человеку (чтобы весь дневной лимит не слился на одного друга).
        # Зарплатным админам это ограничение НЕ действует - по просьбе они
        # могут дарить одному и тому же несколько раз подряд (Е +1, +2... до
        # +10), их сдерживает только собственный повышенный дневной лимит
        # (PLUS_SALARIED_DAILY_LIMIT), проверка чуть ниже.
        giver_is_salaried = db.is_salaried_admin(chat_id, giver_id)
        if not giver_is_salaried and db.has_given_to_today(chat_id, giver_id, receiver_id, day_start):
            await _reply_and_autodelete(message, "❌ Этому человеку уже начисляли балл сегодня - можно только 1 раз в сутки одному и тому же", delay=2)
            return
        daily_limit = get_plus_daily_limit_for(chat_id, giver_id)
        given_today = db.count_plus_given_today(chat_id, giver_id, day_start)
        if given_today >= daily_limit:
            # По просьбе - сообщения про исчерпанный лимит убираем из чата
            # почти мгновенно (короткая задержка вместо delay=0 - чтобы
            # человек всё-таки успел прочитать, за что его "отказали").
            await _reply_and_autodelete(message, f"❌ Дневной лимит ({daily_limit} баллов) исчерпан - попробуйте завтра", delay=2)
            return
        db.add_plus_point(chat_id, giver_id, receiver_id)
        total = db.get_user_plus_total(chat_id, receiver_id)
        receiver_is_salaried = db.is_salaried_admin(chat_id, receiver_id)

    # Успешное начисление - висит подольше (3 сек), чтобы было видно, что
    # реально засчиталось и кому именно, прежде чем само удалится.
    # Если получатель - зарплатный админ, общий баланс в подтверждении НЕ
    # показываем (по просьбе) - баланс складывается из зарплаты и подарков
    # вместе, публично светить итоговую сумму не нужно.
    if receiver_is_salaried:
        confirm_text = f"✅ +1 участнику {sanitize_text(target.full_name)}! 👍"
    else:
        confirm_text = f"✅ +1 участнику {sanitize_text(target.full_name)}! Всего: {total} 👍"
    await _reply_and_autodelete(message, confirm_text, delay=3)

def _plus_points_topic_allowed(message: Message) -> bool:
    """Если топик привязан явно ("👑 Супер админ панель" -> "👥 Привязка к
    группе" -> "⭐️ Привязка топика (Е-баллы)") - система работает ТОЛЬКО в
    нём. Без привязки - по умолчанию работает во всей группе."""
    plus_points_chat_id = get_plus_points_chat_id()
    if not plus_points_chat_id:
        return True
    plus_points_topic_id = get_plus_points_topic_id()
    return message.chat.id == plus_points_chat_id and message.message_thread_id == plus_points_topic_id

@group_router.message(F.chat.type.in_({"group", "supergroup"}), F.text.in_(PLUS_TRIGGER_TEXTS), F.reply_to_message)
async def handle_plus_point(message: Message):
    # Отключено по просьбе - "Е" в чате (ответом на сообщение) больше не
    # начисляет баллы. Всё взаимодействие с "Е"-баллами теперь только через
    # сам Кликер. Сообщение с буквой "Е" просто остаётся обычным текстом -
    # не удаляется и никак не обрабатывается.
    return

@group_router.message(F.chat.type.in_({"group", "supergroup"}), F.text.regexp(PLUS_MENTION_PATTERN))
async def handle_plus_point_by_mention(message: Message):
    # Отключено по просьбе, вместе с обычным триггером "Е" ответом на
    # сообщение (см. handle_plus_point) - "@username Е" в чате больше не
    # начисляет баллы. Взаимодействие с "Е"-баллами теперь только в Кликере.
    return

PLUS_STATS_COMMAND_TEXTS = {"/Е", "/е", "/E", "/e"}  # кириллица + латиница, как и у самого триггера начисления

@group_router.message(F.chat.type.in_({"group", "supergroup"}), F.text.in_(PLUS_STATS_COMMAND_TEXTS))
async def handle_plus_stats_command(message: Message):
    """Команда "/Е" (кто дарил баллы за последние сутки) - НЕ обычный
    /command через aiogram Command() (тот заточен под латинские команды),
    а прямое сравнение текста - как и у самого триггера начисления, чтобы
    надёжно ловить и кириллицу, и латиницу. Тот же принцип топик-привязки,
    что и у начисления - если "Е-баллы" привязаны к конкретной теме, команда
    тоже работает только там."""
    chat_id = get_welcome_chat_id()
    if not chat_id or message.chat.id != chat_id:
        return

    plus_points_chat_id = get_plus_points_chat_id()
    if plus_points_chat_id:
        plus_points_topic_id = get_plus_points_topic_id()
        if message.chat.id != plus_points_chat_id or message.message_thread_id != plus_points_topic_id:
            return

    # Сама команда "/Е" тоже убирается из чата - чтобы не копились голые
    # команды в переписке, тем же способом, что и у самого триггера начисления.
    await _delete_message_later(message, delay=2)

    since = now_local() - timedelta(hours=24)
    with Database() as db:
        givers = db.get_plus_givers_since(chat_id, message.from_user.id, since)
        if not givers:
            text = "За последние сутки вам никто не дарил баллов «Е»."
        else:
            lines = ["🎁 *За последние сутки вам дарили баллы:*", ""]
            for giver_id, count in givers:
                label = resolve_plus_display_name(db, chat_id, giver_id)
                times_note = "" if count == 1 else f" ×{count}"
                lines.append(f"• {sanitize_text(label)}{times_note}")
            text = "\n".join(lines)

    await _reply_and_autodelete(message, text, delay=20)

# ===== ЕЖЕНЕДЕЛЬНЫЙ ТОП-3 "Е" =====
# Раз в 7 дней (считаем от момента прошлой публикации, та же логика, что у
# maybe_post_daily_checkin) - публикует топ-3 по ПРИРОСТУ баллов ИМЕННО за
# эту неделю (не по общему балансу). Если кто-то удерживает 1/2/3 место 4
# недели подряд ("месяц") - начисляет бонус (10/5/3 балла соответственно) и
# упоминает это отдельной строкой. Публикуется в тот топик, где привязана
# сама система "Е" (get_plus_points_chat_id) - если топик не привязан,
# в общий чат привязанной группы.

PLUS_WEEKLY_BONUS = {1: 10, 2: 5, 3: 3}
PLUS_STREAK_WEEKS_FOR_BONUS = 4  # 4 недели подряд = "месяц"

def get_plus_weekly_last_post_at() -> Optional[datetime]:
    with Database() as db:
        val = db.get_setting('plus_weekly_last_post_at', '')
    if not val:
        return None
    try:
        return datetime.fromisoformat(val)
    except ValueError:
        return None

def get_plus_weekly_last_message_id() -> Optional[int]:
    """id прошлой публикации топ-3 недели - удаляется перед публикацией
    новой (та же логика, что и у ежедневной отметки "Я здесь" - см.
    maybe_post_daily_checkin), чтобы в топике висела только САМАЯ свежая
    статистика, а не копилась история из старых сообщений."""
    with Database() as db:
        val = db.get_setting('plus_weekly_last_message_id', '')
    if val:
        try:
            return int(val)
        except ValueError:
            pass
    return None


async def maybe_post_plus_weekly_stats(bot):
    # Отключено по просьбе - "Е"-баллы теперь только через Кликер, без
    # соревновательной еженедельной публикации в топик и без бонусов за
    # серию удержания места (см. вызов в watchdog-цикле, который теперь
    # не дёргает эту функцию вообще - return тут на случай прямого вызова).
    return
    if not get_welcome_chat_id():
        return

    now = now_local()
    last_post_at = get_plus_weekly_last_post_at()
    if last_post_at and (now - last_post_at) < timedelta(days=7):
        return

    # Топик для "Е" (если привязан) - иначе общий чат привязанной группы.
    chat_id = get_plus_points_chat_id() or get_welcome_chat_id()
    topic_id = get_plus_points_topic_id() if get_plus_points_chat_id() else get_welcome_topic_id()
    if not chat_id:
        return

    this_week_start = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    week_start_str = this_week_start.strftime('%Y-%m-%d')

    with Database() as db:
        # Первая публикация вообще (last_post_at ещё нет) - берём баллы с
        # начала этой недели по сейчас, а не "с начала времён".
        totals = db.get_weekly_points_totals(chat_id, this_week_start, now)
        salaried_ids = {s.user_id for s in db.get_all_salaried_admins(chat_id)}

        # Зарплатные админы не участвуют в топ-3 - у них фиксированная
        # ежемесячная зарплата, а не соревновательный прирост баллов.
        totals = {uid: pts for uid, pts in totals.items() if uid not in salaried_ids}

        top3 = sorted(((uid, pts) for uid, pts in totals.items() if pts > 0), key=lambda x: x[1], reverse=True)[:3]

        db.set_setting('plus_weekly_last_post_at', now.isoformat())

        if not top3:
            # Никто не набрал баллов за неделю - публиковать нечего, просто
            # молча пропускаем эту неделю (не спамим пустым топ-3).
            return

        bonus_lines = []
        for position, (uid, pts) in enumerate(top3, 1):
            db.save_weekly_rank(chat_id, uid, position, pts, week_start_str)
            streak = db.get_position_streak(chat_id, uid, position, week_start_str) + 1  # +1 - эта неделя тоже считается
            if streak % PLUS_STREAK_WEEKS_FOR_BONUS == 0:
                bonus = PLUS_WEEKLY_BONUS[position]
                db.admin_grant_points(chat_id, bot.id, uid, bonus)
                label = resolve_plus_display_name(db, chat_id, uid)
                months = streak // PLUS_STREAK_WEEKS_FOR_BONUS
                month_word = "месяц" if months == 1 else ("месяца" if 2 <= months <= 4 else "месяцев")
                bonus_lines.append(f"🎉 {sanitize_text(label)} держит {position} место уже {months} {month_word} подряд — начислено +{bonus} бонусных баллов!")

        medals = {1: "🥇", 2: "🥈", 3: "🥉"}
        lines = ["🏆 *ТОП-3 НЕДЕЛИ ПО Е-БАЛЛАМ* 🏆", "━━━━━━━━━━━━━━━━━━━━━━", ""]
        for position, (uid, pts) in enumerate(top3, 1):
            label = resolve_plus_display_name(db, chat_id, uid)
            lines.append(f"{medals[position]} {position} место: {sanitize_text(label)} — 🪙 {pts} баллов за неделю")
        if bonus_lines:
            lines.append("")
            lines.extend(bonus_lines)
        lines.append("")
    lines.append("🎊 Поздравляем лидеров недели! Продолжайте активность в чате — до топа рукой подать!")

    try:
        old_msg_id = get_plus_weekly_last_message_id()
        if old_msg_id:
            try:
                await bot.delete_message(chat_id, old_msg_id)
            except Exception:
                pass
        sent = await bot.send_message(chat_id, "\n".join(lines), message_thread_id=topic_id, parse_mode="Markdown")
        with Database() as db:
            db.set_setting('plus_weekly_last_message_id', str(sent.message_id))
    except Exception as e:
        logger.warning(f"Не удалось опубликовать еженедельный топ-3 Е-баллов: {e}")

# ===== КОМАНДЫ В ТЕМЕ «НИКИ И ТЕГИ» =====

NICKNAME_DELETE_DIALOG_TTL_MINUTES = 15
NICKNAME_COMMANDS_POST_INTERVAL = timedelta(hours=4)
# Public help version forces an immediate replacement of the legacy post
# during the first watchdog cycle after this deployment.
NICKNAME_COMMANDS_HELP_VERSION = 2

NICKNAME_COMMANDS_HELP = (
    "📌 <b>КОМАНДЫ ТЕМЫ «НИКИ И ТЕГИ»</b>\n\n"
    "➕ <code>+ник ВашНик тег ВашТег</code> — зарегистрировать игровой ник и тег.\n"
    "✏️ <code>*ник НовыйНик тег НовыйТег</code> — изменить ник и тег.\n"
    "🗑 <code>/delete_me</code> или <code>-ник</code> — удалить свою регистрацию "
    "<b>после подтверждения</b>. При отмене ник и тег остаются.\n\n"
    "ℹ️ Укажите реальные игровой ник и тег. "
    "Для команд в теме бот должен иметь права удаления сообщений."
)

async def _delete_nickname_message_refs(bot, refs):
    """Best-effort deletion; Telegram may reject posts older than 48 hours."""
    deleted = 0
    for chat_id, message_id in sorted(set(refs)):
        if not chat_id or not message_id:
            continue
        try:
            await bot.delete_message(chat_id, message_id)
            deleted += 1
        except Exception as e:
            logger.warning("Не удалось очистить сообщение топика %s/%s: %s", chat_id, message_id, e)
    return deleted


def _nickname_registration_cleanup_refs(db, user_id: int):
    """All recorded user-owned topic posts, including a pending delete dialog."""
    refs = db.get_nickname_topic_messages(user_id, get_nickname_chat_id())
    pending = db.get_nickname_delete_prompt(user_id)
    if pending:
        refs.extend([
            (pending.chat_id, pending.command_message_id),
            (pending.chat_id, pending.prompt_message_id),
        ])
    return refs


async def publish_nickname_commands_if_due(bot, current_time=None):
    """Only one current help message in the configured nickname topic.

    Persist the last successful send across restarts; publish first, then
    remove the old help post so failures do not leave the topic without help.
    """
    from datetime import timezone
    utc_now = current_time or datetime.now(timezone.utc)
    if utc_now.tzinfo is None:
        raise ValueError("Expected timezone-aware UTC datetime")
    chat_id = get_nickname_chat_id()
    topic_id = get_nickname_topic_id()
    if not chat_id or not topic_id or chat_id >= 0:
        return False
    with Database() as db:
        raw = db.get_setting('nickname_commands_help_publication', '')
    previous = {}
    if raw:
        try:
            previous = json.loads(raw)
            last_sent = datetime.fromisoformat(previous['timestamp'])
            if last_sent.tzinfo is not None and (
                utc_now - last_sent < NICKNAME_COMMANDS_POST_INTERVAL
                and previous.get('chat_id') == chat_id
                and previous.get('topic_id') == topic_id
                and previous.get('help_version') == NICKNAME_COMMANDS_HELP_VERSION
            ):
                return False
        except (ValueError, TypeError, KeyError, AttributeError):
            previous = {}
    sent = await bot.send_message(
        chat_id=chat_id, message_thread_id=topic_id,
        text=NICKNAME_COMMANDS_HELP, parse_mode="HTML"
    )
    new = {
        "chat_id": chat_id, "topic_id": topic_id,
        "message_id": sent.message_id, "timestamp": utc_now.isoformat(),
        "help_version": NICKNAME_COMMANDS_HELP_VERSION,
    }
    try:
        with Database() as db:
            db.set_setting('nickname_commands_help_publication', json.dumps(new))
            if db.get_setting('nickname_commands_help_publication', '') != json.dumps(new):
                raise RuntimeError("Failed to persist nickname command publication metadata")
    except Exception:
        logger.exception("Не удалось сохранить ID нового сообщения со справкой")
        return True  # The new message is already visible. Retry can replace it.
    if previous.get('chat_id') and previous.get('message_id') and (
        previous['chat_id'] != chat_id or previous['message_id'] != sent.message_id
    ):
        await _delete_nickname_message_refs(bot, [(previous['chat_id'], previous['message_id'])])
    return True


async def nickname_commands_watchdog(bot):
    """Publish the nickname command cheatsheet every four hours.

    Also expire unanswered private and group confirmation dialogs after 15 minutes. Database
    metadata survives bot restarts, so restarting never resets the 4h timer.
    """
    while True:
        try:
            with Database() as db:
                expired = db.expire_nickname_delete_prompts(NICKNAME_DELETE_DIALOG_TTL_MINUTES)
                db.expire_private_delete_prompts(NICKNAME_DELETE_DIALOG_TTL_MINUTES)
            for chat_id, cmd_id, prompt_id in expired:
                await _delete_nickname_message_refs(bot, [(chat_id, cmd_id), (chat_id, prompt_id)])
            await publish_nickname_commands_if_due(bot)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("Не удалось обновить справку темы «Ники и теги»: %s", e)
        await asyncio.sleep(60)


def _nickname_delete_group_payload(data: str):
    """(action, owner_id) from a callback; never trust it for authorization."""
    match = re.fullmatch(r"nickname_delete_(yes|no)_(\d+)", data or "")
    if not match:
        return None
    return match.group(1), int(match.group(2))


@group_router.message(Command("delete_me"))
@group_router.message(F.text.regexp(r"(?i)^\s*-\s*ник\s*$"))
async def group_nickname_delete_request(message: Message):
    """Only the nickname-tag topic accepts public /delete_me or -ник."""
    chat_id, topic_id = get_nickname_chat_id(), get_nickname_topic_id()
    if not (chat_id and topic_id and message.chat.id == chat_id and
            message.message_thread_id == topic_id and message.from_user):
        return
    user_id = message.from_user.id
    if not check_rate_limit(user_id, limit=3, window=60, scope="nickname_delete_prompt"):
        await _delete_nickname_message_refs(message.bot, [(chat_id, message.message_id)])
        return
    with Database() as db:
        has_profile = bool(db.get_participant(user_id) or db.get_second_profile(user_id)
                           or db.get_nickname_tag(user_id))
        old_prompt = db.get_nickname_delete_prompt(user_id)
        old_ref = ((old_prompt.chat_id, old_prompt.command_message_id,
                    old_prompt.prompt_message_id) if old_prompt else None)
    if not has_profile:
        try:
            reply = await message.reply("ℹ️ У вас нет регистрации в SCM Party.")
            asyncio.create_task(delete_message_after_delay(message.bot, chat_id, reply.message_id, 8))
        finally:
            await _delete_nickname_message_refs(message.bot, [(chat_id, message.message_id)])
        return
    reply = await message.reply(
        "⚠️ <b>УДАЛИТЬ РЕГИСТРАЦИЮ SCM PARTY?</b>\n\n"
        "Будут удалены ник и тег, оба игровых профиля и текущие заявки "
        "первого и второго сборов. История завершённых сборов, резервные "
        "копии, баллы группы и прогресс Clicker сохраняются.\n\n"
        "Удаление не возвращает оплату автоматически.\n"
        "После ответа это сообщение и команда исчезнут из темы.\n"
        "<b>Подтверждаете удаление?</b>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Да, удалить",
                                  callback_data=f"nickname_delete_yes_{user_id}")],
            [InlineKeyboardButton(text="❌ Нет, оставить",
                                  callback_data=f"nickname_delete_no_{user_id}")],
        ]),
        parse_mode="HTML"
    )
    try:
        with Database() as db:
            db.save_nickname_delete_prompt(
                user_id, chat_id, topic_id, message.message_id, reply.message_id
            )
    except Exception:
        await _delete_nickname_message_refs(
            message.bot, [(chat_id, message.message_id), (chat_id, reply.message_id)]
        )
        raise
    if old_ref:
        await _delete_nickname_message_refs(message.bot, [
            (old_ref[0], old_ref[1]), (old_ref[0], old_ref[2])
        ])


@group_router.callback_query(F.data.regexp(r"^nickname_delete_(yes|no)_\d+$"))
async def group_nickname_delete_confirmation(callback: CallbackQuery):
    parsed = _nickname_delete_group_payload(callback.data)
    if not parsed or not callback.message or not callback.from_user:
        await callback.answer("Недействительная команда.", show_alert=True)
        return
    action, owner_id = parsed
    if callback.from_user.id != owner_id:
        await callback.answer("⛔ Это подтверждение другого пользователя.", show_alert=True)
        return
    with Database() as db:
        prompt = db.get_nickname_delete_prompt(owner_id)
        valid = bool(prompt and prompt.chat_id == callback.message.chat.id
                     and prompt.prompt_message_id == callback.message.message_id
                     and prompt.created_at >= datetime.now() -
                     timedelta(minutes=NICKNAME_DELETE_DIALOG_TTL_MINUTES))
        if not valid:
            await callback.answer("Подтверждение устарело. Введите команду заново.", show_alert=True)
            return
        cmd_chat = prompt.chat_id
        cmd_id, prompt_id = prompt.command_message_id, prompt.prompt_message_id
        command_refs = _nickname_registration_cleanup_refs(db, owner_id) if action == 'yes' else []
        if action == 'yes':
            try:
                changed, old_post_id = db.delete_user_registration(owner_id)
            except Exception:
                logger.exception("Ошибка удаления SCM регистрации из топика для %s", owner_id)
                await callback.answer("Ошибка базы данных. Попробуйте ещё раз.", show_alert=True)
                return
            if old_post_id:
                command_refs.append((cmd_chat, old_post_id))
            # If a deleted registry had already been removed, the prompt
            # itself was cleared by delete_user_registration().
        else:
            db.clear_nickname_delete_prompt(owner_id, prompt_id)
            changed = False
    if action == 'yes':
        await callback.answer("✅ Регистрация удалена.", show_alert=True)
    else:
        await callback.answer("✅ Удаление отменено. Ник и тег сохранены.", show_alert=True)
    await _delete_nickname_message_refs(
        callback.bot, command_refs + [(cmd_chat, cmd_id), (cmd_chat, prompt_id)]
    )
    if action == 'yes' and changed:
        try:
            await update_party_slots_message(callback.bot)
        except Exception as e:
            logger.warning("Не удалось обновить списки после удаления из темы: %s", e)


# ===== АДМИН: УДАЛЕНИЕ СООБЩЕНИЙ КОМАНДОЙ =====
# Любой админ группы отвечает на чьё-то сообщение командой "/удалить" (или
# "/delete") - бот удаляет то сообщение, на которое ответили, а следом и
# саму команду, чтобы в чате не оставалось ни лишнего сообщения, ни самой
# команды. Работает во всей группе, в любой теме - не привязано к топику
# Е-баллов или какому-то ещё, это отдельный, общий инструмент модерации.
#
# Регистрируем РАНЬШЕ общего "слушателя" сообщений в группе
# (handle_nickname_topic_message ниже) - иначе тот перехватывает ЛЮБОЕ
# сообщение в группе первым, и до этого кода дело бы не доходило (аиогром
# проверяет по порядку регистрации).

ADMIN_DELETE_COMMAND_TEXTS = {"/удалить", "/Удалить", "/delete", "/Delete"}

@group_router.message(F.chat.type.in_({"group", "supergroup"}), F.text.in_(ADMIN_DELETE_COMMAND_TEXTS), F.reply_to_message)
async def handle_admin_delete_command(message: Message):
    if not is_admin(message.from_user.id):
        return

    target = message.reply_to_message
    try:
        await target.delete()
    except Exception as e:
        logger.warning(f"Не удалось удалить сообщение по команде /удалить: {e}")
        await _reply_and_autodelete(
            message,
            "❌ Не удалось удалить сообщение (возможно, оно слишком старое, "
            "или у бота нет прав на удаление в этой группе).",
            delay=5
        )
        return

    try:
        await message.delete()
    except Exception:
        pass

# ===== АДМИН: РЕГИСТРАЦИЯ НИКА/ТЕГА В ГРУППЕ =====

@group_router.message(F.chat.type.in_({"group", "supergroup"}))
async def handle_nickname_topic_message(message: Message):
    """
    Слушает сообщения в группе. Если сообщение пришло из темы 'Ники и теги'
    (message_thread_id == config.NICKNAME_TOPIC_ID):
    - "+ник ИМЯ тег ТЕГ" - первичная регистрация, просто сохраняет ник/тег в базу.
    - "*ник ИМЯ тег ТЕГ" - смена ника/тега: старое сообщение пользователя с
      прошлым ником/тегом удаляется из темы, сохраняется новое.

    ВАЖНО: чтобы бот вообще видел сообщения в группе (а не только команды,
    адресованные ему), в @BotFather должен быть отключён Group Privacy Mode
    (/setprivacy -> Disable) для этого бота. Для удаления старых сообщений
    боту также нужны права администратора с возможностью удалять сообщения.
    """
    try:
        nickname_chat_id = get_nickname_chat_id()
        if nickname_chat_id and message.chat.id != nickname_chat_id:
            return

        if message.message_thread_id != get_nickname_topic_id():
            return

        if not message.text:
            return

        is_change = False
        match = NICKNAME_TAG_PATTERN.search(message.text)
        if not match:
            match = NICKNAME_TAG_CHANGE_PATTERN.search(message.text)
            if match:
                is_change = True
        if not match:
            # Сообщение похоже на попытку задать ник/тег (начинается с "+ник"/"*ник"),
            # но не распозналось - скорее всего пропущено слово "тег". Раньше бот в
            # этом случае молчал, и человек не понимал, что пошло не так.
            stripped = message.text.strip()
            if re.match(r'^[+*]\s*ник\b', stripped, re.IGNORECASE):
                try:
                    hint = await message.reply(
                        "⚠️ Не понял формат. Нужно: `+ник ВАШНИК тег ВАШТЕГ` "
                        "(или `*ник` для смены). Убедитесь, что есть слово «тег» "
                        "перед самим тегом.",
                        parse_mode="Markdown"
                    )
                    asyncio.create_task(delete_message_after_delay(message.bot, hint.chat.id, hint.message_id, 15))
                except Exception as e:
                    logger.warning(f"Не удалось отправить подсказку по формату ник/тега: {e}")
                return
            return

        user_id = message.from_user.id

        if not check_rate_limit(user_id, limit=5, window=60, scope="nickname"):
            return  # Молча игнорируем - не отвечаем спамеру в общей теме

        nickname, tag = match.group(1), match.group(2)

        # Защита от чрезмерно длинных значений (переполнение колонки БД / поломка вёрстки кнопок)
        nickname = nickname[:30]
        tag = tag[:20]

        name = message.from_user.full_name

        with Database() as db:
            # Тег должен быть уникальным - иначе двое разных людей окажутся
            # неотличимы друг от друга в списках/при поиске по тегу.
            # Раньше этой проверки не было вообще, отсюда бывали дубли.
            existing_by_tag = db.get_participant_by_tag(tag)
            if existing_by_tag and existing_by_tag.user_id != user_id:
                who = sanitize_text(existing_by_tag.game_nickname or existing_by_tag.name)
                who_extra = f" (@{sanitize_text(existing_by_tag.username)})" if existing_by_tag.username else ""
                try:
                    warn = await message.reply(
                        f"⚠️ Тег «{sanitize_text(tag)}» уже занят участником «{who}»{who_extra}. "
                        "Пожалуйста, придумайте другой и повторите регистрацию.",
                        parse_mode="Markdown"
                    )
                    asyncio.create_task(delete_message_after_delay(message.bot, warn.chat.id, warn.message_id, 15))
                except Exception as e:
                    logger.warning(f"Не удалось предупредить о занятом теге: {e}")
                return

            old_registry = db.get_nickname_tag(user_id) if is_change else None
            # ВАЖНО: сохраняем именно число, а не сам объект old_registry - ниже
            # save_nickname_tag() достаёт ту же самую запись из той же сессии
            # SQLAlchemy (identity map) и меняет message_id ПРЯМО В ЭТОМ ЖЕ объекте.
            # Если хранить ссылку на old_registry, к моменту проверки в нём уже
            # окажется НОВЫЙ message_id - из-за этого старое сообщение и не удалялось.
            old_message_id = old_registry.message_id if old_registry else None

            db.save_nickname_tag(user_id, name, nickname, tag, message_id=message.message_id)
            try:
                db.remember_nickname_topic_message(user_id, message.chat.id, message.message_id)
            except Exception as exc:
                # The nickname was already saved; do not invalidate a good
                # registration merely because optional cleanup tracking failed.
                logger.warning("Не удалось сохранить ID команды регистрации %s: %s", message.message_id, exc)

            # Раньше человек попадал в список участников (в ожидание) только когда
            # САМ нажимал "УЧАСТВОВАТЬ" в личке с ботом - если он этого не делал,
            # он просто не существовал как участник, хотя ник/тег уже сохранил.
            # Теперь запись в ожидании создаётся сразу же здесь - дальше человеку
            # остаётся только зайти в бота и выбрать роль, когда сбор откроется.
            participant = db.get_participant(user_id)
            if not participant:
                db.add_participant({
                    'user_id': user_id,
                    'name': name,
                    'username': message.from_user.username,
                    'game_nickname': nickname,
                    'game_tag': tag,
                    'role': ParticipantRole.PENDING,
                    'tickets': 0,
                    'ruby_amount': 0,
                    'total_price': 0,
                })
            elif participant.role == ParticipantRole.PENDING:
                db.update_participant(user_id, {'game_nickname': nickname, 'game_tag': tag})

        # Удаляем старое сообщение с прошлым ником/тегом из темы, если оно есть и это не тот же самый апдейт
        if is_change and old_message_id and old_message_id != message.message_id:
            try:
                await message.bot.delete_message(message.chat.id, old_message_id)
            except Exception as e:
                logger.warning(
                    f"Не удалось удалить старое сообщение ник/тега пользователя {user_id} "
                    f"(message_id={old_message_id}): {e}. "
                    "Скорее всего у бота нет прав администратора с доступом 'Удаление сообщений' в группе."
                )

        try:
            crown = admin_badge(message.from_user.id)
            confirm_text = (
                f"✅ {crown}Ник и тег обновлены: *{sanitize_text(nickname)}* тег *{sanitize_text(tag)}*"
                if is_change else
                f"✅ {crown}Ник и тег сохранены: *{sanitize_text(nickname)}* тег *{sanitize_text(tag)}*\n"
                "Вы в списке ожидания - зайдите в бота и нажмите «🎟 УЧАСТВОВАТЬ», когда откроется сбор."
            )
            sent = await message.reply(confirm_text, parse_mode="Markdown")
            asyncio.create_task(delete_message_after_delay(message.bot, sent.chat.id, sent.message_id, 5))
        except Exception as e:
            logger.warning(f"Не удалось подтвердить сохранение ник/тега: {e}")

    except Exception as e:
        logger.error(f"Ошибка в handle_nickname_topic_message: {e}")

@group_router.message(F.left_chat_member)
async def handle_member_left_group(message: Message):
    """Когда участник выходит из группы (или его кикнули) - удаляем его ник/тег
    из базы и стираем его сообщение "+ник/*ник" из темы «Ники и теги», чтобы
    список не засорялся записями людей, которых уже нет в группе.

    Раньше это ловилось через chat_member-событие (ChatMemberUpdatedFilter) - но
    такие события ненадёжны (см. handle_member_joined_group) и иногда ложно
    срабатывали для людей, которые на самом деле остались в группе - у них
    просто пропадали ник/тег из регистрации, хотя профиль участника оставался.
    left_chat_member - обычное сервисное сообщение о выходе, надёжнее."""
    try:
        nickname_chat_id = get_nickname_chat_id()
        if nickname_chat_id and message.chat.id != nickname_chat_id:
            return

        user = message.left_chat_member
        if user.is_bot:
            return
        user_id = user.id

        with Database() as db:
            old_message_id = db.delete_nickname_tag(user_id)

        if old_message_id:
            try:
                await message.bot.delete_message(message.chat.id, old_message_id)
            except Exception as e:
                logger.warning(f"Не удалось удалить сообщение ник/тега вышедшего пользователя {user_id}: {e}")

    except Exception as e:
        logger.error(f"Ошибка в handle_member_left_group: {e}")

@group_router.message(F.new_chat_members)
async def handle_member_joined_group(message: Message):
    """Раньше сюда же было прицеплено видео-приветствие новым участникам
    (data/privetstvie.mp4 + текст "Добро пожаловать") - убрано по просьбе
    (больше не актуально). Осталась только просьба отметиться в модуле
    активности - это отдельная, всё ещё активно используемая функция.

    Ботов (в том числе самого себя при добавлении в группу) не трогаем.

    Раньше вступление ловилось через chat_member-событие (ChatMemberUpdatedFilter)
    - но Telegram присылает такие события ботам, только если бот администратор
    группы, и это не всегда надёжно. new_chat_members - обычное сервисное
    сообщение в чате о вступлении, которое бот видит просто будучи участником
    группы, без дополнительных условий - более надёжный способ."""
    try:
        if not get_activity_module_enabled():
            return
        for user in message.new_chat_members:
            if user.is_bot:
                continue
            await send_activity_check_greeting(message.bot, message.chat.id, user)
    except Exception as e:
        logger.error(f"Ошибка в handle_member_joined_group: {e}")

# ===== МОДУЛЬ АКТИВНОСТИ ГРУППЫ: ПРОСТАЯ ОТМЕТКА АКТИВНОСТИ ПРИ ВХОДЕ =====
# Раньше тут был мьют + капча "я не бот" с автокиком по таймауту - убрали:
# слишком рискованно (см. инцидент, когда тестовый прогон реально выгнал живого
# участника из группы, который просто не успел заметить сообщение). Теперь -
# только вежливая просьба отметиться, без каких-либо последствий, если
# проигнорировать. Решение об удалении кого-либо - только вручную у админа,
# через "👥 Активность пользователей" → "🗑 Удалить вручную".

def _activity_check_keyboard(user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Я активный", callback_data=f"actverify_{user_id}")
    ]])

async def send_activity_check_greeting(bot, chat_id: int, user):
    """Просто приветствие с кнопкой "Я активный" - без мьюта, без таймаута,
    без каких-либо последствий, если не нажать. Нужно только чтобы человек
    сразу попал в трекинг активности, не дожидаясь первого сообщения."""
    try:
        await bot.send_message(
            chat_id,
            f"🔍 *Проверка активности*\n\n"
            f"{sanitize_text(user.full_name)}, нажмите кнопку ниже, чтобы отметиться как активный участник:",
            reply_markup=_activity_check_keyboard(user.id),
            parse_mode="Markdown"
        )
    except Exception as e:
        logger.warning(f"Не удалось отправить проверку активности {user.id} в {chat_id}: {e}")

@group_router.callback_query(F.data.startswith("actverify_"))
async def handle_activity_check_verify(callback: CallbackQuery):
    target_id = int(callback.data[len("actverify_"):])
    if callback.from_user.id != target_id:
        await callback.answer("Это не ваша кнопка 🙂", show_alert=True)
        return

    chat_id = callback.message.chat.id
    with Database() as db:
        db.mark_chat_member_verified(chat_id, target_id, callback.from_user.full_name, callback.from_user.username)

    try:
        await callback.message.edit_text(f"✅ {sanitize_text(callback.from_user.full_name)} отметился(-ась) как активный участник.")
    except Exception:
        pass

    await callback.answer("✅ Отмечено!")

class PartyTopicCleanMiddleware(BaseMiddleware):
    """Держит Party-топик только для служебных сообщений и администраторов.

    Любое сообщение обычного пользователя в привязанном Party-топике удаляется
    до обработки хендлерами. Администратор определяется по фактическому статусу
    Telegram (creator/administrator), а не только по внутреннему списку SCM.
    Анонимные сообщения администратора от имени группы (sender_chat) сохраняем.
    """
    async def __call__(self, handler, event: Message, data):
        try:
            if event.chat.type not in ("group", "supergroup"):
                return await handler(event, data)

            party_chat_id = get_welcome_chat_id()
            party_topic_id = get_welcome_topic_id()
            second_chat_id, second_topic_id = get_collection_two_topic()
            protected_topics = {
                (chat_id, topic_id)
                for chat_id, topic_id in (
                    (party_chat_id, party_topic_id),
                    (second_chat_id, second_topic_id),
                )
                if isinstance(chat_id, int) and chat_id != 0
                and isinstance(topic_id, int) and topic_id > 0
            }
            if (event.chat.id, event.message_thread_id) not in protected_topics:
                return await handler(event, data)

            # Сообщение от имени самого чата — анонимный администратор.
            # Но обычный пользователь может писать от имени своего канала:
            # такие сообщения не должны обходить запрет.
            if event.sender_chat is not None:
                if event.sender_chat.id == event.chat.id:
                    return await handler(event, data)
                try:
                    await event.delete()
                except Exception as exc:
                    logger.warning(
                        "Не удалось удалить сообщение от канала %s из защищённого топика: %s",
                        event.sender_chat.id, exc,
                    )
                return None
            # Служебные сообщения и сообщения ботов не трогаем.
            if not event.from_user or event.from_user.is_bot:
                return await handler(event, data)

            # SCM-админов тоже оставляем: они могут быть назначены в самом
            # боте, даже если Telegram-роль администратора группы ещё не выдана.
            if is_admin(event.from_user.id):
                return await handler(event, data)

            is_group_admin = False
            try:
                member = await event.bot.get_chat_member(event.chat.id, event.from_user.id)
                is_group_admin = member.status in (
                    ChatMemberStatus.CREATOR,
                    ChatMemberStatus.ADMINISTRATOR,
                )
            except Exception as e:
                # При временной ошибке Telegram безопаснее НЕ удалить сообщение,
                # чем случайно стереть сообщение администратора.
                logger.warning(
                    "Не удалось проверить права пользователя %s в Party-топике: %s",
                    event.from_user.id, e
                )
                return await handler(event, data)

            if is_group_admin:
                return await handler(event, data)

            try:
                await event.delete()
                logger.info(
                    "Удалено сообщение обычного пользователя из Party-топика: user=%s message=%s",
                    event.from_user.id, event.message_id
                )
            except Exception as e:
                logger.warning(
                    "Не удалось удалить сообщение пользователя %s из Party-топика "
                    "(бот должен быть администратором группы с правом «Удалять сообщения»): %s",
                    event.from_user.id, e
                )

            # Не передаём удалённое сообщение дальше: оно не должно запускать
            # регистрацию ника, активность или другие групповые обработчики.
            return None
        except Exception as e:
            logger.exception("Ошибка очистки Party-топика: %s", e)
            return await handler(event, data)


class GroupActivityMiddleware(BaseMiddleware):
    """Модуль активности группы - на любое сообщение от человека в группе
    обновляет last_seen (создаёт запись, если её ещё нет - например бот
    подключился к уже существующей группе, и это первое сообщение "старого"
    участника) и +1 к счётчику сообщений за сегодняшний день - чтобы можно
    было видеть не только "когда последний раз писал", но и сколько дней из
    последних N человек реально был активен.

    Плюс, если включён "🔒 Барьер до отметки" (is_checkin_gate_enabled) -
    реальный барьер: пока человек не нажал "☀️ Я здесь" сегодня, его
    сообщения в этой группе УДАЛЯЮТСЯ (бот должен быть админом группы с
    правом удаления - без этого права delete просто тихо не сработает,
    сообщение останется, только текстовое напоминание всё равно придёт),
    с одним напоминанием нажать кнопку (не на каждое сообщение подряд)."""
    async def __call__(self, handler, event: Message, data):
        try:
            # БАГ, который это чинит: get_activity_module_enabled() сам по
            # себе ходит в базу - раньше он стоял ПЕРВЫМ условием в and-цепочке,
            # а Python вычисляет and слева направо, поэтому этот запрос к базе
            # выполнялся на КАЖДОЕ сообщение боту вообще (в личке тоже, не
            # только в группе), хотя дальше всё равно отсекалось проверкой типа
            # чата. Проверка типа чата и наличия from_user ничего не стоит -
            # переставили её первой, поэтому поход в базу теперь происходит
            # только для сообщений, которые реально могут что-то обновить.
            if (event.chat.type in ("group", "supergroup") and event.from_user
                    and not event.from_user.is_bot and get_activity_module_enabled()):

                # БАГ, который это чинит: раньше админы были освобождены от
                # барьера (not is_admin(...)) - по прямой просьбе убрано,
                # барьер теперь действует и на админов тоже, без исключений.
                if is_checkin_gate_enabled():
                    today_str = now_local().strftime('%Y-%m-%d')
                    # Барьер применяем, только если сегодняшняя кнопка вообще
                    # уже опубликована - иначе люди были бы заблокированы ещё
                    # до того, как у них появилась возможность отметиться
                    # (например сразу после запуска бота, до первой публикации).
                    if get_last_checkin_post_date() == today_str:
                        with Database() as db:
                            checked_in = db.has_checked_in_today(event.chat.id, event.from_user.id, today_str)
                        if not checked_in:
                            try:
                                await event.delete()
                            except Exception as e:
                                logger.debug(f"Не удалось удалить сообщение до отметки 'Я здесь' (нет прав админа в группе?): {e}")

                            with Database() as db:
                                already_nudged = db.was_gate_nudged_today(event.chat.id, event.from_user.id, today_str)
                                if not already_nudged:
                                    db.mark_gate_nudged(event.chat.id, event.from_user.id, today_str)
                                checked_count = len(db.get_today_checkin_user_ids(event.chat.id, today_str))

                            if not already_nudged:
                                try:
                                    nudge_msg = await event.bot.send_message(
                                        event.chat.id,
                                        f"🔒 {sanitize_text(event.from_user.full_name)}, чтобы писать в чат сегодня - "
                                        "сначала отметьтесь кнопкой ниже 👇",
                                        message_thread_id=event.message_thread_id,
                                        reply_markup=checkin_keyboard(event.chat.id, today_str, checked_count)
                                    )
                                    # Запоминаем id этого сообщения - удалим
                                    # его же, как только человек отметится
                                    # (см. handle_daily_checkin).
                                    with Database() as db:
                                        db.mark_gate_nudged(event.chat.id, event.from_user.id, today_str, message_id=nudge_msg.message_id)
                                except Exception as e:
                                    logger.debug(f"Не удалось отправить напоминание про 'Я здесь': {e}")
                            return

                with Database() as db:
                    db.touch_chat_member_activity(
                        event.chat.id, event.from_user.id,
                        event.from_user.full_name, event.from_user.username
                    )
                    db.increment_daily_activity(
                        event.chat.id, event.from_user.id, datetime.now().strftime('%Y-%m-%d')
                    )
        except Exception as e:
            logger.debug(f"Не удалось обновить активность участника: {e}")
        return await handler(event, data)

# Точный список текстов всех reply-кнопок меню по всему боту (и обычных
# пользовательских, и админских) - собран сверкой со всеми
# F.text == "..." / F.text.in_({...}) фильтрами в этом файле. Специально
# whitelist, а не "похоже на кнопку" по эмодзи в начале - чтобы никогда не
# задеть обычный текст от человека (ник, тег, сумму, текст анонса и т.п.),
# который тоже проходит через message-хендлеры.
KNOWN_MENU_BUTTON_TEXTS = {
    "🎟 УЧАСТВОВАТЬ", "👤 Профиль", "📋 Список", "📊 Статистика", "🏆 Рейтинг",
    "🆘 Поддержка", "ℹ️ Помощь", "⚙️ Панель администратора",
    "📋 История участия", "💎 Мой сбор (за алмазы)",
    "➕ Добавить второй профиль", "🔵 Переключиться на основной профиль",
    "🟣 Переключиться на второй профиль", "🗑 Удалить второй профиль",
    "🔙 Главное меню", "❌ Отменить участие в сборе", "➕ Докупить билеты",
    "🔄 Обновить сумму рубинов", "💰 Оплата",
    "🏆 Общий", "🏆 Победитель", "🎲 Гости",
    "💰 Донатер", "💎 Спонсор", "⬅️ Назад",
    "🤖 Авторежим", "🎛 Управление SCM вечеринок",
    "👥 Управление Учас/Гос", "📊 Статистика SCM", "📋 Финальный список",
    "🎮 Пригласить в игру", "🎯 Завершить сбор", "👑 Супер админ панель", "✅ Завершить/закрыть сбор",
    "🚀 Открыть сбор", "⏸ Закрыть сбор", "🔙 Назад к панели",
    "💰 Настройка оплаты/доп. пакетов", "📝 Настройка Анонса", "📣 Рассылка", "🎮 Сборы игроков",
    "➕ Система +", "📋 Список баллов", "🔄 Обнулить пользователю", "➕ Добавить в текущий сбор",
    "➕ Создать пользователя", "➕ Добавить в участники сбора", "➕ Создать / Добавить участников бота",
    "👥 Пользователи бота", "🚫 Без регистрации", "🔎 Поиск по нику/тегу", "⛔ Заблокированные", "🗑 Удаление участников", "👤 Управление пользователями", "🎲 Гости SCM",
    "📋 Предварительный список гостей", "✍️ Вставить список гостей",
    "🧾 Неподтверждённые чеки", "👥 Активность пользователей",
    "📊 Посмотреть активность", "✅ Список отметившихся", "❌ Список НЕ отметившихся",
    "🗑 Удалить вручную", "🔴 Выключить модуль",
    "🟢 Включить модуль", "🔄 Проверить сейчас", "◀️ Пред", "След ▶️", "🔙 Назад",
    "♻️ Сбросить активность",
    "🔒 Включить барьер до отметки", "🔓 Выключить барьер до отметки",
    "🧪 Тестовый сбор", "🔍 Сбор проверка", "✅ Перевести в реальный сбор", "❌ Завершить тестовый сбор",
    "💾 Бэкапы", "📤 Экспорт SCM", "📦 Экспорт SCM + Clicker ZIP", "📥 Импорт SCM", "👥 Привязка к группе", "🔄 Рассылка обновлений",
    "🔄 Сброс SCM", "📌 Привязка чата рассылок", "🕹 Ручной сбор", "🔁 Повторить анонс сбора", "🔗 Пригласить по ID",
    "➕ Управление системой +", "➕ Начислить баллы", "➖ Удалить баллы", "📩 Заявки на обнуление",
    "✏️ Редактор лимита для гостя", "🎯 Лимиты гостем",
    "💼 Зарплата админов группы", "➕ Добавить админа группы", "➖ Удалить админа группы",
    "📋 Список админов", "💰 Настроить зарплату", "📤 Отправить Е-баллы",
    "🎁 Розыгрыш", "🎁 Привязка топика (розыгрыш)", "⭐️ Привязка топика (Е-баллы)",
    "➕ Создать розыгрыш", "📋 Список розыгрыша", "➕ Добавить вручную", "❌ Удалить из списка",
    "🎁 Розыгрыши", "🧾 Все чеки", "🏁 Завершить розыгрыш",
    "👤 Раздел участника", "📌 Полезные возможности", "⚙️ Раздел администратора", "🆕 Что нового",
    "🔙 К разделам помощи", "🗑 Удалить с текущего сбора",
    "🎲 Хочу быть гостем", "🎖 Гость без очереди",
    "💎 Купить премиум", "💎 1 месяц", "💎 6 месяцев (-35%)", "💎 12 месяцев (-40%)",
    "💎 Настройки премиум", "✏️ Тариф 1 месяц", "✏️ Тариф 6 месяцев", "✏️ Тариф 12 месяцев",
    "🧾 Чеки премиум", "🔓 Включить безлимитный премиум", "🔒 Выключить безлимитный премиум",
    "🙈 Скрыть «Купить премиум» навсегда", "👁 Вернуть автопоказ «Купить премиум»",
}

# Известные слэш-команды бота - их сообщения тоже удаляются после обработки,
# по той же логике, что и кнопки меню (см. DeleteMenuButtonPressMiddleware
# ниже). Список сверен со всеми @router.message(Command("...")) в файле.
KNOWN_SLASH_COMMANDS = {
    "/start", "/profile", "/stats", "/list", "/guests", "/winner", "/info",
    "/support", "/payment", "/help", "/admin", "/finallist", "/invite", "/delete_me", "/nickname", "/tag",
}

def _is_known_slash_command(text: str) -> bool:
    """/admin, /admin@SCMPartyBot, /admin с аргументами (напр. "/start join")
    - всё это должно считаться командой /admin. Свободный текст, начинающийся
    с "/" случайно (например кто-то вставил дробь или путь) не совпадёт с
    известным списком и не тронется."""
    if not text or not text.startswith('/'):
        return False
    cmd = text.split()[0].split('@')[0]
    return cmd in KNOWN_SLASH_COMMANDS

class DeleteMenuButtonPressMiddleware(BaseMiddleware):
    """Удаляет собственное сообщение человека сразу после нажатия на кнопку
    меню (reply-кнопки в Telegram физически отправляют текст как обычное
    сообщение - оно остаётся в чате, если не удалить) ИЛИ после известной
    слэш-команды (/start, /admin, /profile и т.п.) - по той же причине.
    Только для личных чатов и только для ТОЧНОГО совпадения с известным
    текстом кнопки/командой - свободный текст (ник, тег, сумма и т.п.) не
    трогает. Удаление - ПОСЛЕ отработки хендлера (а не до), чтобы сам
    хендлер ещё успел прочитать message.text/message.message_id, если это
    ему нужно."""
    async def __call__(self, handler, event: Message, data):
        result = await handler(event, data)
        try:
            if event.chat.type == "private" and event.text and (
                event.text in KNOWN_MENU_BUTTON_TEXTS or _is_known_slash_command(event.text)
            ):
                await event.bot.delete_message(event.chat.id, event.message_id)
        except Exception:
            pass
        return result

async def maybe_run_inactivity_check(bot):
    """Раз в сутки (вызывается из сторожевого цикла) чистит трекинг от тех, кто
    уже сам вышел/был удалён из группы - никого не предупреждает и не кикает
    автоматически. Кого удалять за неактивность - решает только админ вручную,
    через «👥 Активность пользователей» → «🗑 Удалить вручную»."""
    if not get_activity_module_enabled():
        return

    chat_id = get_welcome_chat_id()
    if not chat_id:
        return

    with Database() as db:
        members = db.get_all_chat_members_activity(chat_id)
        member_ids = [m.user_id for m in members]

    for user_id in member_ids:
        try:
            cm = await bot.get_chat_member(chat_id, user_id)
            if cm.status in ("left", "kicked"):
                with Database() as db:
                    db.delete_chat_member_activity(chat_id, user_id)
        except Exception as e:
            logger.warning(f"Модуль активности: не удалось проверить статус {user_id}: {e}")

ACTIVITY_PAGE_SIZE = 15
# Подробные списки (build_activity_split_list_text) показывают по каждому
# человеку ещё и разбивку по дням - занимает 2 строки на человека вместо
# одной, поэтому страница короче, чтобы сообщение не упиралось в лимит
# Telegram на длину (4096 символов) при большом периоде отслеживания.
ACTIVITY_DETAIL_PAGE_SIZE = 8

def get_activity_stats(chat_id: int) -> tuple:
    """Возвращает (текст_статистики, список_ВСЕХ_отслеживаемых) - список
    отсортирован от самых давно неактивных к менее давним. Статистика теперь
    только про ФАКТ нажатия кнопки "☀️ Я здесь" - раньше здесь же считалось
    "активен/молчит" по любому сообщению вообще (пассивный трекинг), что
    вводило в заблуждение: выглядело так, будто "активны" все, кто хоть
    что-то написал в группе, даже без нажатия кнопки."""
    with Database() as db:
        members = db.get_all_chat_members_activity(chat_id)

    now = now_local()  # БАГ: раньше datetime.now() - серверное (UTC) время, не московское
    all_sorted = sorted(members, key=lambda m: m.last_seen)

    today_str = now.strftime('%Y-%m-%d')
    since_date_str = (now - timedelta(days=config.ACTIVITY_INACTIVITY_DAYS - 1)).strftime('%Y-%m-%d')
    with Database() as db:
        today_checkin_count = len(db.get_today_checkin_user_ids(chat_id, today_str))
        checkin_days_map = db.get_checkin_days_by_user(chat_id, since_date_str)
    ever_checked_in = len(checkin_days_map)

    enabled = get_activity_module_enabled()
    gate_on = is_checkin_gate_enabled()
    gate_line = (
        "🔒 *Барьер включён* - пока человек не отметится, его сообщения в группе удаляются"
        if gate_on else
        "🔓 Барьер выключен - отметки только для статистики, писать в группу можно без них"
    )
    last_post_at = get_last_checkin_post_at()
    if last_post_at:
        next_post = last_post_at + timedelta(hours=24)
        publish_line = f"☀️ Публикуется каждые 24 часа - следующая: {next_post.strftime('%d.%m %H:%M')}"
    else:
        publish_line = "☀️ Публикуется каждые 24 часа - первая появится в течение минуты после включения модуля"

    text = (
        "☀️ *ЕЖЕДНЕВНЫЕ ОТМЕТКИ «Я ЗДЕСЬ»*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"Модуль: {'🟢 включён' if enabled else '🔴 выключен'}\n"
        f"Отслеживается участников: *{len(members)}*\n"
        f"✅ Отметились сегодня: *{today_checkin_count}*\n"
        f"📅 Отмечались хотя бы раз за {config.ACTIVITY_INACTIVITY_DAYS} дн.: *{ever_checked_in}*\n\n"
        f"{publish_line}\n"
        f"{gate_line}\n\n"
        "Из группы автоматически никого не удаляет и не предупреждает - "
        "решение только за вами, через «🗑 Удалить вручную»."
    )
    return text, all_sorted

async def render_activity_main(callback: CallbackQuery):
    chat_id = get_welcome_chat_id()
    if not chat_id:
        await send_callback_with_background(
            callback,
            "👥 *АКТИВНОСТЬ ПОЛЬЗОВАТЕЛЕЙ ГРУППЫ*\n\n❌ Группа не привязана (Привязка к группе).",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="admin_manage_users")]]),
            parse_mode="Markdown"
        )
        return

    text, _ = get_activity_stats(chat_id)
    enabled = get_activity_module_enabled()

    rows = [
        [InlineKeyboardButton(text="📊 Посмотреть активность", callback_data="admin_activity_list_0")],
        [InlineKeyboardButton(text="🗑 Удалить вручную", callback_data="admin_activity_delmenu_0")],
        [InlineKeyboardButton(
            text="🔴 Выключить модуль" if enabled else "🟢 Включить модуль",
            callback_data="admin_activity_toggle"
        )],
        [InlineKeyboardButton(text="🔄 Проверить сейчас", callback_data="admin_activity_refresh")],
        [InlineKeyboardButton(text="🔙 Назад", callback_data="admin_manage_users")],
    ]
    await send_callback_with_background(callback, text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="Markdown")

def _activity_nav_row(prefix: str, page: int, total_pages: int) -> list:
    if total_pages <= 1:
        return []
    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton(text="◀️ Пред", callback_data=f"{prefix}{page - 1}"))
    nav_row.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
    if page < total_pages - 1:
        nav_row.append(InlineKeyboardButton(text="След ▶️", callback_data=f"{prefix}{page + 1}"))
    return [nav_row] if nav_row else []

async def render_activity_list(callback: CallbackQuery, page: int):
    """Экран ТОЛЬКО для просмотра - без кнопок удаления рядом с людьми, чтобы
    случайно никого не задеть. Показывает ФАКТ нажатия кнопки "☀️ Я здесь" -
    сколько дней из последних N человек реально отмечался и отметился ли
    сегодня. Раньше рядом показывалось ещё и "активен X/Y дн." по любому
    сообщению вообще - сбивало с толку, выглядело так, будто отметились все,
    кто хоть что-то написал в группе, даже не нажимая кнопку. Убрано - только
    явные отметки."""
    chat_id = get_welcome_chat_id()
    if not chat_id:
        await callback.answer("❌ Группа не привязана", show_alert=True)
        return

    _, all_members = get_activity_stats(chat_id)
    now = now_local()  # БАГ: раньше datetime.now() - серверное (UTC) время, не московское
    period_days = config.ACTIVITY_INACTIVITY_DAYS
    since_date_str = (now - timedelta(days=period_days - 1)).strftime('%Y-%m-%d')
    today_str = now.strftime('%Y-%m-%d')

    with Database() as db:
        checkin_days_map = db.get_checkin_days_by_user(chat_id, since_date_str)
        today_checkin_ids = db.get_today_checkin_user_ids(chat_id, today_str)

    total_pages = max(1, (len(all_members) + ACTIVITY_PAGE_SIZE - 1) // ACTIVITY_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    chunk = all_members[page * ACTIVITY_PAGE_SIZE: page * ACTIVITY_PAGE_SIZE + ACTIVITY_PAGE_SIZE]

    lines = ["☀️ *ОТМЕТКИ «Я ЗДЕСЬ» - ПРОСМОТР*", "━━━━━━━━━━━━━━━━━━━━━━", ""]
    if not chunk:
        lines.append("_Пока никто не отслеживается._")
    else:
        for i, m in enumerate(chunk, page * ACTIVITY_PAGE_SIZE + 1):
            label = f"@{m.username}" if m.username else m.full_name
            checkin_days = checkin_days_map.get(m.user_id, 0)
            today_mark = "✅ отметился сегодня" if m.user_id in today_checkin_ids else "❌ не отметился сегодня"
            lines.append(
                f"{i}. {sanitize_text(label)} — {today_mark}, "
                f"всего отметок: {checkin_days}/{period_days} дн."
            )

    rows = _activity_nav_row("admin_activity_list_", page, total_pages)
    rows.append([InlineKeyboardButton(text="🔙 Назад", callback_data="admin_activity_view")])

    await send_callback_with_background(callback, "\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="Markdown")

async def render_activity_delmenu(callback: CallbackQuery, page: int):
    """Экран ручного удаления - с кнопкой у каждого человека, но само нажатие
    ведёт на подтверждение, а не сразу кикает."""
    chat_id = get_welcome_chat_id()
    if not chat_id:
        await callback.answer("❌ Группа не привязана", show_alert=True)
        return

    _, all_members = get_activity_stats(chat_id)
    now = now_local()  # БАГ: раньше datetime.now() - серверное (UTC) время, не московское

    total_pages = max(1, (len(all_members) + ACTIVITY_PAGE_SIZE - 1) // ACTIVITY_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    chunk = all_members[page * ACTIVITY_PAGE_SIZE: page * ACTIVITY_PAGE_SIZE + ACTIVITY_PAGE_SIZE]

    text = (
        "🗑 *УДАЛИТЬ ВРУЧНУЮ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Список без привязки к автопорогу в 7 дней - можно удалить кого угодно "
        "из отслеживаемых. Нажатие спросит подтверждение, случайно никого не удалит."
    )
    rows = []
    for m in chunk:
        days_ago = (now - m.last_seen).days
        label = f"@{m.username}" if m.username else m.full_name
        days_label = f"{days_ago} дн." if days_ago > 0 else "сегодня"
        rows.append([InlineKeyboardButton(
            text=f"🗑 {label[:22]} ({days_label})",
            callback_data=f"admin_activity_kickask_{m.user_id}_{page}"
        )])

    rows += _activity_nav_row("admin_activity_delmenu_", page, total_pages)
    rows.append([InlineKeyboardButton(text="🔙 Назад", callback_data="admin_activity_view")])

    await send_callback_with_background(callback, text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="Markdown")

@router.callback_query(F.data == "admin_activity_view")
async def admin_activity_view(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    await render_activity_main(callback)
    await callback.answer()

@router.callback_query(F.data.startswith("admin_activity_list_"))
async def admin_activity_list(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    page = int(callback.data[len("admin_activity_list_"):])
    await render_activity_list(callback, page)
    await callback.answer()

@router.callback_query(F.data.startswith("admin_activity_delmenu_"))
async def admin_activity_delmenu(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    page = int(callback.data[len("admin_activity_delmenu_"):])
    await render_activity_delmenu(callback, page)
    await callback.answer()

@router.callback_query(F.data == "admin_activity_toggle")
async def admin_activity_toggle(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    new_state = not get_activity_module_enabled()
    set_activity_module_enabled(new_state)
    await callback.answer(f"✅ Модуль {'включён' if new_state else 'выключен'}")
    await render_activity_main(callback)

@router.callback_query(F.data == "admin_activity_refresh")
async def admin_activity_refresh(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    await callback.answer("⏳ Проверяю...")
    await maybe_run_inactivity_check(callback.bot)
    await render_activity_main(callback)

@router.callback_query(F.data.startswith("admin_activity_kickask_"))
async def admin_activity_kickask(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    rest = callback.data[len("admin_activity_kickask_"):]
    user_id_str, _, page_str = rest.rpartition("_")
    try:
        target_user_id = int(user_id_str)
        page = int(page_str)
    except ValueError:
        await callback.answer("❌ Ошибка", show_alert=True)
        return

    chat_id = get_welcome_chat_id()
    label = str(target_user_id)
    if chat_id:
        with Database() as db:
            m = db.get_chat_member_activity(chat_id, target_user_id)
        if m:
            label = f"@{m.username}" if m.username else m.full_name

    await send_callback_with_background(
        callback,
        f"⚠️ *Удалить {sanitize_text(label)} из группы?*\n\n"
        "Это кик (не бан навсегда) - человек сможет зайти заново по ссылке.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Да, удалить", callback_data=f"admin_activity_kickok_{target_user_id}_{page}")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data=f"admin_activity_delmenu_{page}")]
        ]),
        parse_mode="Markdown"
    )
    await callback.answer()

@router.callback_query(F.data.startswith("admin_activity_kickok_"))
async def admin_activity_kick(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    rest = callback.data[len("admin_activity_kickok_"):]
    user_id_str, _, page_str = rest.rpartition("_")
    try:
        target_user_id = int(user_id_str)
        page = int(page_str)
    except ValueError:
        await callback.answer("❌ Ошибка", show_alert=True)
        return

    chat_id = get_welcome_chat_id()
    if not chat_id:
        await callback.answer("❌ Группа не привязана", show_alert=True)
        return

    try:
        await callback.bot.ban_chat_member(chat_id, target_user_id)
        await callback.bot.unban_chat_member(chat_id, target_user_id)
    except Exception as e:
        await callback.answer(f"❌ Не удалось удалить: {e}", show_alert=True)
        return

    with Database() as db:
        db.delete_chat_member_activity(chat_id, target_user_id)

    await callback.answer("✅ Удалён из группы")
    await render_activity_delmenu(callback, page)

@router.message(F.text == "🎟 УЧАСТВОВАТЬ")
@require_subscription
async def handle_join_button(message: Message, state: FSMContext):
    # Show both choices regardless of whether the other collection is active.
    # This menu must not vanish when collection 1 is already in progress.
    if message.chat.type != "private":
        await message.answer("Чтобы записаться на сбор, откройте личный чат с ботом.")
        return
    with Database() as db:
        slot_two = db.get_collection_slot(2)
        slot_two_time = db.get_collection_two_time()
        first_open = db.get_setting('collection_open', '0') == '1'
        first_time = db.get_setting('party_time', '')
    second_open = slot_two is not None and slot_two.status == "open"
    first_label = "🟢 Сбор №1" + (f" — {first_time}" if first_time else "")
    second_label = "🔵 Сбор №2" + (f" — {slot_two_time}" if slot_two_time else "")
    if not first_open:
        first_label += " (закрыт)"
    if not second_open:
        second_label += " (закрыт)"
    await message.answer(
        "🎉 Выберите сбор, в котором хотите участвовать.\n"
        "Оба сбора независимы: можно подать заявку в каждый отдельно.\n"
        f"Время по {config.BOT_TIMEZONE}.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=first_label[:64], callback_data="scm_choose:1")],
            [InlineKeyboardButton(text=second_label[:64], callback_data="scm_choose:2")],
        ]),
    )


@router.callback_query(F.data.startswith("scm_choose:"))
async def collection_participation_choice(callback: CallbackQuery, state: FSMContext):
    if callback.message.chat.type != "private":
        await callback.answer("Откройте личный чат с ботом.", show_alert=True)
        return
    choice = callback.data.split(":")[-1]
    if choice not in ("1", "2"):
        await callback.answer("Неизвестный сбор.", show_alert=True)
        return
    subscribed, reason = await check_subscription(callback.bot, callback.from_user.id)
    if not subscribed:
        await callback.answer(reason[:180], show_alert=True)
        return
    if choice == "1":
        await callback.answer()
        await process_join(
            callback.message, state,
            real_user_id=callback.from_user.id,
            full_name=callback.from_user.full_name,
            username=callback.from_user.username,
        )
        return
    with Database() as db:
        slot = db.get_collection_slot(2)
        entry = db.get_collection_entry(2, callback.from_user.id)
        limits = db.get_collection_two_limits() if slot and slot.status == "open" else {}
        capacity = db.get_collection_two_capacity() if slot and slot.status == "open" and entry is None else None
        pending_topups = (
            sum(t.quantity for t in db.get_collection_two_topups(
                status="pending_review", user_id=callback.from_user.id
            ) if t.role == entry.role)
            if entry is not None and entry.role in ("donat", "ruby") else 0
        )
    if slot is None or slot.status != "open":
        await callback.answer("Сбор №2 сейчас закрыт.", show_alert=True)
        return
    if entry is None:
        options = []
        dealer = capacity["donat"]
        sponsor = capacity["ruby"]
        tickets = capacity["tickets"]
        if dealer["free"] > 0 and tickets["free"] > 0:
            options.append([InlineKeyboardButton(
                text=f"🎟 Дилер — свободно {dealer['free']}",
                callback_data="scm2_role:donat",
            )])
        if sponsor["free"] > 0:
            options.append([InlineKeyboardButton(
                text=f"💎 Спонсор — свободно {sponsor['free']}",
                callback_data="scm2_role:ruby",
            )])
        if limits.get("guest", 0) > 0:
            options.append([InlineKeyboardButton(text="🎲 Гость", callback_data="scm2_role:guest")])
            with Database() as db:
                e_guest = db.get_collection_two_e_guest_availability()
                wallet_chat = db.get_guest_wallet_chat_id()
                e_balance = db.get_user_plus_total(wallet_chat, callback.from_user.id) if wallet_chat else 0
            if e_guest["available"] > 0 and e_balance >= e_guest["cost"]:
                options.append([InlineKeyboardButton(
                    text=f"🎖 Гость без очереди за {e_guest['cost']} Е",
                    callback_data="scm2_eguest:start",
                )])
        if not options:
            await callback.answer("Свободных ролей во втором сборе нет.", show_alert=True)
            return
        availability = (
            f"🎟 Дилеры: занято {dealer['occupied']}/{dealer['limit']} · "
            f"💎 Спонсоры: занято {sponsor['occupied']}/{sponsor['limit']}\n"
            "Место резервируется при вводе количества, до отправки чека."
        )
        await callback.message.answer(
            "🔵 Сбор №2 — выберите роль:\n" + availability,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=options),
        )
    elif entry.receipt_status == "rejected" and entry.role in ("donat", "ruby"):
        if slot.mode == "test":
            await callback.message.answer(
                "🧪 Тестовый сбор №2: чеки не требуются. "
                "Если заявка отклонена, обратитесь к администратору.",
            )
        else:
            await state.clear()
            await state.set_state(SecondCollectionUserStates.waiting_receipt)
            amount = (
                f"🎫 Билетов: {entry.tickets} · {entry.total_price} ₽"
                if entry.role == "donat"
                else f"💎 Алмазов: {entry.ruby_amount}"
            )
            await callback.message.answer(
                "❌ Администратор отклонил предыдущий чек сбора №2.\n"
                f"{amount}\n\n"
                "🧾 Пришлите сюда новое фото чека или документ. "
                "Чтобы изменить роль или количество, сначала отзовите заявку.",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(
                        text="🚫 Отозвать заявку и выбрать заново",
                        callback_data="scm2_cancel_request",
                    )
                ]]),
            )
    elif entry.receipt_status == "pending":
        await callback.message.answer(
            "⏳ Ваш чек сбора №2 уже ожидает проверки администратора. "
            "Повторно отправлять его пока не нужно.",
        )
    elif entry.receipt_status == "approved":
        current_count = entry.tickets if entry.role == "donat" else entry.ruby_amount
        await callback.message.answer(
            "✅ Ваше участие в сборе №2 подтверждено.\n"
            + format_collection_two_quantity_summary(
                entry.role, current_count, pending=pending_topups,
                total_price=entry.total_price,
            )
            + "\n\nОсновной чек повторно отправлять не нужно. "
            "Докупки проверяются отдельно.",
            parse_mode=None,
        )
    else:
        can_send = (
            slot.mode != "test"
            and entry.role in ("donat", "ruby")
            and entry.receipt_status == "not_submitted"
        )
        controls = ([[
            InlineKeyboardButton(
                text="🧾 Отправить чек в сбор №2",
                callback_data="scm2_send_receipt",
            ),
        ]] if can_send else [])
        if entry.approved_at is None and entry.receipt_status in (
            "not_submitted", "not_required", "rejected"
        ):
            controls.append([InlineKeyboardButton(
                text="🚫 Отозвать заявку и выбрать заново",
                callback_data="scm2_cancel_request",
            )])
        role_label = {"donat": "Дилер", "ruby": "Спонсор", "guest": "Гость"}.get(entry.role, entry.role)
        status_label = {
            "not_submitted": "ожидается чек",
            "not_required": "чек не требуется",
            "redeemed_e": "оплачено Е-баллами, участие гостем подтверждено",
            "rejected": "чек отклонён",
        }.get(entry.receipt_status, entry.receipt_status)
        await callback.message.answer(
            f"🔵 Сбор №2. Роль: {role_label}.\n"
            f"Статус заявки: {status_label}.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=controls) if controls else None,
            parse_mode=None,
        )
    await callback.answer()



@router.callback_query(F.data == "scm2_eguest:start")
async def collection_two_e_guest_start(callback: CallbackQuery):
    if callback.message.chat.type != "private":
        await callback.answer("Откройте личный чат с ботом.", show_alert=True)
        return
    subscribed, reason = await check_subscription(callback.bot, callback.from_user.id)
    if not subscribed:
        await callback.answer(reason[:180], show_alert=True)
        return
    with Database() as db:
        slot = db.get_collection_slot(2)
        entry = db.get_collection_entry(2, callback.from_user.id)
        offer = db.get_collection_two_e_guest_availability()
        chat_id = db.get_guest_wallet_chat_id()
        balance = db.get_user_plus_total(chat_id, callback.from_user.id) if chat_id else 0
    if slot is None or slot.status != "open" or entry is not None or offer["available"] <= 0:
        await callback.answer("Нет свободных мест или заявка уже подана.", show_alert=True)
        return
    if balance < offer["cost"]:
        await callback.answer(f"Нужно {offer['cost']} Е, доступно {balance} Е.", show_alert=True)
        return
    await callback.message.answer(
        "🎖 Гость без очереди — сбор №2\n\n"
        f"Стоимость: {offer['cost']} Е\n"
        f"Общий баланс: {balance} Е\n"
        f"Останется: {balance-offer['cost']} Е\n\n"
        "Е-баллы будут списаны сразу после подтверждения, а роль гостя "
        "будет назначена автоматически. Повторная регистрация не требуется.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(
                text=f"✅ Списать {offer['cost']} Е и стать гостем",
                callback_data=f"scm2_eguest:pay:{offer['cost']}",
            ),
            InlineKeyboardButton(text="❌ Отмена", callback_data="scm_choose:2"),
        ]]),
        parse_mode=None,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("scm2_eguest:pay:"))
async def collection_two_e_guest_pay(callback: CallbackQuery, state: FSMContext):
    if callback.message.chat.type != "private":
        await callback.answer("Откройте личный чат с ботом.", show_alert=True)
        return
    subscribed, reason = await check_subscription(callback.bot, callback.from_user.id)
    if not subscribed:
        await callback.answer(reason[:180], show_alert=True)
        return
    try:
        raw = callback.data.split(":")
        if len(raw) != 3 or not raw[2].isascii() or not raw[2].isdecimal():
            raise ValueError("Некорректная кнопка оплаты")
        cost = int(raw[2])
        with Database() as db:
            payment = db.redeem_collection_two_e_guest(
                callback.from_user.id, cost,
                display_name=callback.from_user.full_name,
                username=callback.from_user.username or "",
            )
    except ValueError as exc:
        await callback.answer(str(exc)[:180], show_alert=True)
        return
    except Exception:
        logger.exception("Ошибка покупки гостя за Е во втором сборе")
        await callback.answer("Ошибка проведения оплаты, проверьте баланс и повторите позже", show_alert=True)
        return
    await state.clear()
    await update_collection_two_slots_message(callback.bot)
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await callback.message.answer(
        "🎉 Вы стали гостем сбора №2 без очереди!\n"
        f"Списано {payment['charged']} Е, остаток {payment['balance']} Е.\n"
        "Ваша роль уже подтверждена. Чек и одобрение администратора не требуются.",
        parse_mode=None,
    )
    await notify_collection_two_superadmins(
        callback.bot,
        f"🎖 Гость за Е в сборе №2: {callback.from_user.id}. "
        f"Списано {payment['charged']} Е, роль подтверждена автоматически.",
        "collection_two_guest_candidates",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("scm2_role:"))
async def collection_two_select_role(callback: CallbackQuery, state: FSMContext):
    if callback.message.chat.type != "private":
        await callback.answer("Откройте личный чат с ботом.", show_alert=True)
        return
    role = callback.data.split(":")[-1]
    if role not in ("donat", "ruby", "guest"):
        await callback.answer("Некорректная роль.", show_alert=True)
        return
    subscribed, reason = await check_subscription(callback.bot, callback.from_user.id)
    if not subscribed:
        await callback.answer(reason[:180], show_alert=True)
        return
    with Database() as db:
        slot = db.get_collection_slot(2)
        if slot is None or slot.status != "open":
            await callback.answer("Сбор №2 закрыт.", show_alert=True)
            return
        if db.get_collection_entry(2, callback.from_user.id):
            await callback.answer("Вы уже подали заявку в сбор №2.", show_alert=True)
            return
        limits = db.get_collection_two_limits()
        if limits.get(role, 0) == 0:
            await callback.answer("Эта роль недоступна во втором сборе.", show_alert=True)
            return
        capacity = db.get_collection_two_capacity()
        if role in ("donat", "ruby") and capacity[role]["free"] <= 0:
            await callback.answer(
                f"Места для {'дилеров' if role == 'donat' else 'спонсоров'} №2 "
                f"закончились: занято {capacity[role]['occupied']} "
                f"из {capacity[role]['limit']}.",
                show_alert=True,
            )
            return
        settings = json.loads(slot.settings_json or "{}")
        min_quantity = settings.get("min_tickets", 1) if role == "donat" else settings.get("min_ruby", 1)
        if type(min_quantity) is not int or not 1 <= min_quantity <= 1000:
            min_quantity = 1
        if role == "donat" and capacity["tickets"]["free"] < min_quantity:
            await callback.answer(
                "Недостаточно билетов для минимальной заявки второго сбора: "
                f"осталось {capacity['tickets']['free']}.", show_alert=True,
            )
            return
        if role == "guest":
            try:
                db.register_collection_two(
                    callback.from_user.id, "guest",
                    display_name=callback.from_user.full_name,
                    username=callback.from_user.username or "",
                )
            except ValueError as exc:
                await callback.answer(str(exc)[:180], show_alert=True)
                return
    if role == "guest":
        await callback.message.answer("🔵 Вы подали заявку на гостевое место сбора №2. Дождитесь подтверждения администратора.")
        await notify_collection_two_superadmins(
            callback.bot,
            f"🎲 Новая заявка гостя во второй сбор от {callback.from_user.id}.",
            "collection_two_guest_candidates",
        )
        await maybe_trigger_collection_two_randomizer(callback.bot)
        await update_collection_two_slots_message(callback.bot)
    else:
        await state.clear()
        await state.update_data(collection_two_role=role)
        await state.set_state(CollectionTwoQuantityStates.waiting_quantity)
        label = "билетов" if role == "donat" else "алмазов"
        await callback.message.answer(
            f"🔵 Сбор №2. Введите количество {label} числом (от {min_quantity}):",
            reply_markup=Keyboards.back_only_keyboard(),
        )
    await callback.answer()


async def begin_collection_two_receipt_after_registration(state: FSMContext, user_id: int):
    """Accept the next photo/document immediately after a paid slot-two signup."""
    with Database() as db:
        slot = db.get_collection_slot(2)
        entry = db.get_collection_entry(2, user_id)
        needs_receipt = (
            slot is not None and slot.status == "open" and slot.mode != "test"
            and entry is not None and entry.role in ("donat", "ruby")
            and entry.receipt_status in ("not_submitted", "rejected")
            and (entry.role == "ruby" or (entry.total_price or 0) > 0)
        )
    if needs_receipt:
        await state.set_state(SecondCollectionUserStates.waiting_receipt)
    else:
        await state.clear()


@router.callback_query(F.data.startswith("scm2_quantity:"))
async def collection_two_select_quantity(callback: CallbackQuery, state: FSMContext):
    if callback.message.chat.type != "private":
        await callback.answer("Откройте личный чат с ботом.", show_alert=True)
        return
    try:
        _, role, raw_amount = callback.data.split(":")
        amount = int(raw_amount)
    except (ValueError, AttributeError):
        await callback.answer("Неверное количество.", show_alert=True)
        return
    if role not in ("donat", "ruby") or not 1 <= amount <= 1000:
        await callback.answer("Недопустимый вариант.", show_alert=True)
        return
    subscribed, reason = await check_subscription(callback.bot, callback.from_user.id)
    if not subscribed:
        await callback.answer(reason[:180], show_alert=True)
        return
    error = await save_collection_two_quantity(callback.message, callback.from_user, role, amount)
    if error:
        await callback.answer(error[:180], show_alert=True)
        return
    await begin_collection_two_receipt_after_registration(state, callback.from_user.id)
    await callback.answer()


@router.message(CollectionTwoQuantityStates.waiting_quantity)
async def collection_two_quantity_message(message: Message, state: FSMContext):
    value = (message.text or "").strip()
    if value == "⬅️ Назад":
        await state.clear()
        await message.answer("Выбор количества отменён. Нажмите «🎟 УЧАСТВОВАТЬ», чтобы начать снова.",
                             reply_markup=Keyboards.main_keyboard(is_admin_user=is_admin(message.from_user.id)))
        return
    if not value.isascii() or not value.isdecimal():
        await message.answer("Введите количество целым числом, например: 3.")
        return
    amount = int(value)
    if not 1 <= amount <= 1000:
        await message.answer("Количество должно быть от 1 до 1000.")
        return
    payload = await state.get_data()
    role = payload.get("collection_two_role")
    if role not in ("donat", "ruby"):
        await state.clear()
        await message.answer("Выбор роли устарел. Начните регистрацию заново.")
        return
    subscribed, reason = await check_subscription(message.bot, message.from_user.id)
    if not subscribed:
        await message.answer(reason)
        return
    error = await save_collection_two_quantity(message, message.from_user, role, amount)
    if error:
        await message.answer(error)
        return
    await begin_collection_two_receipt_after_registration(state, message.from_user.id)


async def save_collection_two_quantity(message: Message, user, role: str, amount: int):
    try:
        with Database() as db:
            entry = db.register_collection_two(
                user.id, role, amount,
                display_name=user.full_name,
                username=user.username or "",
            )
            price = entry.total_price
            slot = db.get_collection_slot(2)
            settings = json.loads(slot.settings_json or "{}")
            test = slot.mode == "test"
    except ValueError as exc:
        return str(exc)
    if test:
        instructions = "\n🧪 Тестовый сбор: вы записаны без оплаты и чека."
    elif role == "ruby" and settings.get("sponsor_payment_required") is False:
        instructions = "\n💎 Денежный перевод не нужен. Пришлите сюда скриншот алмазов следующим сообщением."
    elif price:
        details = settings.get("payment_details", "") if role == "donat" else ""
        instructions = (f"\nСтоимость: {price} ₽. Пришлите сюда фото чека следующим сообщением."
                        + (f"\n{details}" if details else ""))
    else:
        instructions = "\nРеквизиты не настроены. Не переводите деньги."
    await message.answer(
        "🔵 Заявка сохранена. " +
        (f"Билетов: {amount}." if role == "donat" else f"Алмазов: {amount}.") +
        instructions, parse_mode=None,
        reply_markup=Keyboards.main_keyboard(is_admin_user=is_admin(user.id)),
    )
    await update_collection_two_slots_message(message.bot)
    return None

async def process_join(message: Message, state: FSMContext, real_user_id: int = None, full_name: str = None, username: str = None):
    try:
        real_user_id = real_user_id if real_user_id is not None else message.from_user.id
        full_name = full_name if full_name is not None else message.from_user.full_name
        username = username if username is not None else message.from_user.username

        with Database() as db:
            user_id = db.get_effective_user_id(real_user_id)
            is_second_profile = user_id != real_user_id
            participant = db.get_participant(user_id)

            # Если чек ожидает проверки — показываем статус, иначе разрешаем повторную отправку.
            if participant and participant.role == ParticipantRole.PENDING and participant.pending_role in (ParticipantRole.DONAT, ParticipantRole.RUBY):
                pending_user_id = int(participant.user_id)
                pending_role = participant.pending_role
                receipt_status = participant.receipt_status or 'none'
                pending_tickets = int(participant.pending_tickets or 0)
                pending_ruby_amount = int(participant.pending_ruby_amount or 0)
                pending_total_price = int(participant.pending_total_price or 0)

                if receipt_status == 'pending':
                    role_label = 'донатера' if pending_role == ParticipantRole.DONAT else 'спонсора'
                    amount_line = (
                        f"🎫 Билетов: {pending_tickets} · {pending_total_price}₽"
                        if pending_role == ParticipantRole.DONAT
                        else f"💎 Рубинов: {pending_ruby_amount}"
                    )
                    await message.answer(
                        "🧾 *Ваш чек уже на проверке.*\n\n"
                        f"Роль: {role_label}\n{amount_line}\n\n"
                        "Повторно отправлять чек не нужно. Администратор увидит его в «🧾 Все чеки».",
                        parse_mode="Markdown"
                    )
                    return

                # rejected/none: восстанавливаем обычный сценарий отправки
                # чека с уже выбранной ролью и суммой.
                temp_data.setdefault(pending_user_id, {})
                temp_data[pending_user_id]['role'] = (
                    'donat' if pending_role == ParticipantRole.DONAT else 'ruby'
                )
                temp_data[pending_user_id]['tickets'] = pending_tickets
                temp_data[pending_user_id]['ruby_amount'] = pending_ruby_amount
                temp_data[pending_user_id]['total_price'] = pending_total_price

                if pending_role == ParticipantRole.DONAT:
                    pay_info = get_active_payment_info()
                    await message.answer(
                        "🧾 *Отправьте чек повторно*\n\n"
                        f"🎫 Билетов: *{pending_tickets}*\n"
                        f"💵 Сумма: *{pending_total_price}₽*\n"
                        f"💳 Способ: {sanitize_text(pay_info['method_name'])}\n"
                        f"📝 Реквизиты: {sanitize_text(pay_info['details'])}\n\n"
                        "Пришлите сюда фото чека.",
                        reply_markup=Keyboards.back_only_keyboard(),
                        parse_mode="Markdown"
                    )
                else:
                    await message.answer(
                        "🧾 *Отправьте скрин рубинов повторно*\n\n"
                        f"💎 Спонсор: *{pending_ruby_amount} рубинов*\n\n"
                        "Пришлите сюда фото/скрин рубинов — администратор проверит его.",
                        reply_markup=Keyboards.back_only_keyboard(),
                        parse_mode="Markdown"
                    )
                await state.set_state(RegistrationStates.waiting_receipt)
                return

            if participant and participant.role != ParticipantRole.PENDING:
                role_name = get_role_name(participant.role)
                role_emoji = get_role_emoji(participant.role)
                await message.answer(
                    f"✅ *Вы уже участвуете в SCM Party!*\n\n"
                    f"📌 Ваша роль: {role_emoji} {role_name}\n"
                    f"🎮 {sanitize_text(participant.game_nickname)}\n\n"
                    "Для просмотра профиля используйте /profile",
                    parse_mode="Markdown"
                )
                return

            # Сбор должен быть явно открыт администратором. Не блокируем только тех,
            # у кого прямо сейчас есть чек на проверке у админа (receipt_status='pending') -
            # им нужно доиграть уже начатую заявку. Всех остальных, включая тех, кого
            # сбросило в ожидание при закрытии сбора, при закрытом сборе не пускаем.
            collection_open = db.get_setting('collection_open', '0') == '1'
            has_pending_receipt = bool(participant and participant.receipt_status == 'pending')
            if not collection_open and not has_pending_receipt:
                await message.answer(
                    "⏸ *Сбор участников ещё не открыт*\n\n"
                    "Следите за анонсами - как только регистрация откроется, "
                    "вы сможете нажать «🎟 УЧАСТВОВАТЬ» снова.",
                    parse_mode="Markdown"
                )
                return

            if is_second_profile:
                # У второго профиля ник/тег уже заданы при его создании в "Профиле" -
                # отдельный реестр "Ники и теги" тут не нужен (он всегда про основной
                # Telegram-аккаунт, а не про второй профиль).
                if not participant:
                    await message.answer(
                        "❌ Второй профиль не найден. Зайдите в «👤 Профиль» и создайте его заново.",
                        parse_mode="Markdown"
                    )
                    return
            else:
                registry = db.get_nickname_tag(user_id)
                has_own_nick_tag = bool(participant and participant.game_nickname and participant.game_tag)

                # БАГ, который это чинит: если админ добавил человека вручную ("Создать
                # пользователя"/"Добавить в участники сбора") сразу с ником и тегом,
                # у Participant они уже есть, но отдельной записи в реестре "Ники и
                # теги" (заполняется только когда человек САМ пишет +ник в группе) для
                # него нет. Раньше это всегда блокировало "Участвовать" ошибкой "не
                # найден ваш ник и тег" - даже когда ник/тег на самом деле уже есть.
                if not registry and not has_own_nick_tag:
                    topic_link = get_topic_link(get_nickname_topic_id())

                    kb = None
                    if topic_link:
                        kb = InlineKeyboardMarkup(
                            inline_keyboard=[
                                [InlineKeyboardButton(text="📝 Перейти в тему «Ники и теги»", url=topic_link)]
                            ]
                        )

                    await message.answer(
                        "⚠️ *Не найден ваш ник и тег*\n\n"
                        "Сначала напишите в теме «Ники и теги» в нашей группе строку вида:\n"
                        "`+ник ВАШНИК  тег ВАШТЕГ`\n\n"
                        "После этого нажмите «🎟 УЧАСТВОВАТЬ» ещё раз.",
                        reply_markup=kb,
                        parse_mode="Markdown"
                    )
                    return

                if not participant:
                    participant_data = {
                        'user_id': user_id,
                        'name': full_name,
                        'username': username,
                        'game_nickname': registry.game_nickname,
                        'game_tag': registry.game_tag,
                        'role': ParticipantRole.PENDING,
                        'tickets': 0,
                        'ruby_amount': 0,
                        'total_price': 0,
                    }
                    participant = db.add_participant(participant_data)
                elif registry:
                    # Обновляем ник/тег на случай, если пользователь поменял их в группе.
                    # Если реестра нет (админ добавил вручную) - синхронизировать
                    # нечего, оставляем то, что уже задано у участника.
                    participant = db.update_participant(user_id, {
                        'game_nickname': registry.game_nickname,
                        'game_tag': registry.game_tag
                    })

            donat_count = len(db.get_participants_by_role(ParticipantRole.DONAT))
            ruby_count = len(db.get_participants_by_role(ParticipantRole.RUBY))
            guest_count = len(db.get_participants_by_role(ParticipantRole.GUEST))
            donat_pending = db.db.query(Participant).filter(
                Participant.role == ParticipantRole.PENDING,
                Participant.pending_role == ParticipantRole.DONAT,
                Participant.receipt_status == 'pending'
            ).count()
            ruby_pending = db.db.query(Participant).filter(
                Participant.role == ParticipantRole.PENDING,
                Participant.pending_role == ParticipantRole.RUBY,
                Participant.receipt_status == 'pending'
            ).count()

            max_donat = get_max_donat()
            max_ruby = get_max_ruby()
            max_guest = get_max_guest()
            if donat_count + donat_pending >= max_donat and ruby_count + ruby_pending >= max_ruby:
                full_text = (
                    "😢 *К сожалению, все места на SCM Party заняты!*\n\n"
                    + f"💰 Донатеры: {donat_count}/{max_donat}"
                    + (f" (+{donat_pending} на проверке)" if donat_pending else "")
                    + "\n"
                    + f"💎 Спонсоры: {ruby_count}/{max_ruby}"
                    + (f" (+{ruby_pending} на проверке)" if ruby_pending else "")
                    + "\n\nСледите за анонсами следующих SCM Party 🔥"
                )
                await message.answer(full_text, parse_mode="Markdown")
                return

            party_info = get_party_info()
            profile_note = "\n\n🔷 _Действуете от второго профиля_" if is_second_profile else ""
            role_lines = ""
            if party_info['max_donat'] > 0:
                role_lines += f"💰 Донатер - от {party_info['min_tickets']} билетов\n"
            if party_info['max_ruby'] > 0:
                role_lines += f"💎 Спонсор - от {party_info['min_ruby']} 💎\n"

            await message.answer(
                "🎉 *Отлично! Вы готовы участвовать в SCM Party!*\n\n"
                f"👤 {sanitize_text(participant.name)}\n"
                f"🎮 {sanitize_text(participant.game_nickname)}\n"
                f"🏷 {sanitize_text(participant.game_tag)}"
                f"{profile_note}\n\n"
                "⚠️ *Важно:* Вы можете выбрать ТОЛЬКО ОДНУ роль!\n"
                f"{role_lines}\n"
                "🎟 *Выберите роль в SCM Party:*",
                reply_markup=current_role_selection_keyboard(message.from_user.id),
                parse_mode="Markdown"
            )
            await state.set_state(RegistrationStates.waiting_choice)

    except Exception as e:
        logger.error(f"Ошибка в process_join: {e}")
        await message.answer("❌ Произошла ошибка. Попробуйте позже.")


@router.callback_query(F.data == "pj_join")
async def cb_process_join(callback: CallbackQuery, state: FSMContext):
    """Callback-версия кнопки «🎟 Участвовать» для личных уведомлений о старте
    сбора (см. notify_pending_users_collection_started) - обычная callback-
    кнопка, а не url=диплинк на этого же бота, чтобы не зависеть от того, как
    конкретный клиент Telegram обрабатывает переход по ссылке на чат, который
    и так уже открыт."""
    await callback.answer()
    await process_join(callback.message, state, real_user_id=callback.from_user.id,
                        full_name=callback.from_user.full_name, username=callback.from_user.username)

async def go_to_main_menu(message: Message, state: FSMContext):
    """Возврат в главное reply-меню (кнопка Назад из корня флоу)"""
    user_id = message.from_user.id
    if user_id in temp_data:
        del temp_data[user_id]
    await state.clear()
    is_admin_user = is_admin(user_id)
    await message.answer(
        "🔙 Отменено. Главное меню:",
        reply_markup=await main_keyboard_for(user_id, is_admin_user)
    )

# ===== ВЫБОР РОЛИ (кнопки снизу) =====

@router.message(RegistrationStates.waiting_choice, F.text == "⬅️ Назад")
async def role_choice_back(message: Message, state: FSMContext):
    await go_to_main_menu(message, state)

@router.message(RegistrationStates.waiting_choice, F.text == "🎲 Хочу быть гостем")
async def handle_guest_wish(message: Message, state: FSMContext):
    """"Хочу быть гостем" - НЕ назначает роль гостя напрямую (роль остаётся
    PENDING), а только помечает флагом is_guest=True. Финально гостем
    становится через рандомайзер (show_guest_randomizer_entry /
    maybe_trigger_auto_randomizer - оба теперь берут кандидатов ТОЛЬКО среди
    is_guest=True, а не среди вообще всех PENDING) или вручную решением
    админа. Раньше кандидатами в рандомайзер считались ВСЕ, кто просто ещё
    не выбрал роль - включая тех, кто на самом деле не в игре или не хочет
    участвовать вообще. Теперь только те, кто сам явно заявил желание."""
    real_user_id = message.from_user.id
    with Database() as db:
        user_id = db.get_effective_user_id(real_user_id)
        participant = db.get_participant(user_id)
        if not participant:
            await message.answer("❌ Профиль не найден, начните с «🎟 УЧАСТВОВАТЬ» заново.")
            await state.clear()
            return
        db.update_participant(user_id, {'is_guest': True})

    await state.clear()
    is_admin_user = is_admin(real_user_id)
    await message.answer(
        "🎲 *Заявка принята!*\n\n"
        "Вы в списке кандидатов на место гостя. Если админ подключит "
        "рандомайзер (или назначит вручную) - вам придёт уведомление.",
        reply_markup=await main_keyboard_for(real_user_id, is_admin_user),
        parse_mode="Markdown"
    )

@router.message(RegistrationStates.waiting_choice, F.text == "🎖 Гость без очереди")
async def handle_guest_no_queue(message: Message, state: FSMContext):
    """Награда системы "+": 100+ баллов репутации в группе меняются на место
    гостя НАПРЯМУЮ, минуя рандомайзер/ручной список - роль назначается сразу
    же. Баллы привязаны к РЕАЛЬНОМУ Telegram id (не к синтетическому id
    второго профиля - репутация принадлежит человеку, не игровому слоту),
    поэтому проверяем/списываем по real_user_id, а роль назначаем
    effective-профилю (тому, от чьего имени сейчас действует человек -
    основной или второй)."""
    real_user_id = message.from_user.id
    chat_id = get_shared_e_balance_chat_id()
    if not chat_id:
        await message.answer("❌ Группа не привязана.")
        return

    redeem_cost = get_plus_redeem_cost()
    plus_cap = get_plus_guest_slot_limit()
    try:
        with Database() as db:
            user_id = db.get_effective_user_id(real_user_id)
            remaining = db.redeem_primary_guest_slot(
                user_id, real_user_id, chat_id, redeem_cost, plus_cap,
            )
    except ValueError as exc:
        await message.answer(f"❌ {exc}", parse_mode=None)
        return
    await state.clear()
    is_admin_user = is_admin(real_user_id)
    await message.answer(
        "🎉 *Вы стали гостем без очереди!*\n\n"
        f"Списано {redeem_cost} баллов, осталось: {remaining}.\n\n"
        f"📅 {get_party_date()}\n\n🔥 Ждём вас на вечеринке!",
        reply_markup=await main_keyboard_for(real_user_id, is_admin_user),
        parse_mode="Markdown"
    )
    await update_party_slots_message(message.bot)

@router.message(RegistrationStates.waiting_choice, F.text.in_({"💰 Донатер", "💎 Спонсор"}))
async def handle_role_choice(message: Message, state: FSMContext):
    with Database() as db:
        user_id = db.get_effective_user_id(message.from_user.id)
        text_to_role = {"💰 Донатер": "donat", "💎 Спонсор": "ruby"}
        role_type = text_to_role[message.text]

        role = {
            'donat': ParticipantRole.DONAT,
            'ruby': ParticipantRole.RUBY
        }[role_type]

        can_assign, msg = db.can_assign_role(user_id, role)
        if not can_assign:
            await message.answer(f"❌ {msg}")
            return

        temp_data.setdefault(user_id, {})['role'] = role_type

        if role_type == 'donat':
            party_info = get_party_info()
            await message.answer(
                f"💰 *Вы выбрали роль ДОНАТЕР*\n\n"
                f"📊 Минимальный порог: {party_info['min_tickets']} билетов\n"
                f"💵 Цена за билет: {get_price_per_ticket()}₽\n\n"
                f"✏️ Введите количество билетов (от {party_info['min_tickets']}):",
                reply_markup=Keyboards.back_only_keyboard(),
                parse_mode="Markdown"
            )
            await state.set_state(RegistrationStates.waiting_ticket_count)

        elif role_type == 'ruby':
            party_info = get_party_info()
            await message.answer(
                f"💎 *Вы выбрали роль СПОНСОР*\n\n"
                f"📊 Минимальный порог: {party_info['min_ruby']} 💎\n\n"
                f"✏️ Введите количество рубинов (от {party_info['min_ruby']}):",
                reply_markup=Keyboards.back_only_keyboard(),
                parse_mode="Markdown"
            )
            await state.set_state(RegistrationStates.waiting_ruby_amount)

# ===== ВВОД РУБИНОВ =====

@router.message(RegistrationStates.waiting_ruby_amount, F.text == "⬅️ Назад")
async def ruby_amount_back(message: Message, state: FSMContext):
    await message.answer(
        "🎟 *Выберите роль в SCM Party:*",
        reply_markup=current_role_selection_keyboard(message.from_user.id),
        parse_mode="Markdown"
    )
    await state.set_state(RegistrationStates.waiting_choice)

@router.message(RegistrationStates.waiting_ruby_amount)
async def process_ruby_custom(message: Message, state: FSMContext):
    try:
        with Database() as db:
            user_id = db.get_effective_user_id(message.from_user.id)
        text = message.text.strip() if message.text else ""

        party_info = get_party_info()
        min_ruby = party_info['min_ruby']

        amount = validate_input(text, min_ruby, 10000)
        if amount is None:
            await message.answer(
                f"❌ *Некорректный ввод!*\n\n"
                f"Введите число от {min_ruby} до 10000\n"
                f"Пример: {min_ruby + 100}",
                reply_markup=Keyboards.back_only_keyboard(),
                parse_mode="Markdown"
            )
            return

        temp_data.setdefault(user_id, {})['ruby_amount'] = amount

        # БАГ (фича), который это чинит: во время ТЕСТОВОГО сбора оплата не
        # нужна вообще - роль назначается сразу, без чека и подтверждения
        # админом, просто чтобы прикинуть количество желающих. См.
        # is_collection_test_mode() и "🧪 Тестовый сбор" в панели админа.
        if is_collection_test_mode():
            # БАГ, который это чинит: лимит мест проверялся только один раз -
            # в момент выбора роли (handle_role_choice), ДО того как человек
            # вводит сумму. Если двое почти одновременно проходили этот путь
            # (оба видели место свободным в момент выбора), тестовый режим
            # назначал роль СРАЗУ здесь же, без повторной проверки - в
            # обычном флоу этот повторный контроль есть (см. process_receipt,
            # is_new_role_claim), а тестовый его пропускал целиком, потому
            # что до process_receipt тут дело вообще не доходит. Реальный
            # случай: лимит донатеров 1, а записалось 2. Проверяем лимит
            # заново прямо здесь, перед тем как реально закрепить роль.
            with Database() as db:
                count = len(db.get_participants_by_role(ParticipantRole.RUBY))
                collection_open = db.get_setting('collection_open', '0') == '1'
                if not collection_open:
                    await message.answer(
                        "⏸ *Сбор участников уже закрыт*\n\n"
                        "Пока вы заполняли форму, администратор закрыл сбор - "
                        "следите за анонсами следующих SCM Party.",
                        parse_mode="Markdown"
                    )
                    await state.clear()
                    return
                if count >= get_max_ruby():
                    await message.answer(
                        "😢 *Места для спонсоров уже заняты!*\n\n"
                        "Пока вы заполняли форму, свободные места закончились - "
                        "попробуйте роль донатера или следите за следующими сборами.",
                        parse_mode="Markdown"
                    )
                    await state.clear()
                    return

            try:
                with Database() as db:
                    db.confirm_primary_test_role(user_id, ParticipantRole.RUBY, amount)
            except ValueError as exc:
                await message.answer(f"❌ {exc}", parse_mode=None)
                await state.clear()
                return
            await message.answer(
                f"🧪 *Записаны в ТЕСТОВЫЙ сбор!*\n\n"
                f"💎 *Рубинов SCM:* {amount}\n\n"
                "Оплата пока не нужна - это только проверка количества желающих. "
                "Как только админ переведёт сбор в реальный, вам придут реквизиты "
                "для оплаты и потребуется прислать чек.",
                reply_markup=await main_keyboard_for(message.from_user.id),
                parse_mode="Markdown"
            )
            # См. тот же баг/комментарий у process_ticket_count - в обычном
            # флоу это обновляется после подтверждения чека админом, а в
            # тестовом подтверждения нет вообще, обновляем сразу тут.
            await update_party_slots_message(message.bot)
            await state.clear()
            return

        with Database() as db:
            db.update_participant(user_id, {
                'pending_role': ParticipantRole.RUBY,
                'pending_ruby_amount': amount,
                'pending_tickets': 0,
                'pending_total_price': 0,
            })

        status = get_ruby_status(amount)

        pay_info = get_active_payment_info()
        payment_info = f"\n💳 *Способ:* {sanitize_text(pay_info['method_name'])}\n📝 *Реквизиты:* {sanitize_text(pay_info['details'])}"

        await message.answer(
            f"💎 *Реквизиты для оплаты:*\n\n"
            f"💎 *Рубинов SCM:* {amount}\n"
            f"🏅 *Статус:* {status}\n"
            f"{payment_info}\n\n"
            "💎 *Пришлите скрин рубинов* (без данных оплаты) - администратор его проверит и подтвердит участие.",
            reply_markup=Keyboards.back_only_keyboard(),
            parse_mode="Markdown"
        )
        await state.set_state(RegistrationStates.waiting_receipt)

    except Exception as e:
        logger.exception("Ошибка в process_ruby_custom для user_id=%s", message.from_user.id)
        await message.answer(
            "❌ Не удалось продолжить регистрацию спонсора. Попробуйте ещё раз через «🎟 УЧАСТВОВАТЬ». "
            "Если ошибка повторится, выбранная сумма сохранится в заявке."
        )

# ===== ВВОД БИЛЕТОВ =====

@router.message(RegistrationStates.waiting_ticket_count, F.text == "⬅️ Назад")
async def ticket_count_back(message: Message, state: FSMContext):
    await message.answer(
        "🎟 *Выберите роль в SCM Party:*",
        reply_markup=current_role_selection_keyboard(message.from_user.id),
        parse_mode="Markdown"
    )
    await state.set_state(RegistrationStates.waiting_choice)

@router.message(RegistrationStates.waiting_ticket_count)
async def process_ticket_count(message: Message, state: FSMContext):
    try:
        with Database() as db:
            user_id = db.get_effective_user_id(message.from_user.id)
        text = message.text.strip() if message.text else ""

        party_info = get_party_info()
        min_tickets = party_info['min_tickets']
        max_tickets = 100

        count = validate_input(text, min_tickets, max_tickets)
        if count is None:
            await message.answer(
                f"❌ *Некорректный ввод!*\n\n"
                f"Введите число от {min_tickets} до {max_tickets}\n"
                f"Пример: {min_tickets}",
                reply_markup=Keyboards.back_only_keyboard(),
                parse_mode="Markdown"
            )
            return

        total_price = count * get_price_per_ticket()

        temp_data.setdefault(user_id, {})
        temp_data[user_id]['tickets'] = count
        temp_data[user_id]['total_price'] = total_price

        if is_collection_test_mode():
            # См. тот же баг/комментарий у process_ruby_custom - лимит мест
            # нужно проверить заново прямо тут, а не полагаться только на
            # проверку на шаге выбора роли.
            with Database() as db:
                count = len(db.get_participants_by_role(ParticipantRole.DONAT))
                collection_open = db.get_setting('collection_open', '0') == '1'
                if not collection_open:
                    await message.answer(
                        "⏸ *Сбор участников уже закрыт*\n\n"
                        "Пока вы заполняли форму, администратор закрыл сбор - "
                        "следите за анонсами следующих SCM Party.",
                        parse_mode="Markdown"
                    )
                    await state.clear()
                    return
                if count >= get_max_donat():
                    await message.answer(
                        "😢 *Места для донатеров уже заняты!*\n\n"
                        "Пока вы заполняли форму, свободные места закончились - "
                        "попробуйте роль спонсора или следите за следующими сборами.",
                        parse_mode="Markdown"
                    )
                    await state.clear()
                    return

            try:
                with Database() as db:
                    db.confirm_primary_test_role(
                        user_id, ParticipantRole.DONAT, count, total_price,
                    )
            except ValueError as exc:
                await message.answer(f"❌ {exc}", parse_mode=None)
                await state.clear()
                return
            await message.answer(
                f"🧪 *Записаны в ТЕСТОВЫЙ сбор!*\n\n"
                f"🎫 *Билетов SCM:* {count} шт.\n\n"
                "Оплата пока не нужна - это только проверка количества желающих. "
                "Как только админ переведёт сбор в реальный, вам придут реквизиты "
                "для оплаты и потребуется прислать чек.",
                reply_markup=await main_keyboard_for(message.from_user.id),
                parse_mode="Markdown"
            )
            await update_party_slots_message(message.bot)
            await state.clear()
            return

        with Database() as db:
            db.update_participant(user_id, {
                'pending_role': ParticipantRole.DONAT,
                'pending_tickets': count,
                'pending_total_price': total_price,
                'pending_ruby_amount': 0,
            })

        pay_info = get_active_payment_info()
        payment_info = f"\n💳 *Способ:* {sanitize_text(pay_info['method_name'])}\n📝 *Реквизиты:* {sanitize_text(pay_info['details'])}"

        await message.answer(
            f"💰 *Реквизиты для оплаты билетов:*\n\n"
            f"🎫 *Билетов SCM:* {count} шт.\n"
            f"💵 *Сумма:* {total_price}₽\n"
            f"📊 *Цена за билет:* {get_price_per_ticket()}₽\n"
            f"{payment_info}\n\n"
            "🧾 *Пришлите скрин оплаты* - администратор его проверит и подтвердит участие.",
            reply_markup=Keyboards.back_only_keyboard(),
            parse_mode="Markdown"
        )
        await state.set_state(RegistrationStates.waiting_receipt)

    except Exception as e:
        logger.error(f"Ошибка в process_ticket_count: {e}")
        await message.answer("❌ Произошла ошибка. Попробуйте позже.")

# ===== ЗАГРУЗКА ЧЕКА =====

@router.message(RegistrationStates.waiting_receipt, F.text == "⬅️ Назад")
async def receipt_back(message: Message, state: FSMContext):
    with Database() as db:
        user_id = db.get_effective_user_id(message.from_user.id)
        participant = db.get_participant(user_id)
    role_type = temp_data.get(user_id, {}).get('role')
    if not role_type and participant and participant.pending_role in (ParticipantRole.DONAT, ParticipantRole.RUBY):
        role_type = 'donat' if participant.pending_role == ParticipantRole.DONAT else 'ruby'

    if role_type == 'donat':
        party_info = get_party_info()
        await message.answer(
            f"✏️ Введите количество билетов (от {party_info['min_tickets']}):",
            reply_markup=Keyboards.back_only_keyboard(),
            parse_mode="Markdown"
        )
        await state.set_state(RegistrationStates.waiting_ticket_count)
    elif role_type == 'ruby':
        party_info = get_party_info()
        await message.answer(
            f"✏️ Введите количество рубинов (от {party_info['min_ruby']}):",
            reply_markup=Keyboards.back_only_keyboard(),
            parse_mode="Markdown"
        )
        await state.set_state(RegistrationStates.waiting_ruby_amount)
    else:
        await go_to_main_menu(message, state)

@router.message(RegistrationStates.waiting_receipt, F.photo)
async def process_receipt(message: Message, state: FSMContext):
    try:
        real_user_id = message.from_user.id

        if not check_rate_limit(real_user_id, limit=5, window=300, scope="receipt"):
            await message.answer(
                "⏳ Слишком много попыток отправки чека. Подождите немного и попробуйте снова."
            )
            return

        # БАГ, который это чинит: если человек успел выбрать роль и ввести
        # сумму ДО того, как админ закрыл сбор, а сам скрин отправил уже
        # ПОСЛЕ закрытия - раньше это всё равно принималось и уходило
        # админу на проверку, хотя сбор уже неактуален. Проверяем прямо
        # тут, в момент отправки скрина, а не только на более ранних шагах.
        with Database() as _db_check:
            collection_still_open = _db_check.get_setting('collection_open', '0') == '1'
        if not collection_still_open:
            await message.answer(
                "❌ Сбор уже закрыт - эта заявка больше не актуальна. "
                "Дождитесь начала нового сбора и попробуйте снова через «🎟 УЧАСТВОВАТЬ»."
            )
            await state.clear()
            return

        with Database() as db:
            user_id = db.get_effective_user_id(real_user_id)
            participant = db.get_participant(user_id)

        data = temp_data.get(user_id, {})
        role_type = data.get('role')

        # Роль/сумма теперь в первую очередь берутся из БД (pending_role/pending_tickets/
        # pending_ruby_amount) - они сохраняются сразу при вводе билетов/рубинов и переживают
        # рестарт бота. temp_data - только запасной вариант для роли, если участник почему-то
        # ещё не дошёл до сохранения в БД (не должно происходить в норме).
        if participant and participant.pending_role in (ParticipantRole.DONAT, ParticipantRole.RUBY):
            role = participant.pending_role
            tickets = participant.pending_tickets or 0
            ruby_amount = participant.pending_ruby_amount or 0
            total_price = participant.pending_total_price or 0
        elif role_type in ('donat', 'ruby'):
            role = ParticipantRole.DONAT if role_type == 'donat' else ParticipantRole.RUBY
            tickets = data.get('tickets', 0)
            ruby_amount = data.get('ruby_amount', 0)
            total_price = data.get('total_price', 0)
        else:
            await message.answer("❌ Ошибка сессии. Начните заново через «🎟 УЧАСТВОВАТЬ»")
            await state.clear()
            return

        # БАГ, который это чинит: между выбором роли и отправкой скрина могло
        # пройти время, за которое места на эту роль успели заполниться (кто-то
        # другой уже одобрен). Раньше это проверялось только в момент выбора
        # роли и повторно - в момент ОДОБРЕНИЯ чека админом, но НЕ в момент
        # самой отправки скрина - из-за этого админу продолжали приходить чеки,
        # заведомо обречённые на отказ. Проверяем ЗАНОВО прямо тут (только для
        # ПЕРВОЙ заявки на роль - докупка билетов/рубинов у уже принятого
        # участника лимит мест не расходует, он их не проверяет).
        is_new_role_claim = (participant is None) or (participant.role != role)
        if is_new_role_claim:
            with Database() as db:
                collection_open = db.get_setting('collection_open', '0') == '1'
                if not collection_open:
                    await message.answer(
                        "⏸ *Сбор участников уже закрыт*\n\n"
                        "Пока вы заполняли форму, администратор закрыл сбор - "
                        "следите за анонсами следующих SCM Party.",
                        parse_mode="Markdown"
                    )
                    await state.clear()
                    return
                if role == ParticipantRole.DONAT:
                    count = len(db.get_participants_by_role(ParticipantRole.DONAT))
                    if count >= get_max_donat():
                        await message.answer(
                            "😢 *Места для донатеров уже заняты!*\n\n"
                            "Пока вы заполняли форму, свободные места закончились - "
                            "попробуйте роль спонсора или следите за следующими сборами.",
                            parse_mode="Markdown"
                        )
                        await state.clear()
                        return
                elif role == ParticipantRole.RUBY:
                    count = len(db.get_participants_by_role(ParticipantRole.RUBY))
                    if count >= get_max_ruby():
                        await message.answer(
                            "😢 *Места для спонсоров уже заняты!*\n\n"
                            "Пока вы заполняли форму, свободные места закончились - "
                            "попробуйте роль донатера или следите за следующими сборами.",
                            parse_mode="Markdown"
                        )
                        await state.clear()
                        return

        file_id = message.photo[-1].file_id

        try:
            with Database() as db:
                participant = db.set_pending_payment(
                    user_id, role, tickets, ruby_amount, total_price, file_id,
                )
        except ValueError as exc:
            await message.answer(f"❌ {exc}. Чек не принят в сбор №1.", parse_mode=None)
            await state.clear()
            return
        if not participant:
                await message.answer("❌ Профиль не найден. Начните заново через «🎟 УЧАСТВОВАТЬ»")
                await state.clear()
                return

        caption = (
            "🧾 *Новый чек на проверку*\n\n"
            f"👤 Telegram: {sanitize_text(participant.name)}\n"
            f"🎮 Игровой ник: {sanitize_text(participant.game_nickname)}\n"
            f"🏷 Игровой тег: {sanitize_text(participant.game_tag)}\n\n"
        )
        if role == ParticipantRole.DONAT:
            caption += f"💰 Донатер: {tickets} билетов, {total_price}₽\n"
        else:
            caption += f"💎 Спонсор: {ruby_amount} 💎\n"

        # Сначала реально пробуем разослать чек админам, и только потом говорим
        # пользователю, что всё получилось - раньше сообщение об успехе уходило
        # ДО попытки отправки, поэтому если она не удавалась (например, админ
        # ни разу не писал боту /start и Telegram блокирует такие сообщения),
        # пользователь всё равно видел "Чек отправлен", хотя на деле никто его
        # не получил.
        #
        # БАГ, который это чинит: раньше рассылалось только по config.ADMIN_IDS
        # (супер-админы из .env) - модераторы, добавленные через "➕ Добавить
        # администратора", вообще не получали чек, хотя кнопки "Подтвердить"/
        # "Отклонить" им и так были разрешены (is_admin, не is_super_admin) -
        # физически нечего было подтверждать, чек до них не доходил.
        admin_messages = {}

        async def _send_receipt_to_admin(admin_id: int):
            async def _do_send():
                return await asyncio.wait_for(
                    message.bot.send_photo(
                        admin_id, file_id,
                        caption=caption,
                        reply_markup=Keyboards.receipt_review_keyboard(user_id),
                        parse_mode="Markdown"
                    ),
                    timeout=10
                )

            try:
                sent = await _do_send()
                return admin_id, sent.message_id, None
            except TelegramRetryAfter as e:
                # Короткий flood-control Telegram не должен превращаться в
                # «чек не дошёл». Один раз ждём указанное Telegram время и
                # повторяем отправку именно этому админу.
                try:
                    await asyncio.sleep(float(e.retry_after) + 0.3)
                    sent = await _do_send()
                    return admin_id, sent.message_id, None
                except Exception as retry_error:
                    return admin_id, None, retry_error
            except Exception as e:
                return admin_id, None, e

        # Раньше админы обрабатывались последовательно: если 3 адресата по
        # 10 секунд таймаута, пользователь мог ждать до 30 секунд и считать,
        # что бот завис. Теперь отправляем всем параллельно; общая задержка
        # ограничена одной попыткой (~10 сек), а не суммой таймаутов.
        admin_ids = [int(x) for x in get_all_admin_ids()]
        results = await asyncio.gather(
            *[_send_receipt_to_admin(admin_id) for admin_id in admin_ids]
        ) if admin_ids else []

        for admin_id, message_id, error in results:
            if message_id is not None:
                admin_messages[str(admin_id)] = message_id
            elif error is not None:
                logger.warning(f"Не удалось отправить чек админу {admin_id}: {error}")

        with Database() as db:
            db.update_participant(user_id, {'receipt_admin_messages': json.dumps(admin_messages)})

        is_admin_user = is_admin(real_user_id)

        if admin_messages:
            await message.answer(
                "📩 *Чек отправлен администратору на проверку!*\n\n"
                "Как только администратор подтвердит оплату, вам придёт уведомление, "
                "и роль будет присвоена автоматически.\n\n"
                "Статус можно посмотреть в /profile",
                reply_markup=await main_keyboard_for(real_user_id, is_admin_user),
                parse_mode="Markdown"
            )
        else:
            logger.error(f"❌ Чек пользователя {user_id} не удалось доставить НИ ОДНОМУ админу")
            await message.answer(
                "⚠️ *Чек сохранён, но не удалось доставить его администратору автоматически.*\n\n"
                "Он всё равно сохранён в вашей заявке - администратор сможет проверить его "
                "вручную. На всякий случай также напишите администратору напрямую и сообщите, "
                "что отправляли чек.",
                reply_markup=await main_keyboard_for(real_user_id, is_admin_user),
                parse_mode="Markdown"
            )

        if user_id in temp_data:
            del temp_data[user_id]
        await state.clear()
        await update_party_slots_message(message.bot)

    except Exception as e:
        logger.exception("Ошибка в process_receipt для user_id=%s", message.from_user.id)
        await message.answer(
            "❌ Не удалось обработать чек. Нажмите «🎟 УЧАСТВОВАТЬ» и отправьте его повторно. "
            "Если заявка уже сохранилась, бот восстановит выбранную роль и сумму автоматически."
        )

@router.message(RegistrationStates.waiting_receipt)
async def receipt_wrong_type(message: Message, state: FSMContext):
    await message.answer(
        "📎 Пожалуйста, отправьте *фото* чека (не текст).",
        reply_markup=Keyboards.back_only_keyboard(),
        parse_mode="Markdown"
    )

# ===== ПРОВЕРКА ЧЕКА АДМИНОМ =====

class AdminReceiptStates(StatesGroup):
    waiting_question = State()

@router.callback_query(F.data.startswith("receipt_approve_"))
async def receipt_approve(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    user_id = int(callback.data.split("_")[2])

    with Database() as db:
        participant, reason = db.approve_payment(user_id)
        if not participant:
            await callback.answer(f"❌ {reason}", show_alert=True)
            return

        # Забираем всё нужное СЕЙЧАС, пока сессия открыта -
        # после выхода из "with" объект participant "отвязывается" от базы
        # и повторное обращение к его полям упадёт с DetachedInstanceError
        p_role = participant.role
        p_tickets = participant.tickets
        p_ruby_amount = participant.ruby_amount
        p_total_price = participant.total_price
        admin_messages_raw = participant.receipt_admin_messages

        # "История участия" теперь пишется ОДИН раз за сбор - в момент
        # настоящего "🎯 Завершить сбор" (см. complete_finalize), с итоговым
        # количеством билетов/рубинов. Раньше писалась прямо тут, на каждое
        # подтверждение чека - при докупке билетов это плодило дубли в истории
        # участника вместо одной записи с суммарным количеством.
        db.increment_stat('total_registrations')
        db.increment_stat('total_revenue', p_total_price)

    await update_all_admin_receipt_copies(
        callback.bot, admin_messages_raw, callback.message.caption,
        f"\n\n✅ *ПОДТВЕРЖДЕНО*\n👤 Одобрил: {sanitize_text(admin_display_name(callback.from_user))}"
    )
    await callback.answer("✅ Подтверждено")

    role_name = get_role_name(p_role)
    role_emoji = get_role_emoji(p_role)
    details = ""
    if p_role == ParticipantRole.DONAT:
        details = f"🎫 {p_tickets} билетов, {p_total_price}₽\n"
    elif p_role == ParticipantRole.RUBY:
        details = f"💎 {p_ruby_amount} рубинов\n"

    try:
        await callback.bot.send_message(
            resolve_chat_id(user_id),
            "🎉 *Ваш чек подтверждён администратором!*\n\n"
            f"📌 Роль: {role_emoji} {role_name}\n"
            f"{details}\n"
            f"📅 {get_party_date()}\n\n"
            "🔥 Ждём вас на SCM Party!\n"
            "📱 Для просмотра профиля используйте /profile",
            parse_mode="Markdown"
        )
    except Exception as e:
        logger.warning(f"Не удалось уведомить пользователя {user_id} о подтверждении: {e}")
        try:
            await callback.message.answer(
                f"⚠️ Чек подтверждён, но личное сообщение пользователю {user_id} не доставлено "
                "(вероятно, он не открывал бота лично / заблокировал его) - "
                "предупредите его о подтверждении другим способом, например в группе."
            )
        except Exception:
            pass

    await update_party_slots_message(callback.bot)
    await maybe_trigger_auto_randomizer(callback.bot)

@router.callback_query(F.data.startswith("receipt_reject_"))
async def receipt_reject(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    user_id = int(callback.data.split("_")[2])

    with Database() as db:
        participant = db.reject_payment(user_id)
        if not participant:
            await callback.answer("❌ Заявка не найдена или уже обработана", show_alert=True)
            return
        admin_messages_raw = participant.receipt_admin_messages

    await update_all_admin_receipt_copies(
        callback.bot, admin_messages_raw, callback.message.caption,
        f"\n\n❌ *ОТКЛОНЕНО*\n👤 Отклонил: {sanitize_text(admin_display_name(callback.from_user))}"
    )
    await callback.answer("❌ Отклонено")

    try:
        await callback.bot.send_message(
            resolve_chat_id(user_id),
            "❌ *Ваш чек отклонён администратором*\n\n"
            "Возможно, чек нечитаем или сумма не совпадает.\n"
            "Попробуйте снова: нажмите «🎟 УЧАСТВОВАТЬ» и повторите оплату.",
            parse_mode="Markdown"
        )
    except Exception as e:
        logger.warning(f"Не удалось уведомить пользователя {user_id} об отклонении: {e}")
        try:
            await callback.message.answer(
                f"⚠️ Чек отклонён, но личное сообщение пользователю {user_id} не доставлено "
                "(вероятно, он не открывал бота лично / заблокировал его) - "
                "предупредите его об отклонении другим способом, например в группе."
            )
        except Exception:
            pass

    await update_party_slots_message(callback.bot)

@router.callback_query(F.data.startswith("receipt_question_"))
async def receipt_question_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    user_id = int(callback.data.split("_")[2])
    temp_data.setdefault(callback.from_user.id, {})['question_target'] = user_id

    await callback.message.answer(
        f"❓ Напишите вопрос для пользователя (user_id: {user_id}) следующим сообщением:"
    )
    await state.set_state(AdminReceiptStates.waiting_question)
    await callback.answer()

@router.message(AdminReceiptStates.waiting_question)
async def receipt_question_send(message: Message, state: FSMContext):
    admin_id = message.from_user.id
    target_user_id = temp_data.get(admin_id, {}).get('question_target')

    if not target_user_id:
        await message.answer("❌ Не найден адресат вопроса.")
        await state.clear()
        return

    try:
        await message.bot.send_message(
            resolve_chat_id(target_user_id),
            f"❓ *Вопрос от администратора по вашему чеку:*\n\n{sanitize_text(message.text)}\n\n"
            "Ответьте, пожалуйста, здесь же в чате с ботом или обратитесь к администратору напрямую.",
            parse_mode="Markdown"
        )
        await message.answer("✅ Вопрос отправлен пользователю.")
    except Exception as e:
        await message.answer(f"❌ Не удалось отправить вопрос: {e}")

    if admin_id in temp_data and 'question_target' in temp_data[admin_id]:
        del temp_data[admin_id]['question_target']
    await state.clear()

# ===== ПРОФИЛЬ =====



# ===== САМОСТОЯТЕЛЬНОЕ УДАЛЕНИЕ РЕГИСТРАЦИИ =====

async def _delete_nickname_topic_post(bot, message_id: int):
    if not message_id:
        return
    chat_id = get_nickname_chat_id()
    if not chat_id:
        return
    try:
        await bot.delete_message(chat_id, message_id)
    except Exception as exc:
        logger.warning("Не удалось убрать сообщение ника из топика: %s", exc)


@router.message(Command("delete_me"))
async def cmd_delete_me(message: Message):
    user_id = message.from_user.id
    with Database() as db:
        has_profile = bool(db.get_participant(user_id) or db.get_second_profile(user_id) or db.get_nickname_tag(user_id))
    if not has_profile:
        await message.answer("У вас нет регистрации SCM Party. Удалять нечего.")
        return
    sent = await message.answer(
        "⚠️ *УДАЛЕНИЕ РЕГИСТРАЦИИ SCM PARTY*\n\n"
        "Удалятся ваш ник, тег, основной и второй игровые профили, "
        "текущие заявки в сборах №1 и №2 и доступные в боте записи участия. "
        "Уже оплаченные места могут освободиться; возврат средств автоматически НЕ производится.\n\n"
        "Финансовые архивы, резервные копии, баллы группы и прогресс отдельного Clicker сохраняются. "
        "Удаление не означает выход из Telegram-группы или блокировку аккаунта.\n\n"
        "*Точно удалить регистрацию?*",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🗑 Да, удалить мою регистрацию", callback_data="self_delete_confirm")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="self_delete_cancel")]
        ])
    )
    try:
        with Database() as db:
            db.save_private_delete_prompt(user_id, message.chat.id, sent.message_id)
    except Exception:
        logger.exception("Не удалось сохранить /delete_me подтверждение для %s", user_id)
        try:
            await safe_edit_text(
                sent, "❌ Не удалось подготовить удаление. Попробуйте /delete_me ещё раз.",
                reply_markup=None
            )
        except Exception:
            logger.warning("Не удалось убрать кнопки неподтверждённого /delete_me")
        return


@router.callback_query(F.data == "self_delete_cancel")
async def cancel_self_delete(callback: CallbackQuery):
    user_id = callback.from_user.id
    chat_id = callback.message.chat.id
    message_id = callback.message.message_id
    with Database() as db:
        if not db.is_private_delete_prompt_valid(user_id, chat_id, message_id):
            await safe_callback_answer(
                callback, "Это подтверждение устарело. Введите /delete_me заново.", show_alert=True
            )
            return
        db.clear_private_delete_prompt(user_id, chat_id, message_id)
    await safe_edit_text(callback.message, "✅ Удаление регистрации отменено.", reply_markup=None)
    await safe_callback_answer(callback)


@router.callback_query(F.data == "self_delete_confirm")
async def confirm_self_delete(callback: CallbackQuery, state: FSMContext):
    user_id = callback.from_user.id  # NEVER trust a user_id from callback payload.
    chat_id = callback.message.chat.id
    message_id = callback.message.message_id
    try:
        with Database() as db:
            if not db.is_private_delete_prompt_valid(user_id, chat_id, message_id):
                await safe_callback_answer(
                    callback, "Это подтверждение устарело. Введите /delete_me заново.", show_alert=True
                )
                return
            cleanup_refs = _nickname_registration_cleanup_refs(db, user_id)
            deleted, old_post = db.delete_user_registration(user_id)
            if not deleted:
                db.clear_private_delete_prompt(user_id, chat_id, message_id)
    except Exception:
        await safe_callback_answer(callback, "Ошибка базы данных. Попробуйте позже.", show_alert=True)
        return
    await state.clear()
    if deleted:
        if old_post and get_nickname_chat_id():
            cleanup_refs.append((get_nickname_chat_id(), old_post))
        await _delete_nickname_message_refs(callback.bot, cleanup_refs)
        try:
            await update_party_slots_message(callback.bot)
        except Exception as exc:
            logger.warning("Не удалось обновить места после self-delete: %s", exc)
    await safe_edit_text(
        callback.message,
        "✅ Ваша регистрация, ник и тег удалены из SCM Party." if deleted
        else "Регистрация уже удалена. Повторного удаления не требуется.",
        reply_markup=None
    )
    await callback.answer()


@router.message(Command("profile"))
@require_subscription
async def cmd_profile(message: Message):
    await show_profile(message)

@router.message(F.text == "👤 Профиль")
@require_subscription
async def handle_profile_button(message: Message):
    await show_profile(message)

async def show_profile(message: Message, real_user_id: int = None):
    real_user_id = real_user_id or message.from_user.id

    result = build_profile_view(real_user_id)
    if result is None:
        with Database() as db:
            active_slot = db.get_active_profile_slot(real_user_id)
            second_profile = db.get_second_profile(real_user_id)
        switcher_rows = _profile_switcher_rows(active_slot, second_profile is not None)
        keyboard = Keyboards.profile_menu_keyboard(switcher_rows=switcher_rows)
        sent = await message.answer(
            "👤 *У вас еще нет профиля*\n\n"
            "Зарегистрируйтесь на SCM Party, чтобы создать профиль!\n"
            "Нажмите /start",
            reply_markup=keyboard,
            parse_mode="Markdown"
        )
        await clear_previous_tab_after(message, real_user_id, sent.message_id)
        return

    text, keyboard = result
    sent = await message.answer(text, reply_markup=keyboard, parse_mode="Markdown", disable_web_page_preview=True)
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

def _profile_switcher_rows(active_slot: str, has_second: bool) -> list:
    """Строки переключения/добавления/удаления второго профиля для нижнего
    меню профиля (текстовые reply-кнопки вместо инлайн)."""
    if has_second:
        if active_slot == '2':
            return [["🔵 Переключиться на основной профиль"], ["🗑 Удалить второй профиль"]]
        else:
            return [["🟣 Переключиться на второй профиль"], ["🗑 Удалить второй профиль"]]
    return [["➕ Добавить второй профиль"]]

def build_profile_view(real_user_id: int):
    """Собирает текст и reply-клавиатуру экрана профиля. Возвращает None, если
    у человека вообще ещё нет профиля (тогда show_profile сама покажет заглушку).

    Раньше функции профиля (История/Докупка/Сбор за алмазы/...) были инлайн-
    кнопками под этим сообщением - перенесли их в нижнее reply-меню, которое
    подменяет главное меню, пока человек "внутри" профиля (возврат - кнопкой
    "🔙 Главное меню"). Ссылка на игру не может быть reply-кнопкой (Telegram не
    разрешает URL в reply-клавиатурах) - её оставили обычной ссылкой в тексте."""
    with Database() as db:
        active_slot = db.get_active_profile_slot(real_user_id)
        second_profile = db.get_second_profile(real_user_id)
        # second_profile уже загружен выше: не вызываем get_effective_user_id(),
        # который делал ещё один такой же SELECT к сетевому PostgreSQL.
        user_id = -real_user_id if active_slot == '2' and second_profile is not None else real_user_id
        participant = second_profile if user_id == -real_user_id else db.get_participant(user_id)

        if not participant:
            return None

        role_name = get_role_name(participant.role)
        role_emoji = get_role_emoji(participant.role)

        if participant.role == ParticipantRole.PENDING:
            if participant.receipt_status == 'pending':
                role_status = "🧾 Чек на проверке у администратора"
            elif participant.receipt_status == 'rejected':
                role_status = "❌ Чек отклонён - попробуйте снова"
            else:
                role_status = "⏳ Ожидает выбора роли"
        else:
            role_status = f"{role_emoji} {role_name}"

        profile_label = "🟣 *Второй профиль*" if active_slot == '2' else "🔵 *Основной профиль*"
        text = (
            "👤 *ЛИЧНЫЙ ПРОФИЛЬ SCM PARTY*\n"
            f"{profile_label}\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"📌 *Имя:* {sanitize_text(participant.name)}\n"
            f"🎮 *Никнейм:* {sanitize_text(participant.game_nickname) if participant.game_nickname else 'Не указан'}\n"
            f"🏷 *Тег:* {sanitize_text(participant.game_tag) if participant.game_tag else 'Не указан'}\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📊 *Статус:* {role_status}\n"
        )

        # Баллы репутации ("+" в группе) - привязаны к РЕАЛЬНОМУ Telegram id,
        # не к текущему активному слоту (основной/второй профиль) - один
        # человек, один общий баланс, независимо от того, каким профилем
        # сейчас пользуется.
        plus_points_chat_id = get_plus_points_chat_id() or get_welcome_chat_id()
        if plus_points_chat_id:
            plus_total = db.get_user_plus_total(plus_points_chat_id, real_user_id)
            # БАГ, который это чинит: раньше баланс тут же ЕЩЁ РАЗ отправлялся
            # отдельным сообщением-картинкой (PNG-монетка с тем же числом в
            # подписи) прямо перед этим текстом - получалось дублирование:
            # одна и та же цифра дважды, да ещё и лишним сообщением поверх
            # единого экрана профиля. Оставили монетку только эмодзи в этой
            # же строке - виден "монетный" стиль, но без дублирования и без
            # лишнего сообщения.
            text += f"🪙 *Баллов:* {plus_total} ({get_plus_redeem_cost()} = гость без очереди)\n"

        if participant.role == ParticipantRole.DONAT:
            text += f"🎫 *Билетов:* {participant.tickets}\n"
            text += f"💵 *Сумма:* {participant.total_price}₽\n"
            # First collection also keeps topups uncredited until review:
            # show the projected total without claiming pending tickets are paid.
            if (participant.receipt_status == "pending" and
                    participant.pending_role == ParticipantRole.DONAT and
                    int(participant.pending_tickets or 0) > 0):
                extra = int(participant.pending_tickets)
                text += f"🧾 *Докупка на проверке:* +{extra} билетов\n"
                text += f"📊 *После подтверждения:* {int(participant.tickets or 0) + extra} билетов\n"
        elif participant.role == ParticipantRole.RUBY:
            text += f"💎 *Рубинов:* {participant.ruby_amount}\n"
        elif participant.role == ParticipantRole.GUEST:
            text += "🎲 *Статус:* Приглашенный гость\n"

        # БАГ, который это чинит: "Оплачено" показывалось ВСЕГДА, даже когда
        # человек ещё "⏳ Ожидает выбора роли" - для такого статуса это поле
        # вообще не имеет смысла (платить пока не за что), но из-за старых
        # неполных сбросов (см. фикс в admin_remove_guest_action) там могло
        # виснуть "Да" от предыдущей, уже завершённой роли, вводя в заблуждение.
        if participant.role != ParticipantRole.PENDING:
            text += f"✅ *Оплачено:* {'Да' if participant.paid else 'Нет'}\n"

        topup_text = ""
        show_cancel = False
        if participant.role != ParticipantRole.PENDING:
            text += f"\n🎮 [{config.GAME_BUTTON_TEXT}]({config.GAME_LINK})\n"
            show_cancel = True
            if participant.role == ParticipantRole.DONAT and participant.receipt_status != 'pending':
                topup_text = "➕ Докупить билеты"
            elif participant.role == ParticipantRole.RUBY and participant.receipt_status != 'pending':
                topup_text = "🔄 Обновить сумму рубинов"

        # Round two is independent of the active game-profile switcher and
        # legacy Participant balance. Never sum tickets from the two rounds.
        second_entry = db.get_collection_entry(2, real_user_id)
        if second_entry is not None:
            second_role = {
                "donat": "🎟 Дилер", "ruby": "💎 Спонсор",
                "guest": "🎲 Гость",
            }.get(second_entry.role, "⏳ Ожидает выбора роли")
            text += f"\n🔵 *СБОР №2*\n🎭 *Роль:* {second_role}\n"
            if second_entry.role in ("donat", "ruby"):
                second_pending = sum(
                    item.quantity for item in db.get_collection_two_topups(
                        status="pending_review", user_id=real_user_id
                    ) if item.role == second_entry.role
                )
                second_count = (
                    second_entry.tickets if second_entry.role == "donat"
                    else second_entry.ruby_amount
                )
                text += format_collection_two_quantity_summary(
                    second_entry.role, second_count,
                    pending=second_pending, total_price=second_entry.total_price,
                ) + "\n"
            else:
                text += (
                    "✅ Гость подтверждён\n" if second_entry.approved_at
                    else "⏳ Заявка гостя на рассмотрении\n"
                )

        # Создание пользовательского сбора за алмазы отключено, поэтому
        # запрос активного сбора здесь был бесполезным SELECT при каждом
        # открытии профиля.
        usercol_text = ""

        switcher_rows = _profile_switcher_rows(active_slot, second_profile is not None)
        # Профиль должен использовать тот же chat_id, что и остальные
        # операции с системой E. Раньше здесь переменная welcome_chat_id
        # использовалась без локального определения, из-за чего нажатие
        # «👤 Профиль» падало с NameError на Bothost.
        welcome_chat_id = get_welcome_chat_id()
        show_send_plus = bool(welcome_chat_id) and db.is_salaried_admin(welcome_chat_id, real_user_id)
        keyboard = Keyboards.profile_menu_keyboard(
            topup_text=topup_text, show_cancel=show_cancel,
            usercol_text=usercol_text, switcher_rows=switcher_rows,
            show_send_plus=show_send_plus
        )

    return text, keyboard

# ===== СМЕНА НИКА/ТЕГА ПРЯМО ИЗ БОТА =====
# Раньше сменить ник/тег можно было ТОЛЬКО написав "*ник Новый тег Новый" в
# самой теме "Ники и теги" в группе - неудобно тем, кто не помнит формат
# команды или пишет в личке с ботом и не хочет идти в группу. Новая функция
# делает то же самое действие через "👤 Профиль" (или команды /nickname,
# /tag), но т.к. у бота нет "старого сообщения пользователя" для замены (это
# ведь сообщение самого пользователя в группе, а не бота) - при смене через
# бота реестр/тема обновляются иначе: бот сам публикует В ТЕМУ новую строку
# вида "Пользователь X сменил ник и тег на Y/Z", а старую запись пользователя
# в теме удаляет - в остальном логика (уникальность тега, message_id для
# будущей замены) идентична смене через "*ник ...".

async def apply_nickname_tag_change(message: Message, real_user_id: int, new_nickname: str = None, new_tag: str = None) -> tuple:
    """Общее ядро смены ника/тега через бота (используется командами
    /nickname, /tag - кнопка-мастер в Профиле убрана, чтобы не путать с
    самой темой «Ники и теги»). new_nickname/new_tag - None значит
    "не менять это поле, оставить как было". Возвращает (успех: bool,
    текст_для_пользователя: str)."""
    user_id = message.from_user.id  # ник/тег привязаны к РЕАЛЬНОМУ Telegram ID, не ко второму профилю
    name = message.from_user.full_name

    with Database() as db:
        old_registry = db.get_nickname_tag(user_id)
        participant = db.get_participant(real_user_id)

        old_nickname = (old_registry.game_nickname if old_registry else None) or (participant.game_nickname if participant else None) or "—"
        old_tag = (old_registry.game_tag if old_registry else None) or (participant.game_tag if participant else None) or "—"
        old_message_id = old_registry.message_id if old_registry else None

        final_nickname = (new_nickname or old_nickname)[:30]
        final_tag = (new_tag or old_tag)[:20]

        if final_nickname == old_nickname and final_tag == old_tag:
            return False, "⚠️ Новые значения совпадают со старыми - менять нечего."

        if new_tag:
            existing_by_tag = db.get_participant_by_tag(final_tag)
            if existing_by_tag and existing_by_tag.user_id != user_id:
                who = sanitize_text(existing_by_tag.game_nickname or existing_by_tag.name)
                who_extra = f" (@{sanitize_text(existing_by_tag.username)})" if existing_by_tag.username else ""
                return False, f"❌ Тег «{sanitize_text(final_tag)}» уже занят участником «{who}»{who_extra}. Введите другой."

        chat_id = get_nickname_chat_id()
        topic_id = get_nickname_topic_id()
        new_message_id = None
        if chat_id:
            try:
                announce = await message.bot.send_message(
                    chat_id,
                    f"🔄 Пользователь {sanitize_text(name)} сменил ник и тег на "
                    f"*{sanitize_text(final_nickname)}* тег *{sanitize_text(final_tag)}*",
                    message_thread_id=topic_id,
                    parse_mode="Markdown"
                )
                new_message_id = announce.message_id
            except Exception as e:
                logger.warning(f"Не удалось опубликовать смену ника/тега в тему для {user_id}: {e}")

        db.save_nickname_tag(user_id, name, final_nickname, final_tag, message_id=new_message_id)

        # В отличие от смены через "*ник ..." в группе (там участника с уже
        # назначенной ролью намеренно не трогают, чтобы случайное сообщение в
        # группе не подменило данные оплаченной регистрации) - тут это ОСОЗНАННАЯ
        # команда самого человека через бота, обновляем всегда, независимо от роли,
        # иначе профиль в боте и тема разъедутся.
        if participant:
            db.update_participant(real_user_id, {'game_nickname': final_nickname, 'game_tag': final_tag})

        if old_message_id and chat_id and new_message_id != old_message_id:
            try:
                await message.bot.delete_message(chat_id, old_message_id)
            except Exception as e:
                logger.warning(f"Не удалось удалить старое сообщение ник/тега пользователя {user_id} (message_id={old_message_id}): {e}")

    return True, f"✅ Готово! Новый ник: *{sanitize_text(final_nickname)}*, новый тег: *{sanitize_text(final_tag)}*"

@router.message(Command("nickname"))
async def cmd_change_nickname(message: Message):
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await message.answer("Использование: `/nickname Новый_ник`", parse_mode="Markdown")
        return
    ok, reply_text = await apply_nickname_tag_change(message, message.from_user.id, new_nickname=parts[1].strip())
    await message.answer(reply_text, parse_mode="Markdown")

@router.message(Command("tag"))
async def cmd_change_tag(message: Message):
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await message.answer("Использование: `/tag Новый_тег`", parse_mode="Markdown")
        return
    ok, reply_text = await apply_nickname_tag_change(message, message.from_user.id, new_tag=parts[1].strip())
    await message.answer(reply_text, parse_mode="Markdown")

HISTORY_PAGE_SIZE = 10

async def render_participation_history(real_user_id: int, page: int) -> tuple:
    """Собирает текст + клавиатуру пагинации для экрана "История участия".

    Раньше выводило ВСЕ записи одним сплошным сообщением без пагинации - у
    активных участников список рос со временем и упирался в лимит длины
    сообщения Telegram (4096 символов), да и просто было неудобно листать
    глазами длинную простыню текста. Теперь: сводная шапка с итогами (сколько
    раз в какой роли, сколько всего потрачено билетов/рубинов) + постранично
    по HISTORY_PAGE_SIZE записей, с теми же кнопками ◀️/▶️, что и в модуле
    активности (переиспользуем _activity_nav_row - она не завязана на
    конкретный модуль, просто generic-пагинация)."""
    with Database() as db:
        user_id = db.get_effective_user_id(real_user_id)
        history = db.get_participation_history(user_id)

    if not history:
        return "📋 *ИСТОРИЯ УЧАСТИЯ*\n━━━━━━━━━━━━━━━━━━━━━━\n\nПока нет записей.", None

    total = len(history)
    donat_n = sum(1 for h in history if h.role == ParticipantRole.DONAT)
    ruby_n = sum(1 for h in history if h.role == ParticipantRole.RUBY)
    guest_n = sum(1 for h in history if h.role == ParticipantRole.GUEST)
    tickets_total = sum(h.tickets or 0 for h in history if h.role == ParticipantRole.DONAT)
    ruby_total = sum(h.ruby_amount or 0 for h in history if h.role == ParticipantRole.RUBY)

    role_bits = []
    if donat_n:
        role_bits.append(f"💰 {donat_n}")
    if ruby_n:
        role_bits.append(f"💎 {ruby_n}")
    if guest_n:
        role_bits.append(f"🎲 {guest_n}")

    total_pages = max(1, (total + HISTORY_PAGE_SIZE - 1) // HISTORY_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    chunk = history[page * HISTORY_PAGE_SIZE: page * HISTORY_PAGE_SIZE + HISTORY_PAGE_SIZE]

    lines = [
        "📋 *ИСТОРИЯ УЧАСТИЯ*",
        "━━━━━━━━━━━━━━━━━━━━━━",
        f"👥 Всего сборов: *{total}*" + (f"   ({' · '.join(role_bits)})" if role_bits else ""),
    ]
    amount_bits = []
    if tickets_total:
        amount_bits.append(f"🎫 билетов всего: {tickets_total}")
    if ruby_total:
        amount_bits.append(f"💎 рубинов всего: {ruby_total}")
    if amount_bits:
        lines.append("   ·   ".join(amount_bits))
    lines.append("━━━━━━━━━━━━━━━━━━━━━━")
    lines.append("")

    for i, h in enumerate(chunk, page * HISTORY_PAGE_SIZE + 1):
        role_emoji = get_role_emoji(h.role)
        role_name = get_role_name(h.role)
        amount = ""
        if h.role == ParticipantRole.DONAT:
            amount = f"  ·  🎫 {h.tickets}"
        elif h.role == ParticipantRole.RUBY:
            amount = f"  ·  💎 {h.ruby_amount}"
        lines.append(f"{i}. {h.event_name} ({h.event_date})")
        lines.append(f"    {role_emoji} {role_name}{amount}")

    text = "\n".join(lines)
    rows = _activity_nav_row("history_page_", page, total_pages)
    keyboard = InlineKeyboardMarkup(inline_keyboard=rows) if rows else None
    return text, keyboard

@router.message(F.text == "📋 История участия")
async def handle_profile_history_btn(message: Message):
    text, keyboard = await render_participation_history(message.from_user.id, page=0)
    await message.answer(text, reply_markup=keyboard, parse_mode="Markdown")

@router.callback_query(F.data.startswith("history_page_"))
async def handle_history_page_nav(callback: CallbackQuery):
    page = int(callback.data[len("history_page_"):])
    text, keyboard = await render_participation_history(callback.from_user.id, page)
    await safe_edit_text(callback.message, text, reply_markup=keyboard, parse_mode="Markdown")
    await callback.answer()

@router.message(F.text == "💎 Создать сбор (за алмазы)")
async def handle_usercol_start_btn(message: Message, state: FSMContext):
    # Функция отключена в пользовательском профиле. Старые клавиатуры не должны
    # случайно запустить создание нового пользовательского сбора.
    await message.answer("ℹ️ Создание пользовательских сборов за алмазы отключено.")
    return
    real_user_id = message.from_user.id

    with Database() as db:
        active = db.get_active_user_collection()
        admin_collection_open = db.get_setting('collection_open', '0') == '1'
        last_uc = db.get_last_user_collection()

    if active:
        if active.creator_id == real_user_id:
            await message.answer("У вас уже есть активный сбор - откройте «💎 Мой сбор» в профиле")
        else:
            await message.answer(f"❌ Сейчас уже идёт сбор от {sanitize_text(active.creator_name)} - дождитесь его завершения")
        return

    if admin_collection_open:
        await message.answer(
            "❌ Сейчас идёт основной сбор SCM Party от администрации - "
            "сбор пользователя нельзя запустить одновременно с ним"
        )
        return

    if last_uc:
        elapsed = datetime.now() - last_uc.created_at
        cooldown = timedelta(minutes=USERCOL_COOLDOWN_MINUTES)
        if elapsed < cooldown:
            left = cooldown - elapsed
            mins_left = int(left.total_seconds() // 60) + 1
            await message.answer(
                f"❌ Сборы пользователей можно создавать не чаще раза в {USERCOL_COOLDOWN_MINUTES} мин. "
                f"Подождите ещё ~{mins_left} мин."
            )
            return

    await state.update_data(usercol_creator_id=real_user_id)
    await message.answer(
        usercol_rules_text(),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Создать сбор", callback_data="usercol_rules_yes")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="usercol_rules_no")]
        ]),
        parse_mode="Markdown"
    )

@router.message(F.text == "💎 Мой сбор (за алмазы)")
async def handle_usercol_my_btn(message: Message):
    real_user_id = message.from_user.id
    with Database() as db:
        uc = db.get_active_user_collection()
        if not uc or uc.creator_id != real_user_id:
            await message.answer("❌ У вас сейчас нет активного сбора")
            return
        participants = db.get_user_collection_participants(uc.id)
        approved = [p for p in participants if p.receipt_status == 'approved']
        pending = [p for p in participants if p.receipt_status == 'pending']

    text = (
        "💎 *МОЙ СБОР ЗА АЛМАЗЫ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📊 Статус: {usercol_status_label(uc.status)}\n"
        f"👥 Лимит мест: {uc.max_participants}\n"
    )
    if uc.winner_time:
        text += f"🕐 Время: {uc.winner_time}\n"
    text += f"✅ Одобрено: {len(approved)}\n"
    if pending:
        text += f"🧾 Ждут проверки: {len(pending)}\n"

    rows = []
    if uc.status == 'voted':
        rows.append([InlineKeyboardButton(text=f"🚀 Запустить сбор на {uc.winner_time}", callback_data=f"usercol_go_{uc.id}")])
    if uc.status == 'active':
        rows.append([InlineKeyboardButton(text="📋 Список участников", callback_data=f"usercol_mylist_{uc.id}")])
        if approved:
            rows.append([InlineKeyboardButton(text="🎮 Пригласить в игру", callback_data=f"usercol_invite_{uc.id}")])
        rows.append([InlineKeyboardButton(text="🏁 Завершить сбор", callback_data=f"usercol_finishask_{uc.id}")])
    rows.append([InlineKeyboardButton(text="❌ Закрыть сбор", callback_data=f"usercol_closeask_{uc.id}")])

    await message.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="Markdown")

@router.message(F.text == "➕ Докупить билеты")
async def handle_topup_donat_btn(message: Message, state: FSMContext):
    with Database() as db:
        user_id = db.get_effective_user_id(message.from_user.id)
        participant = db.get_participant(user_id)
    if not participant or participant.role != ParticipantRole.DONAT:
        await message.answer("❌ Доступно только донатерам")
        return
    if participant.receipt_status == 'pending':
        await message.answer("У вас уже есть чек на проверке - дождитесь решения администратора")
        return

    await message.answer(
        "➕ *ДОКУПИТЬ БИЛЕТЫ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"Сейчас у вас: *{participant.tickets}* билетов.\n\n"
        "Сколько билетов докупить? Введите число:",
        parse_mode="Markdown"
    )
    await state.set_state(RegistrationStates.waiting_topup_donat_amount)

@router.message(F.text == "🔄 Обновить сумму рубинов")
async def handle_update_ruby_btn(message: Message, state: FSMContext):
    with Database() as db:
        user_id = db.get_effective_user_id(message.from_user.id)
        participant = db.get_participant(user_id)
    if not participant or participant.role != ParticipantRole.RUBY:
        await message.answer("❌ Доступно только спонсорам")
        return
    if participant.receipt_status == 'pending':
        await message.answer("У вас уже есть чек на проверке - дождитесь решения администратора")
        return

    await message.answer(
        "🔄 *ОБНОВИТЬ СУММУ РУБИНОВ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"Сейчас у вас учтено: *{participant.ruby_amount}* 💎\n\n"
        "Если сумма рубинов в игре выросла (не докупка, а просто стало больше) - "
        "введите, *на сколько именно прибавилось* (не общую сумму, а разницу).\n\n"
        "Например: было 400, стало 600 - введите `200`.",
        parse_mode="Markdown"
    )
    await state.set_state(RegistrationStates.waiting_update_ruby_amount)

@router.message(F.text == "❌ Отменить участие в сборе")
async def handle_cancel_participation_btn(message: Message):
    with Database() as db:
        user_id = db.get_effective_user_id(message.from_user.id)
        participant = db.get_participant(user_id)
    if not participant or participant.role == ParticipantRole.PENDING:
        await message.answer("❌ Вы сейчас не участвуете ни в каком сборе")
        return

    await message.answer(
        "⚠️ *Вы точно хотите выйти со сбора?*\n\n"
        "Ваше место освободится, роль сбросится. Если передумаете - сможете "
        "выбрать роль заново, пока сбор открыт.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Да, выйти", callback_data="cancel_participation_ok")],
            [InlineKeyboardButton(text="❌ Остаться", callback_data="cancel_participation_stay")]
        ]),
        parse_mode="Markdown"
    )

@router.callback_query(F.data == "cancel_participation_stay")
async def handle_cancel_participation_stay(callback: CallbackQuery):
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await callback.answer("Хорошо, вы остаётесь в сборе")

@router.message(F.text == "➕ Добавить второй профиль")
async def handle_profile_add_second_btn(message: Message, state: FSMContext):
    with Database() as db:
        if db.get_second_profile(message.from_user.id):
            await message.answer("У вас уже есть второй профиль")
            return
    await message.answer(
        "➕ *ВТОРОЙ ПРОФИЛЬ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Это отдельный игровой профиль (свой ник, тег, роль, билеты/рубины) "
        "на этом же Telegram-аккаунте - например, для второго игрового ника. "
        "Уведомления всё равно будут приходить сюда же, в этот чат.\n\n"
        "Введите игровой ник для второго профиля:",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="profile_add_cancel")]]
        ),
        parse_mode="Markdown"
    )
    await state.set_state(RegistrationStates.waiting_second_profile_nickname)

@router.message(F.text == "🔵 Переключиться на основной профиль")
async def handle_profile_switch_1_btn(message: Message):
    with Database() as db:
        db.set_active_profile_slot(message.from_user.id, '1')
    await message.answer("🔵 Активен основной профиль")
    await show_profile(message, real_user_id=message.from_user.id)

@router.message(F.text == "🟣 Переключиться на второй профиль")
async def handle_profile_switch_2_btn(message: Message):
    with Database() as db:
        if not db.get_second_profile(message.from_user.id):
            await message.answer("❌ Второй профиль не найден")
            return
        db.set_active_profile_slot(message.from_user.id, '2')
    await message.answer("🟣 Активен второй профиль")
    await show_profile(message, real_user_id=message.from_user.id)

@router.message(F.text == "🗑 Удалить второй профиль")
async def handle_profile_delete_second_btn(message: Message):
    with Database() as db:
        second = db.get_second_profile(message.from_user.id)
    if not second:
        await message.answer("Второго профиля нет")
        return

    await message.answer(
        f"⚠️ *Удалить второй профиль «{sanitize_text(second.game_nickname or '?')}»?*\n\n"
        "Роль, билеты/рубины и история этого профиля будут удалены безвозвратно. "
        "Основной профиль это не затронет.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Да, удалить", callback_data="profile_delete_second_confirm")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="profile_add_cancel")]
        ]),
        parse_mode="Markdown"
    )

@router.message(F.text == "🔙 Главное меню")
async def handle_profile_exit_to_main_menu(message: Message):
    is_admin_user = is_admin(message.from_user.id)
    await message.answer("👇 Главное меню:", reply_markup=await main_keyboard_for(message.from_user.id, is_admin_user))

@router.callback_query(F.data == "profile_history")
async def show_profile_history(callback: CallbackQuery):
    text, keyboard = await render_participation_history(callback.from_user.id, page=0)
    await callback.message.answer(text, reply_markup=keyboard, parse_mode="Markdown")
    await callback.answer()

@router.callback_query(F.data == "profile_back")
async def show_profile_back(callback: CallbackQuery):
    await callback.answer()
    await show_profile(callback.message, real_user_id=callback.from_user.id)


# ===== СБОР ПОЛЬЗОВАТЕЛЯ (за алмазы, ведёт сам создатель, админ не отвечает) =====

USERCOL_COOLDOWN_MINUTES = 30

def usercol_rules_text() -> str:
    return (
        "💎 *СОЗДАНИЕ СБОРА ЗА АЛМАЗЫ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "❗️ *Правила:*\n"
        "• Этот сбор ведётся от лица того, кто его создал - "
        "*администрация бота никакой ответственности за него не несёт.*\n"
        "• Принимаются только алмазы (рубины), без билетов.\n"
        "• Количество участников не ограничено.\n"
        "• Чеки (скрины оплаты) одобряет сам создатель сбора, а не админы.\n\n"
        "Сначала запускается голосование за время в группе, и только по его "
        "итогам вы сами решаете, запускать сбор или нет.\n\n"
        "Создать сбор?"
    )

@router.callback_query(F.data == "usercol_start")
async def usercol_start(callback: CallbackQuery, state: FSMContext):
    real_user_id = callback.from_user.id

    with Database() as db:
        active = db.get_active_user_collection()
        admin_collection_open = db.get_setting('collection_open', '0') == '1'
        last_uc = db.get_last_user_collection()

    if active:
        if active.creator_id == real_user_id:
            await callback.answer("У вас уже есть активный сбор - откройте «💎 Мой сбор» в профиле", show_alert=True)
        else:
            await callback.answer(
                f"❌ Сейчас уже идёт сбор от {active.creator_name} - дождитесь его завершения",
                show_alert=True
            )
        return

    if admin_collection_open:
        await callback.answer(
            "❌ Сейчас идёт основной сбор SCM Party от администрации - "
            "сбор пользователя нельзя запустить одновременно с ним",
            show_alert=True
        )
        return

    if last_uc:
        elapsed = datetime.now() - last_uc.created_at
        cooldown = timedelta(minutes=USERCOL_COOLDOWN_MINUTES)
        if elapsed < cooldown:
            left = cooldown - elapsed
            mins_left = int(left.total_seconds() // 60) + 1
            await callback.answer(
                f"❌ Сборы пользователей можно создавать не чаще раза в {USERCOL_COOLDOWN_MINUTES} мин. "
                f"Подождите ещё ~{mins_left} мин.",
                show_alert=True
            )
            return

    await state.update_data(usercol_creator_id=real_user_id)
    await send_callback_with_background(
        callback,
        usercol_rules_text(),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Создать сбор", callback_data="usercol_rules_yes")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="usercol_rules_no")]
        ]),
        parse_mode="Markdown"
    )
    await callback.answer()

@router.callback_query(F.data == "usercol_rules_no")
async def usercol_rules_no(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.answer("Отменено")
    await show_profile(callback.message, real_user_id=callback.from_user.id)

@router.callback_query(F.data == "usercol_wizard_cancel")
async def usercol_wizard_cancel(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.answer("Отменено")
    await show_profile(callback.message, real_user_id=callback.from_user.id)

@router.callback_query(F.data == "usercol_rules_yes")
async def usercol_rules_yes(callback: CallbackQuery, state: FSMContext):
    await send_callback_with_background(
        callback,
        "🕐 *ВРЕМЯ ГОЛОСОВАНИЯ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Введите варианты времени через запятую (за какое время в группе "
        "будут голосовать), например:\n"
        "`20:00, 21:00, 22:00`",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="usercol_wizard_cancel")]]
        ),
        parse_mode="Markdown"
    )
    await state.set_state(RegistrationStates.waiting_usercol_time_options)
    await callback.answer()

@router.message(RegistrationStates.waiting_usercol_time_options)
async def process_usercol_time_options(message: Message, state: FSMContext):
    raw = message.text.strip() if message.text else ""
    parts = [p.strip() for p in raw.split(',') if p.strip()]
    time_pattern = re.compile(r'^([01]?\d|2[0-3]):([0-5]\d)$')
    options = []
    for p in parts:
        if not time_pattern.match(p):
            await message.answer(
                f"❌ «{sanitize_text(p)}» не похоже на время (нужен формат ЧЧ:ММ). Введите варианты ещё раз:"
            )
            return
        options.append(p)

    if len(options) < 2:
        await message.answer("❌ Нужно минимум 2 варианта времени через запятую. Введите ещё раз:")
        return
    if len(options) > 8:
        await message.answer("❌ Не больше 8 вариантов времени. Введите ещё раз:")
        return

    await state.update_data(usercol_time_options=options)
    await message.answer(
        "⏱ *ДЛИТЕЛЬНОСТЬ ГОЛОСОВАНИЯ*\n\n"
        "Сколько минут будет идти голосование в группе? Введите число (например: 30):",
        parse_mode="Markdown"
    )
    await state.set_state(RegistrationStates.waiting_usercol_vote_duration)

@router.message(RegistrationStates.waiting_usercol_vote_duration)
async def process_usercol_vote_duration(message: Message, state: FSMContext):
    minutes = validate_input(message.text.strip() if message.text else "", 1, 1440)
    if minutes is None:
        await message.answer("❌ Введите целое число минут (от 1 до 1440):")
        return

    await state.update_data(usercol_vote_duration=minutes)
    await message.answer(
        "👥 *ЛИМИТ УЧАСТНИКОВ*\n\n"
        "Сколько максимум человек может участвовать в вашем сборе? Введите число:",
        parse_mode="Markdown"
    )
    await state.set_state(RegistrationStates.waiting_usercol_max_participants)

@router.message(RegistrationStates.waiting_usercol_max_participants)
async def process_usercol_max_participants(message: Message, state: FSMContext):
    limit = validate_input(message.text.strip() if message.text else "", 1, 1000)
    if limit is None:
        await message.answer("❌ Введите целое число от 1 до 1000:")
        return

    await state.update_data(usercol_max_participants=limit)
    data = await state.get_data()
    options = data['usercol_time_options']
    minutes = data['usercol_vote_duration']
    options_text = ", ".join(options)

    await message.answer(
        "👀 *ПРОВЕРЬТЕ ПЕРЕД ЗАПУСКОМ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🕐 Варианты времени: {options_text}\n"
        f"⏱ Голосование идёт: {minutes} мин.\n"
        f"👥 Лимит участников: {limit}\n\n"
        "Запустить голосование в группе?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🚀 Запустить голосование", callback_data="usercol_votelaunch")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="usercol_wizard_cancel")]
        ]),
        parse_mode="Markdown"
    )
    await state.set_state(None)

@router.callback_query(F.data == "usercol_votelaunch")
async def usercol_votelaunch(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    options = data.get('usercol_time_options')
    minutes = data.get('usercol_vote_duration')
    max_participants = data.get('usercol_max_participants')
    if not options or not minutes or not max_participants:
        await callback.answer("❌ Данные потерялись, начните заново", show_alert=True)
        await state.clear()
        return

    welcome_chat_id = get_welcome_chat_id()
    if not welcome_chat_id:
        await callback.answer("❌ Группа не привязана, обратитесь к администратору", show_alert=True)
        return

    real_user_id = callback.from_user.id
    with Database() as db:
        # Повторная проверка "на всякий случай" - вдруг кто-то успел создать
        # сбор, пока этот человек проходил мастер
        if db.get_active_user_collection():
            await callback.answer("❌ Кто-то уже успел создать сбор раньше вас - попробуйте позже", show_alert=True)
            await state.clear()
            return

        uc = db.create_user_collection(
            creator_id=real_user_id,
            creator_name=callback.from_user.full_name,
            creator_username=callback.from_user.username,
            vote_options=options,
            vote_duration_minutes=minutes,
            max_participants=max_participants,
        )

    vote_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"🕐 {opt}", callback_data=f"usercol_vote_{uc.id}_{idx}")]
        for idx, opt in enumerate(options)
    ])
    creator_label = f"@{callback.from_user.username}" if callback.from_user.username else callback.from_user.full_name
    vote_text = (
        "💎 *СОЗДАН СБОР ПОЛЬЗОВАТЕЛЯ ЗА АЛМАЗЫ* 💎\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"Собирает: {sanitize_text(creator_label)}\n"
        "⚠️ Администрация не несёт ответственности за этот сбор.\n\n"
        f"🗳 Голосуем за время начала - до {minutes} мин. Один голос на человека, "
        "изменить нельзя:\n\n"
        "*Проголосовали:*\n_пока никто_"
    )
    try:
        sent = await callback.bot.send_message(
            welcome_chat_id, vote_text,
            message_thread_id=get_welcome_topic_id(),
            reply_markup=vote_kb, parse_mode="Markdown"
        )
    except Exception as e:
        await callback.answer(f"❌ Не удалось опубликовать в группу: {e}", show_alert=True)
        return

    with Database() as db:
        db.set_user_collection_vote_message(uc.id, welcome_chat_id, sent.message_id)

    await state.clear()
    await safe_edit_text(
        callback.message,
        "✅ *Голосование запущено в группе!*\n\n"
        f"Итоги придут вам в бота примерно через {minutes} мин.",
        parse_mode="Markdown"
    )
    await callback.answer("✅ Опубликовано")

    for admin_id_str in get_all_admin_ids():
        admin_id = int(admin_id_str)
        try:
            await callback.bot.send_message(
                admin_id,
                f"ℹ️ Пользователь {sanitize_text(callback.from_user.full_name)} "
                f"({creator_label}) создал сбор за алмазы (запущено голосование за время).",
            )
        except Exception as e:
            logger.warning(f"Не удалось уведомить админа {admin_id} о новом сборе пользователя: {e}")

@group_router.callback_query(F.data.startswith("usercol_vote_"))
async def usercol_vote(callback: CallbackQuery):
    try:
        _, _, collection_id_str, idx_str = callback.data.split("_", 3)
        collection_id = int(collection_id_str)
        idx = int(idx_str)
    except ValueError:
        await callback.answer("❌ Ошибка голоса", show_alert=True)
        return

    with Database() as db:
        uc = db.get_user_collection(collection_id)
        if not uc or uc.status != 'voting':
            await callback.answer("❌ Голосование уже завершено", show_alert=True)
            return
        options = uc.vote_options.split(',')
        if idx >= len(options):
            await callback.answer("❌ Такого варианта нет", show_alert=True)
            return
        time_option = options[idx]
        creator_label = f"@{uc.creator_username}" if uc.creator_username else uc.creator_name
        minutes = uc.vote_duration_minutes

        voter_name = callback.from_user.full_name
        ok, msg = db.cast_user_collection_vote(collection_id, callback.from_user.id, voter_name, time_option)
        if not ok:
            await callback.answer(f"ℹ️ {msg}", show_alert=True)
            return

        votes = db.get_user_collection_votes(collection_id)

    await callback.answer(f"✅ Голос за {time_option} учтён")

    voted_lines = "\n".join(
        f"{i}. {sanitize_text(v.name)} — {v.time_option}" for i, v in enumerate(votes, 1)
    )
    vote_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"🕐 {opt}", callback_data=f"usercol_vote_{collection_id}_{i}")]
        for i, opt in enumerate(options)
    ])
    vote_text = (
        "💎 *СОЗДАН СБОР ПОЛЬЗОВАТЕЛЯ ЗА АЛМАЗЫ* 💎\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"Собирает: {sanitize_text(creator_label)}\n"
        "⚠️ Администрация не несёт ответственности за этот сбор.\n\n"
        f"🗳 Голосуем за время начала - до {minutes} мин. Один голос на человека, "
        "изменить нельзя:\n\n"
        f"*Проголосовали:*\n{voted_lines}"
    )
    try:
        await callback.message.edit_text(vote_text, reply_markup=vote_kb, parse_mode="Markdown")
    except Exception as e:
        logger.warning(f"Не удалось обновить список голосов сбора {collection_id}: {e}")

async def finalize_user_collection_vote(bot, uc):
    """Подводит итог голосования - вызывается сторожевым циклом, когда время
    голосования истекло. Удаляет сообщение с кнопками в группе, публикует
    итог, и шлёт создателю кнопку "Запустить сбор" на выигравшее время."""
    with Database() as db:
        results = db.get_user_collection_vote_results(uc.id)
        options = uc.vote_options.split(',')
        if results:
            winner_time = max(results.items(), key=lambda kv: kv[1])[0]
        else:
            winner_time = options[0]
        db.close_user_collection_vote(uc.id, winner_time)

    if uc.vote_chat_id and uc.vote_message_id:
        try:
            await bot.delete_message(uc.vote_chat_id, uc.vote_message_id)
        except Exception as e:
            logger.warning(f"Не удалось удалить сообщение голосования сбора пользователя {uc.id}: {e}")

    total_votes = sum(results.values()) if results else 0
    results_lines = "\n".join(f"• {t}: {c} 👍" for t, c in sorted(results.items(), key=lambda kv: -kv[1])) if results else "_никто не проголосовал_"

    if uc.vote_chat_id:
        try:
            await bot.send_message(
                uc.vote_chat_id,
                "🏁 *Голосование за время сбора завершено!*\n\n"
                f"{results_lines}\n\n"
                f"🕐 Победило время: *{winner_time}*\n\n"
                "Ожидайте объявления о начале сбора.",
                message_thread_id=get_welcome_topic_id(),
                parse_mode="Markdown"
            )
        except Exception as e:
            logger.warning(f"Не удалось опубликовать итог голосования сбора пользователя {uc.id}: {e}")

    try:
        await bot.send_message(
            resolve_chat_id(uc.creator_id),
            "🏁 *Голосование за время вашего сбора завершено!*\n\n"
            f"{results_lines}\n\n"
            f"👥 Всего голосов: {total_votes}\n"
            f"🕐 Победило время: *{winner_time}*\n\n"
            "Когда будете готовы - запускайте сбор:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=f"🚀 Запустить сбор на {winner_time}", callback_data=f"usercol_go_{uc.id}")]
            ]),
            parse_mode="Markdown"
        )
    except Exception as e:
        logger.warning(f"Не удалось уведомить создателя {uc.creator_id} об итогах голосования: {e}")

@router.callback_query(F.data.startswith("usercol_go_"))
async def usercol_go(callback: CallbackQuery):
    collection_id = int(callback.data[len("usercol_go_"):])
    with Database() as db:
        uc = db.get_user_collection(collection_id)
        if not uc:
            await callback.answer("❌ Сбор не найден", show_alert=True)
            return
        if uc.creator_id != callback.from_user.id:
            await callback.answer("⛔ Запустить сбор может только тот, кто его создавал", show_alert=True)
            return
        if uc.status != 'voted':
            await callback.answer("❌ Этот сбор уже запущен или закрыт", show_alert=True)
            return

        admin_collection_open = db.get_setting('collection_open', '0') == '1'
        if admin_collection_open:
            await callback.answer(
                "❌ Сейчас идёт основной сбор от администрации - подождите, пока он закроется", show_alert=True
            )
            return

    welcome_chat_id = get_welcome_chat_id()
    if not welcome_chat_id:
        await callback.answer("❌ Группа не привязана", show_alert=True)
        return

    # Тот же фикс, что и в admin_auto_mode_confirm/announce_publish: отвечаем
    # на callback СРАЗУ, а не после рассылки всем "ожидающим роли" (иначе
    # callback query успевает протухнуть - "query is too old").
    await callback.answer("⏳ Публикую и рассылаю...")
    try:
        await safe_edit_text(callback.message, "⏳ *Публикую объявление и рассылаю уведомления...*", parse_mode="Markdown")
    except Exception:
        pass

    creator_label = f"@{callback.from_user.username}" if callback.from_user.username else callback.from_user.full_name
    bot_info = await callback.bot.get_me()
    deep_link = f"https://t.me/{bot_info.username}?start=usercol{collection_id}"
    announce_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💎 Участвовать (алмазы)", url=deep_link)]
    ])
    announce_text = (
        "💎 *СБОР ЗА АЛМАЗЫ ОТКРЫТ!* 💎\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"Собирает: {sanitize_text(creator_label)}\n"
        f"🕐 Время начала: *{uc.winner_time}*\n"
        f"👥 Мест: *{uc.max_participants}*\n\n"
        "⚠️ Администрация не несёт ответственности за этот сбор - он ведётся "
        "от лица собирателя. Все вопросы по оплате - к нему.\n\n"
        "Жмите кнопку, чтобы присоединиться:"
    )
    try:
        sent = await callback.bot.send_message(
            welcome_chat_id, announce_text,
            message_thread_id=get_welcome_topic_id(),
            reply_markup=announce_kb, parse_mode="Markdown"
        )
    except Exception as e:
        try:
            await safe_edit_text(callback.message, f"❌ *Не удалось опубликовать:*\n{e}", parse_mode="Markdown")
        except Exception:
            pass
        return

    with Database() as db:
        db.activate_user_collection(collection_id, welcome_chat_id, sent.message_id)

    await notify_pending_users_collection_started(
        callback.bot,
        f"💎 *Начался сбор за алмазы у {sanitize_text(creator_label)}!*\n\n"
        f"🕐 Время начала: {uc.winner_time}\nМожете участвовать - жмите кнопку ниже:",
        deep_link=deep_link
    )

    await safe_edit_text(
        callback.message,
        f"✅ *Сбор запущен на {uc.winner_time}!*\n\n"
        "Объявление опубликовано в группе. Люди будут присоединяться через "
        "бота, чеки будут приходить вам сюда на одобрение.\n\n"
        "Когда соберёте всех - откройте «💎 Мой сбор» в профиле, там будут "
        "кнопки «Завершить» и «Закрыть».",
        parse_mode="Markdown"
    )

# ----- Участник присоединяется к сбору пользователя -----

async def usercol_join_entry(message: Message, state: FSMContext, collection_id: int):
    real_user_id = message.from_user.id
    with Database() as db:
        uc = db.get_user_collection(collection_id)
        if not uc or uc.status != 'active':
            await message.answer("❌ Этот сбор уже завершён или закрыт.")
            return

        existing = db.get_user_collection_participant_by_user(collection_id, real_user_id)
        if existing:
            status_label = {'pending': '🧾 чек на проверке у собирателя', 'approved': '✅ вы уже в сборе',
                             'rejected': '❌ чек отклонён - напишите собирателю'}.get(existing.receipt_status, existing.receipt_status)
            await message.answer(f"ℹ️ Вы уже участвуете в этом сборе: {status_label}")
            return

        claimed = db.count_user_collection_claimed_slots(collection_id)
        if claimed >= uc.max_participants:
            await message.answer(
                f"😢 *Мест больше нет!*\n\n"
                f"В этом сборе лимит {uc.max_participants} чел. - все места уже заняты "
                "или ждут проверки чеков.",
                parse_mode="Markdown"
            )
            return

        registry = db.get_nickname_tag(real_user_id)
        participant = db.get_participant(real_user_id)
        nickname = registry.game_nickname if registry else (participant.game_nickname if participant else None)
        tag = registry.game_tag if registry else (participant.game_tag if participant else None)

        if not nickname or not tag:
            topic_link = get_topic_link(get_nickname_topic_id())
            kb = None
            if topic_link:
                kb = InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="📝 Перейти в тему «Ники и теги»", url=topic_link)]
                ])
            await message.answer(
                "⚠️ *Не найден ваш ник и тег*\n\n"
                "Сначала напишите в теме «Ники и теги» строку вида:\n"
                "`+ник ВАШНИК  тег ВАШТЕГ`\n\n"
                "После этого попробуйте присоединиться к сбору ещё раз.",
                reply_markup=kb, parse_mode="Markdown"
            )
            return

    await message.answer(
        f"💎 *Присоединяетесь к сбору* (собирает {sanitize_text(uc.creator_name)})\n\n"
        "Сколько алмазов приносите? Введите число:",
        parse_mode="Markdown"
    )
    await state.update_data(usercol_join_id=collection_id)
    await state.set_state(RegistrationStates.waiting_usercol_ruby_amount)

@router.message(RegistrationStates.waiting_usercol_ruby_amount)
async def process_usercol_ruby_amount(message: Message, state: FSMContext):
    amount = validate_input(message.text.strip() if message.text else "", 1, 100000)
    if amount is None:
        await message.answer("❌ Введите целое число алмазов:")
        return

    await state.update_data(usercol_ruby_amount=amount)
    await message.answer(
        f"💎 {amount} алмазов. Теперь пришлите скрин оплаты (фото):"
    )
    await state.set_state(RegistrationStates.waiting_usercol_receipt)

@router.message(RegistrationStates.waiting_usercol_receipt, F.photo)
async def process_usercol_receipt(message: Message, state: FSMContext):
    data = await state.get_data()
    collection_id = data.get('usercol_join_id')
    amount = data.get('usercol_ruby_amount')
    if not collection_id or not amount:
        await message.answer("❌ Данные потерялись, начните заново - нажмите кнопку сбора в группе.")
        await state.clear()
        return

    real_user_id = message.from_user.id
    with Database() as db:
        uc = db.get_user_collection(collection_id)
        if not uc or uc.status != 'active':
            await message.answer("❌ Этот сбор уже завершён или закрыт.")
            await state.clear()
            return

        creator_id = uc.creator_id
        max_participants = uc.max_participants

        # Проверяем ЗАНОВО прямо тут (не только при первом нажатии "Участвовать") -
        # пока человек вводил сумму и слал скрин, лимит мог заполниться другими.
        existing = db.get_user_collection_participant_by_user(collection_id, real_user_id)
        if not existing:
            claimed = db.count_user_collection_claimed_slots(collection_id)
            if claimed >= max_participants:
                await message.answer(
                    f"😢 *Мест больше нет!*\n\nПока вы заполняли форму, свободные места закончились "
                    f"(лимит {max_participants} чел.).",
                    parse_mode="Markdown"
                )
                await state.clear()
                return

        registry = db.get_nickname_tag(real_user_id)
        participant = db.get_participant(real_user_id)
        nickname = registry.game_nickname if registry else (participant.game_nickname if participant else None)
        tag = registry.game_tag if registry else (participant.game_tag if participant else None)

        file_id = message.photo[-1].file_id
        p = db.add_user_collection_participant(
            collection_id=collection_id, user_id=real_user_id,
            name=message.from_user.full_name, username=message.from_user.username,
            game_nickname=nickname, game_tag=tag, ruby_amount=amount,
            receipt_file_id=file_id,
        )
        participant_id = p.id
        receipt_file_id = p.receipt_file_id

    await state.clear()
    await message.answer(
        "✅ Чек отправлен собирателю на проверку. Как только он одобрит - вы в сборе!"
    )

    nick_line = f"🎮 Ник: `{sanitize_for_code_span(nickname)}`\n🏷 Тег: `{sanitize_for_code_span(tag)}`\n" if nickname and tag else ""
    try:
        await message.bot.send_photo(
            resolve_chat_id(creator_id),
            receipt_file_id,
            caption=(
                "🧾 *Новый чек по вашему сбору*\n\n"
                f"👤 {sanitize_text(message.from_user.full_name)}"
                + (f" (@{sanitize_text(message.from_user.username)})" if message.from_user.username else "") + "\n"
                + nick_line +
                f"💎 Алмазов: {amount}"
            ),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="✅ Одобрить", callback_data=f"usercol_approve_{participant_id}"),
                 InlineKeyboardButton(text="❌ Отклонить", callback_data=f"usercol_reject_{participant_id}")]
            ]),
            parse_mode="Markdown"
        )
    except Exception as e:
        logger.warning(f"Не удалось отправить чек собирателю {creator_id}: {e}")

@router.callback_query(F.data.startswith("usercol_approve_"))
async def usercol_approve(callback: CallbackQuery):
    participant_id = int(callback.data[len("usercol_approve_"):])
    with Database() as db:
        p = db.get_user_collection_participant(participant_id)
        if not p:
            await callback.answer("❌ Не найден", show_alert=True)
            return
        uc = db.get_user_collection(p.collection_id)
        if not uc or uc.creator_id != callback.from_user.id:
            await callback.answer("⛔ Одобрять может только собиратель этого сбора", show_alert=True)
            return
        if p.receipt_status == 'approved':
            await callback.answer("Уже одобрено ранее", show_alert=True)
            return
        participant_user_id = p.user_id
        collection_id = uc.id
        creator_name = uc.creator_name
        db.set_user_collection_participant_status(participant_id, 'approved')

    await callback.answer("✅ Одобрено")
    try:
        await callback.message.edit_caption(
            caption=(callback.message.caption or "") + "\n\n✅ *ОДОБРЕНО*",
            reply_markup=None,
            parse_mode="Markdown"
        )
    except Exception:
        pass
    try:
        await callback.bot.send_message(
            resolve_chat_id(participant_user_id),
            f"✅ *Ваш чек одобрен!* Вы в сборе у {sanitize_text(creator_name)}.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="📋 Список участников сбора", callback_data=f"usercol_partlist_{collection_id}")],
                [InlineKeyboardButton(text="❌ Отменить участие в сборе", callback_data=f"usercol_cancelme_ask_{collection_id}")]
            ]),
            parse_mode="Markdown"
        )
    except Exception as e:
        logger.warning(f"Не удалось уведомить участника {participant_user_id} об одобрении: {e}")

@router.callback_query(F.data.startswith("usercol_reject_"))
async def usercol_reject(callback: CallbackQuery):
    participant_id = int(callback.data[len("usercol_reject_"):])
    with Database() as db:
        p = db.get_user_collection_participant(participant_id)
        if not p:
            await callback.answer("❌ Не найден", show_alert=True)
            return
        uc = db.get_user_collection(p.collection_id)
        if not uc or uc.creator_id != callback.from_user.id:
            await callback.answer("⛔ Отклонять может только собиратель этого сбора", show_alert=True)
            return
        user_id = p.user_id
        db.db.delete(db.get_user_collection_participant(participant_id))
        db.db.commit()

    await callback.answer("❌ Отклонено")
    try:
        await callback.message.edit_caption(
            caption=(callback.message.caption or "") + "\n\n❌ *ОТКЛОНЕНО*",
            reply_markup=None,
            parse_mode="Markdown"
        )
    except Exception:
        pass
    try:
        await callback.bot.send_message(
            resolve_chat_id(user_id),
            "❌ *Ваш чек отклонён собирателем.* Если это ошибка - свяжитесь с ним, "
            "или нажмите кнопку сбора в группе ещё раз, чтобы отправить чек заново.",
            parse_mode="Markdown"
        )
    except Exception as e:
        logger.warning(f"Не удалось уведомить участника {user_id} об отклонении: {e}")

# ----- «Мой сбор» - управление у создателя -----

def usercol_status_label(status: str) -> str:
    return {
        'voting': '🗳 Идёт голосование за время',
        'voted': '🏁 Голосование завершено, ждёт запуска',
        'active': '💎 Сбор идёт',
        'finished': '✅ Завершён',
        'closed': '❌ Закрыт',
    }.get(status, status)

@router.callback_query(F.data == "usercol_my")
async def usercol_my(callback: CallbackQuery):
    real_user_id = callback.from_user.id
    with Database() as db:
        uc = db.get_active_user_collection()
        if not uc or uc.creator_id != real_user_id:
            await callback.answer("❌ У вас сейчас нет активного сбора", show_alert=True)
            return
        participants = db.get_user_collection_participants(uc.id)
        approved = [p for p in participants if p.receipt_status == 'approved']
        pending = [p for p in participants if p.receipt_status == 'pending']

    text = (
        "💎 *МОЙ СБОР ЗА АЛМАЗЫ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📊 Статус: {usercol_status_label(uc.status)}\n"
        f"👥 Лимит мест: {uc.max_participants}\n"
    )
    if uc.winner_time:
        text += f"🕐 Время: {uc.winner_time}\n"
    text += f"✅ Одобрено: {len(approved)}\n"
    if pending:
        text += f"🧾 Ждут проверки: {len(pending)}\n"

    rows = []
    if uc.status == 'voted':
        rows.append([InlineKeyboardButton(text=f"🚀 Запустить сбор на {uc.winner_time}", callback_data=f"usercol_go_{uc.id}")])
    if uc.status == 'active':
        rows.append([InlineKeyboardButton(text="📋 Список участников", callback_data=f"usercol_mylist_{uc.id}")])
        if approved:
            rows.append([InlineKeyboardButton(text="🎮 Пригласить в игру", callback_data=f"usercol_invite_{uc.id}")])
        rows.append([InlineKeyboardButton(text="🏁 Завершить сбор", callback_data=f"usercol_finishask_{uc.id}")])
    rows.append([InlineKeyboardButton(text="❌ Закрыть сбор", callback_data=f"usercol_closeask_{uc.id}")])
    rows.append([InlineKeyboardButton(text="🔙 Назад в профиль", callback_data="profile_back")])

    await send_callback_with_background(callback, text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="Markdown")
    await callback.answer()

@router.callback_query(F.data.startswith("usercol_mylist_"))
async def usercol_mylist(callback: CallbackQuery):
    collection_id = int(callback.data[len("usercol_mylist_"):])
    with Database() as db:
        uc = db.get_user_collection(collection_id)
        if not uc or uc.creator_id != callback.from_user.id:
            await callback.answer("⛔ Это не ваш сбор", show_alert=True)
            return
        approved = db.get_user_collection_participants(collection_id, approved_only=True)

    if not approved:
        text = "📋 *УЧАСТНИКИ СБОРА*\n\nПока никого нет."
    else:
        lines = ["📋 *УЧАСТНИКИ СБОРА*", "━━━━━━━━━━━━━━━━━━━━━━", ""]
        total = 0
        for i, p in enumerate(approved, 1):
            crown = admin_badge(abs(p.user_id))
            lines.append(
                f"{i}. {crown}{sanitize_text(p.name)}"
                + (f" (@{sanitize_text(p.username)})" if p.username else "")
                + (f" ник `{sanitize_for_code_span(p.game_nickname)}`" if p.game_nickname else "")
                + (f" тег `{sanitize_for_code_span(p.game_tag)}`" if p.game_tag else "")
                + f" — 💎 {p.ruby_amount}"
            )
            total += p.ruby_amount
        lines.append("")
        lines.append(f"💎 Всего алмазов: {total}")
        text = "\n".join(lines)

    await send_callback_with_background(
        callback, text,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="usercol_my")]]),
        parse_mode="Markdown"
    )
    await callback.answer()

@router.callback_query(F.data.startswith("usercol_invite_"))
async def usercol_invite(callback: CallbackQuery):
    """Рассылает всем одобренным участникам сбора приглашение в игру - с ником
    и тегом САМОГО СОБИРАТЕЛЯ (чтобы участники знали, кого искать в игре), и
    кнопкой перехода в игру."""
    collection_id = int(callback.data[len("usercol_invite_"):])
    with Database() as db:
        uc = db.get_user_collection(collection_id)
        if not uc or uc.creator_id != callback.from_user.id:
            await callback.answer("⛔ Это не ваш сбор", show_alert=True)
            return
        approved = db.get_user_collection_participants(collection_id, approved_only=True)
        if not approved:
            await callback.answer("❌ Пока никто не одобрен - приглашать некого", show_alert=True)
            return

        registry = db.get_nickname_tag(uc.creator_id)
        creator_participant = db.get_participant(uc.creator_id)
        creator_nick = registry.game_nickname if registry else (creator_participant.game_nickname if creator_participant else None)
        creator_tag = registry.game_tag if registry else (creator_participant.game_tag if creator_participant else None)
        creator_name = uc.creator_name
        participant_ids = [p.user_id for p in approved]

    nick_line = ""
    if creator_nick and creator_tag:
        nick_line = f"🎮 Ник: `{sanitize_for_code_span(creator_nick)}`\n🏷 Тег: `{sanitize_for_code_span(creator_tag)}`\n\n"

    invite_text = (
        "🎮 *ИГРА НАЧИНАЕТСЯ!*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"Собиратель: {sanitize_text(creator_name)}\n"
        f"{nick_line}"
        "Присоединяйтесь к нему в игре! 💎"
    )
    invite_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=config.GAME_BUTTON_TEXT, url=config.GAME_LINK)]
    ])

    await callback.answer("⏳ Приглашаю всех, это может занять время...")

    sent_count = 0
    for user_id in participant_ids:
        ok = await safe_send_message(
            callback.bot, resolve_chat_id(user_id), invite_text,
            reply_markup=invite_kb, parse_mode="Markdown"
        )
        if ok:
            sent_count += 1
        await asyncio.sleep(0.05)

    try:
        await callback.message.answer(f"✅ Приглашено в игру: {sent_count} из {len(participant_ids)}")
    except Exception as e:
        logger.warning(f"Не удалось показать итог приглашения в игру: {e}")

@router.callback_query(F.data.startswith("usercol_finishask_"))
async def usercol_finishask(callback: CallbackQuery):
    collection_id = int(callback.data[len("usercol_finishask_"):])
    with Database() as db:
        uc = db.get_user_collection(collection_id)
        if not uc or uc.creator_id != callback.from_user.id:
            await callback.answer("⛔ Это не ваш сбор", show_alert=True)
            return
        count = len(db.get_user_collection_participants(collection_id, approved_only=True))

    await send_callback_with_background(
        callback,
        f"⚠️ *Завершить сбор?*\n\nУчастников: {count}. После завершения список "
        "разошлётся, а сбор закроется - изменить уже будет нельзя.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Да, завершить", callback_data=f"usercol_finishok_{collection_id}")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="usercol_my")]
        ]),
        parse_mode="Markdown"
    )
    await callback.answer()

@router.callback_query(F.data.startswith("usercol_finishok_"))
async def usercol_finishok(callback: CallbackQuery):
    collection_id = int(callback.data[len("usercol_finishok_"):])
    with Database() as db:
        uc = db.get_user_collection(collection_id)
        if not uc or uc.creator_id != callback.from_user.id:
            await callback.answer("⛔ Это не ваш сбор", show_alert=True)
            return

        approved = db.get_user_collection_participants(collection_id, approved_only=True)
        # Забираем всё нужное в обычные переменные ДО commit - иначе после
        # finish_user_collection() эти объекты "протухнут" (expire_on_commit)
        # и обращение к их полям ниже упадёт с DetachedInstanceError.
        creator_name = uc.creator_name
        creator_id = uc.creator_id
        approved_data = [{
            'user_id': p.user_id, 'name': p.name,
            'game_nickname': p.game_nickname, 'game_tag': p.game_tag,
            'ruby_amount': p.ruby_amount,
        } for p in approved]

        db.create_user_collection_backup(collection_id, f"{creator_name} ({len(approved_data)} чел.)")
        db.finish_user_collection(collection_id)

    lines = [
        "📋 *ФИНАЛЬНЫЙ СПИСОК СБОРА ЗА АЛМАЗЫ*",
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
        "",
        f"👤 Собиратель: {sanitize_text(creator_name)} (ID: `{creator_id}`)",
        "",
    ]
    for i, p in enumerate(approved_data, 1):
        lines.append(f"{i}. {sanitize_text(p['name'])}")
        if p['game_nickname']:
            lines.append(f"   🎮 Ник: `{sanitize_for_code_span(p['game_nickname'])}`")
        if p['game_tag']:
            lines.append(f"   🏷 Тег: `{sanitize_for_code_span(p['game_tag'])}`")
        lines.append(f"   💎 Алмазов: {p['ruby_amount']}")
        lines.append("   ─────────────────────")
    final_text = "\n".join(lines)

    await safe_edit_text(
        callback.message,
        "✅ *Сбор завершён!* Финальный список ниже - можно скопировать.",
        parse_mode="Markdown"
    )
    for chunk_start in range(0, len(final_text), 3500):
        await callback.message.answer(final_text[chunk_start:chunk_start + 3500], parse_mode="Markdown")
    await callback.answer("✅ Завершено")

    for p in approved_data:
        try:
            await callback.bot.send_message(
                resolve_chat_id(p['user_id']),
                f"🎉 Сбор от {sanitize_text(creator_name)} завершён - готовьтесь к игре!",
            )
        except Exception as e:
            logger.warning(f"Не удалось уведомить {p['user_id']} о завершении сбора пользователя: {e}")

    for admin_id_str in get_all_admin_ids():
        admin_id = int(admin_id_str)
        try:
            await callback.bot.send_message(
                admin_id,
                f"🏁 Сбор пользователя {sanitize_text(creator_name)} завершён. Участников: {len(approved_data)}.",
            )
        except Exception as e:
            logger.warning(f"Не удалось уведомить админа {admin_id} о завершении сбора пользователя: {e}")

@router.callback_query(F.data.startswith("usercol_closeask_"))
async def usercol_closeask(callback: CallbackQuery):
    collection_id = int(callback.data[len("usercol_closeask_"):])
    with Database() as db:
        uc = db.get_user_collection(collection_id)
        if not uc or uc.creator_id != callback.from_user.id:
            await callback.answer("⛔ Это не ваш сбор", show_alert=True)
            return

    await send_callback_with_background(
        callback,
        "⚠️⚠️⚠️ *ЗАКРЫТЬ СБОР?* ⚠️⚠️⚠️\n\n"
        "При нажатии этой кнопки ваш сбор полностью сбрасывается, и все списки "
        "участников очищаются. Отменить это будет нельзя.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Да, закрыть и всё сбросить", callback_data=f"usercol_closeok_{collection_id}")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="usercol_my")]
        ]),
        parse_mode="Markdown"
    )
    await callback.answer()

@router.callback_query(F.data.startswith("usercol_closeok_"))
async def usercol_closeok(callback: CallbackQuery):
    collection_id = int(callback.data[len("usercol_closeok_"):])
    with Database() as db:
        uc = db.get_user_collection(collection_id)
        if not uc or uc.creator_id != callback.from_user.id:
            await callback.answer("⛔ Это не ваш сбор", show_alert=True)
            return

        participants = db.get_user_collection_participants(collection_id)
        # Забираем всё нужное в обычные переменные ДО commit - close_user_collection()
        # ниже "протухнет" uc и participants (expire_on_commit), обращение к их
        # полям после выхода из "with" упадёт с DetachedInstanceError. Именно
        # это и роняло кнопку "Закрыть сбор" с "Произошла ошибка".
        creator_name = uc.creator_name
        was_voting = uc.status == 'voting'
        vote_chat_id = uc.vote_chat_id
        vote_message_id = uc.vote_message_id
        participant_ids = [p.user_id for p in participants]

        if participants:
            db.create_user_collection_backup(collection_id, f"{creator_name} - закрыт вручную")
        db.clear_user_collection_participants(collection_id)
        db.close_user_collection(collection_id)

    if vote_chat_id and vote_message_id and was_voting:
        try:
            await callback.bot.delete_message(vote_chat_id, vote_message_id)
        except Exception:
            pass

    await safe_edit_text(
        callback.message,
        "✅ *Сбор закрыт.* Все списки участников очищены.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 В профиль", callback_data="profile_back")]]),
        parse_mode="Markdown"
    )
    await callback.answer("✅ Закрыто")

    for user_id in participant_ids:
        try:
            await callback.bot.send_message(
                resolve_chat_id(user_id),
                f"❌ Сбор от {sanitize_text(creator_name)} закрыт создателем - он аннулирован.",
            )
        except Exception as e:
            logger.warning(f"Не удалось уведомить {user_id} о закрытии сбора пользователя: {e}")

    for admin_id_str in get_all_admin_ids():
        admin_id = int(admin_id_str)
        try:
            await callback.bot.send_message(
                admin_id,
                f"❌ Сбор пользователя {sanitize_text(creator_name)} закрыт (аннулирован создателем).",
            )
        except Exception as e:
            logger.warning(f"Не удалось уведомить админа {admin_id} о закрытии сбора пользователя: {e}")

@router.callback_query(F.data.startswith("usercol_partlist_"))
async def usercol_partlist(callback: CallbackQuery):
    """Список участников сбора - доступен любому, кто сам в нём одобрен
    (участники видят друг друга, не только собиратель)."""
    collection_id = int(callback.data[len("usercol_partlist_"):])
    with Database() as db:
        uc = db.get_user_collection(collection_id)
        if not uc:
            await callback.answer("❌ Сбор не найден", show_alert=True)
            return
        me = db.get_user_collection_participant_by_user(collection_id, callback.from_user.id)
        if not me or me.receipt_status != 'approved':
            await callback.answer("⛔ Список виден только одобренным участникам этого сбора", show_alert=True)
            return
        approved = db.get_user_collection_participants(collection_id, approved_only=True)

    lines = [f"📋 *УЧАСТНИКИ СБОРА* ({sanitize_text(uc.creator_name)})", "━━━━━━━━━━━━━━━━━━━━━━", ""]
    for i, p in enumerate(approved, 1):
        lines.append(
            f"{i}. {sanitize_text(p.name)}"
            + (f" ник `{sanitize_for_code_span(p.game_nickname)}`" if p.game_nickname else "")
            + (f" тег `{sanitize_for_code_span(p.game_tag)}`" if p.game_tag else "")
        )
    await callback.message.answer(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отменить моё участие", callback_data=f"usercol_cancelme_ask_{collection_id}")]
        ]),
        parse_mode="Markdown"
    )
    await callback.answer()

@router.callback_query(F.data.startswith("usercol_cancelme_ask_"))
async def usercol_cancelme_ask(callback: CallbackQuery):
    collection_id = int(callback.data[len("usercol_cancelme_ask_"):])
    with Database() as db:
        uc = db.get_user_collection(collection_id)
        p = db.get_user_collection_participant_by_user(collection_id, callback.from_user.id)
    if not uc or uc.status != 'active' or not p:
        await callback.answer("❌ Вы не участвуете в этом сборе (или он уже закрыт)", show_alert=True)
        return

    await callback.message.answer(
        "⚠️ *Вы точно хотите выйти из сбора за алмазы?*\n\n"
        "Ваше место освободится, собиратель узнает об этом.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Да, выйти", callback_data=f"usercol_cancelme_ok_{collection_id}")],
            [InlineKeyboardButton(text="❌ Остаться", callback_data="noop")]
        ]),
        parse_mode="Markdown"
    )
    await callback.answer()

@router.callback_query(F.data.startswith("usercol_cancelme_ok_"))
async def usercol_cancelme_ok(callback: CallbackQuery):
    """Участник сам выходит из сбора за алмазы - удаляется из списка,
    собирателю уходит уведомление, место освобождается."""
    collection_id = int(callback.data[len("usercol_cancelme_ok_"):])
    real_user_id = callback.from_user.id
    with Database() as db:
        uc = db.get_user_collection(collection_id)
        p = db.get_user_collection_participant_by_user(collection_id, real_user_id)
        if not uc or not p:
            await callback.answer("❌ Вы уже не в этом сборе", show_alert=True)
            return
        creator_id = uc.creator_id
        ruby_amount = p.ruby_amount
        db.db.delete(p)
        db.db.commit()

    await callback.answer("✅ Вы вышли из сбора")
    try:
        await callback.message.edit_text("❌ *Вы вышли из сбора за алмазы.*", parse_mode="Markdown")
    except Exception:
        try:
            await callback.message.answer("❌ *Вы вышли из сбора за алмазы.*", parse_mode="Markdown")
        except Exception:
            pass

    try:
        uname = f"@{callback.from_user.username}" if callback.from_user.username else callback.from_user.full_name
        await callback.bot.send_message(
            resolve_chat_id(creator_id),
            f"❌ {sanitize_text(callback.from_user.full_name)} ({sanitize_text(uname)}) сам(а) отменил(а) "
            f"участие в вашем сборе за алмазы (было {ruby_amount} 💎). Место освободилось.",
        )
    except Exception as e:
        logger.warning(f"Не удалось уведомить собирателя {creator_id} об отмене участия: {e}")

# ----- Админ: наблюдение и принудительное закрытие сборов игроков -----

@router.callback_query(F.data == "admin_usercol_view")
async def admin_usercol_view(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    with Database() as db:
        uc = db.get_active_user_collection()
        approved_count = 0
        pending_count = 0
        if uc:
            participants = db.get_user_collection_participants(uc.id)
            approved_count = len([p for p in participants if p.receipt_status == 'approved'])
            pending_count = len([p for p in participants if p.receipt_status == 'pending'])

    rows = []
    if not uc:
        text = (
            "🎮 *СБОРЫ ИГРОКОВ*\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "Сейчас нет ни одного активного сбора от пользователей."
        )
    else:
        creator_label = f"@{sanitize_text(uc.creator_username)}" if uc.creator_username else sanitize_text(uc.creator_name)
        text = (
            "🎮 *СБОРЫ ИГРОКОВ*\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"👤 Кто запустил: *{sanitize_text(uc.creator_name)}* ({creator_label})\n"
            f"🆔 ID: `{uc.creator_id}`\n"
            f"📊 Статус: {usercol_status_label(uc.status)}\n"
        )
        if uc.winner_time:
            text += f"🕐 Время: {uc.winner_time}\n"
        if uc.status == 'active':
            text += f"✅ Одобрено: {approved_count}\n"
            if pending_count:
                text += f"🧾 Ждут проверки: {pending_count}\n"
        text += (
            "\n_Это сбор от пользователя, не от администрации - вы его не ведёте, "
            "но можете принудительно закрыть при нарушениях._"
        )
        rows.append([InlineKeyboardButton(text="❌ Закрыть сбор пользователя", callback_data=f"admin_usercol_closeask_{uc.id}")])

    rows.append([InlineKeyboardButton(text="🔙 Назад", callback_data="admin_manage_scm")])
    await send_callback_with_background(callback, text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="Markdown")
    await callback.answer()

@router.callback_query(F.data.startswith("admin_usercol_closeask_"))
async def admin_usercol_closeask(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    collection_id = int(callback.data[len("admin_usercol_closeask_"):])
    with Database() as db:
        uc = db.get_user_collection(collection_id)
    if not uc or uc.status in ('finished', 'closed'):
        await callback.answer("❌ Этот сбор уже неактивен", show_alert=True)
        return

    await send_callback_with_background(
        callback,
        f"⚠️ *Принудительно закрыть сбор {sanitize_text(uc.creator_name)}?*\n\n"
        "Список участников очистится, создателю и участникам придёт уведомление "
        "о закрытии администрацией. Отменить нельзя.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Да, закрыть", callback_data=f"admin_usercol_closeok_{collection_id}")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_usercol_view")]
        ]),
        parse_mode="Markdown"
    )
    await callback.answer()

@router.callback_query(F.data.startswith("admin_usercol_closeok_"))
async def admin_usercol_closeok(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    collection_id = int(callback.data[len("admin_usercol_closeok_"):])
    with Database() as db:
        uc = db.get_user_collection(collection_id)
        if not uc or uc.status in ('finished', 'closed'):
            await callback.answer("❌ Этот сбор уже неактивен", show_alert=True)
            return

        participants = db.get_user_collection_participants(collection_id)
        creator_name = uc.creator_name
        creator_id = uc.creator_id
        was_voting = uc.status == 'voting'
        vote_chat_id = uc.vote_chat_id
        vote_message_id = uc.vote_message_id
        participant_ids = [p.user_id for p in participants]

        if participants:
            db.create_user_collection_backup(collection_id, f"{creator_name} - закрыт администрацией")
        db.clear_user_collection_participants(collection_id)
        db.close_user_collection(collection_id)

    if vote_chat_id and vote_message_id and was_voting:
        try:
            await callback.bot.delete_message(vote_chat_id, vote_message_id)
        except Exception:
            pass

    await safe_edit_text(
        callback.message,
        f"✅ *Сбор {sanitize_text(creator_name)} закрыт администрацией.*",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="admin_main")]]),
        parse_mode="Markdown"
    )
    await callback.answer("✅ Закрыто")

    try:
        await callback.bot.send_message(
            resolve_chat_id(creator_id),
            "❌ *Ваш сбор был принудительно закрыт администрацией.* "
            "Все списки участников очищены.",
            parse_mode="Markdown"
        )
    except Exception as e:
        logger.warning(f"Не удалось уведомить создателя {creator_id} о закрытии сбора администрацией: {e}")

    for user_id in participant_ids:
        try:
            await callback.bot.send_message(
                resolve_chat_id(user_id),
                f"❌ Сбор от {sanitize_text(creator_name)} закрыт администрацией - он аннулирован.",
            )
        except Exception as e:
            logger.warning(f"Не удалось уведомить {p.user_id} о закрытии сбора пользователя администрацией: {e}")

@router.callback_query(F.data == "profile_add_cancel")
async def profile_add_cancel(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.answer("Отменено")
    await show_profile(callback.message, real_user_id=callback.from_user.id)

@router.message(RegistrationStates.waiting_second_profile_nickname)
async def process_second_profile_nickname(message: Message, state: FSMContext):
    nickname = (message.text or "").strip()[:30]
    if not nickname:
        await message.answer("❌ Введите ник (текстом):")
        return
    # БАГ, который это чинит: раньше state.set_state() вызывался ПОСЛЕ
    # message.answer(). await message.answer() - это сетевой запрос, во время
    # которого управление на мгновение уходит в event loop. Если пользователь
    # успевал отправить ВТОРОЕ сообщение прямо следом (быстро ввёл ник и тег
    # подряд), оно могло прилететь и начать обрабатываться в это окно - когда
    # состояние ЕЩЁ не переключилось на "ждём тег". Тогда оба сообщения
    # попадали в этот же обработчик как "ник", а бот реально так и оставался
    # ждать тег - выглядело как зависание. Меняем порядок: сначала сохраняем
    # данные и переключаем состояние, потом отправляем сообщение - окно гонки
    # исчезает.
    await state.update_data(second_nickname=nickname)
    await state.set_state(RegistrationStates.waiting_second_profile_tag)
    await message.answer("Теперь введите игровой тег для второго профиля:")

@router.message(RegistrationStates.waiting_second_profile_tag)
async def process_second_profile_tag(message: Message, state: FSMContext):
    tag = (message.text or "").strip()[:20]
    if not tag:
        await message.answer("❌ Введите тег (текстом):")
        return

    data = await state.get_data()
    nickname = data.get('second_nickname', '')

    real_user_id = message.from_user.id
    with Database() as db:
        if db.get_second_profile(real_user_id):
            await state.clear()
            await message.answer("У вас уже есть второй профиль.")
            return

        existing = db.get_participant_by_tag(tag)
        if existing:
            # Тот же фикс порядка, что и выше - состояние переключаем ДО
            # отправки сообщения, чтобы повторный быстрый ввод тега не улетел
            # мимо (в теории и так остаётся в том же состоянии, но держим
            # порядок единообразным и безопасным на будущее).
            await state.update_data(second_nickname=nickname)
            await state.set_state(RegistrationStates.waiting_second_profile_tag)
            await message.answer(
                f"❌ Тег «{sanitize_text(tag)}» уже занят участником "
                f"«{sanitize_text(existing.game_nickname or existing.name)}». "
                "Введите другой, отличный от вашего основного и любого чужого:",
                parse_mode="Markdown"
            )
            return

        db.create_second_profile(
            real_user_id,
            name=message.from_user.full_name,
            username=message.from_user.username,
            nickname=nickname,
            tag=tag,
        )
        db.set_active_profile_slot(real_user_id, '2')

    await state.clear()

    await message.answer(
        f"✅ *Второй профиль создан!*\n\n"
        f"🎮 {sanitize_text(nickname)}\n"
        f"🏷 {sanitize_text(tag)}\n\n"
        "Сейчас активен именно он - нажмите «🎟 УЧАСТВОВАТЬ», чтобы зарегистрировать роль. "
        "Переключаться между профилями можно в «👤 Профиль».",
        parse_mode="Markdown"
    )

@router.callback_query(F.data == "profile_delete_second_confirm")
async def profile_delete_second_confirm(callback: CallbackQuery):
    with Database() as db:
        deleted = db.delete_second_profile(callback.from_user.id)
    await callback.answer("✅ Второй профиль удалён" if deleted else "❌ Не найден")
    await show_profile(callback.message, real_user_id=callback.from_user.id)

@router.callback_query(F.data == "topup_donat_start")
async def topup_donat_start(callback: CallbackQuery, state: FSMContext):
    with Database() as db:
        user_id = db.get_effective_user_id(callback.from_user.id)
        participant = db.get_participant(user_id)
    if not participant or participant.role != ParticipantRole.DONAT:
        await callback.answer("❌ Доступно только донатерам", show_alert=True)
        return
    if participant.receipt_status == 'pending':
        await callback.answer("У вас уже есть чек на проверке - дождитесь решения администратора", show_alert=True)
        return

    await safe_edit_text(
        callback.message,
        "➕ *ДОКУПИТЬ БИЛЕТЫ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"Сейчас у вас: *{participant.tickets}* билетов.\n\n"
        "Сколько билетов докупить? Введите число:",
        parse_mode="Markdown"
    )
    await state.set_state(RegistrationStates.waiting_topup_donat_amount)
    await callback.answer()

@router.message(RegistrationStates.waiting_topup_donat_amount)
async def process_topup_donat_amount(message: Message, state: FSMContext):
    with Database() as db:
        user_id = db.get_effective_user_id(message.from_user.id)
    text = message.text.strip() if message.text else ""

    count = validate_input(text, 1, 100)
    if count is None:
        await message.answer("❌ Введите число от 1 до 100")
        return

    total_price = count * get_price_per_ticket()

    with Database() as db:
        db.update_participant(user_id, {
            'pending_role': ParticipantRole.DONAT,
            'pending_tickets': count,
            'pending_total_price': total_price,
            'pending_ruby_amount': 0,
        })

    pay_info = get_active_payment_info()
    payment_info = f"\n💳 *Способ:* {pay_info['method_name']}\n📝 *Реквизиты:* {pay_info['details']}"

    await message.answer(
        f"💰 *Реквизиты для докупки билетов:*\n\n"
        f"🎫 *Докупаете:* {count} шт.\n"
        f"💵 *Сумма:* {total_price}₽\n"
        f"📊 *Цена за билет:* {get_price_per_ticket()}₽\n"
        f"{payment_info}\n\n"
        "🧾 *Пришлите скрин оплаты* - администратор его проверит и добавит билеты к вашим текущим.",
        parse_mode="Markdown"
    )
    await state.set_state(RegistrationStates.waiting_receipt)

@router.callback_query(F.data == "update_ruby_start")
async def update_ruby_start(callback: CallbackQuery, state: FSMContext):
    """Не докупка за деньги - у спонсора просто выросла сумма рубинов в игре
    (например было 400, стало 600), и нужно подтвердить новый скрин, чтобы
    засчитать прибавку. Без реквизитов оплаты - тут ничего не покупается."""
    with Database() as db:
        user_id = db.get_effective_user_id(callback.from_user.id)
        participant = db.get_participant(user_id)
    if not participant or participant.role != ParticipantRole.RUBY:
        await callback.answer("❌ Доступно только спонсорам", show_alert=True)
        return
    if participant.receipt_status == 'pending':
        await callback.answer("У вас уже есть чек на проверке - дождитесь решения администратора", show_alert=True)
        return

    await safe_edit_text(
        callback.message,
        "🔄 *ОБНОВИТЬ СУММУ РУБИНОВ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"Сейчас у вас учтено: *{participant.ruby_amount}* 💎\n\n"
        "Если сумма рубинов в игре выросла (не докупка, а просто стало больше) - "
        "введите, *на сколько именно прибавилось* (не общую сумму, а разницу).\n\n"
        "Например: было 400, стало 600 - введите `200`.",
        parse_mode="Markdown"
    )
    await state.set_state(RegistrationStates.waiting_update_ruby_amount)
    await callback.answer()

@router.message(RegistrationStates.waiting_update_ruby_amount)
async def process_update_ruby_amount(message: Message, state: FSMContext):
    with Database() as db:
        user_id = db.get_effective_user_id(message.from_user.id)
    text = message.text.strip() if message.text else ""

    amount = validate_input(text, 1, 100000)
    if amount is None:
        await message.answer("❌ Введите число от 1 и больше - именно прибавку, не общую сумму")
        return

    with Database() as db:
        db.update_participant(user_id, {
            'pending_role': ParticipantRole.RUBY,
            'pending_ruby_amount': amount,
            'pending_tickets': 0,
            'pending_total_price': 0,
        })

    await message.answer(
        f"💎 *Прибавка: {amount} рубинов*\n\n"
        "📸 Пришлите свежий скрин с актуальной суммой рубинов в игре - "
        "администратор проверит и добавит прибавку к вашим текущим.",
        parse_mode="Markdown"
    )
    await state.set_state(RegistrationStates.waiting_receipt)

@router.callback_query(F.data == "cancel_participation_ask")
async def cancel_participation_ask(callback: CallbackQuery):
    with Database() as db:
        user_id = db.get_effective_user_id(callback.from_user.id)
        participant = db.get_participant(user_id)
    if not participant or participant.role == ParticipantRole.PENDING:
        await callback.answer("❌ Вы сейчас не участвуете ни в каком сборе", show_alert=True)
        return

    await safe_edit_text(
        callback.message,
        "⚠️ *Вы точно хотите выйти со сбора?*\n\n"
        "Ваше место освободится, роль сбросится. Если передумаете - сможете "
        "выбрать роль заново, пока сбор открыт.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Да, выйти", callback_data="cancel_participation_ok")],
            [InlineKeyboardButton(text="❌ Остаться", callback_data="profile_back")]
        ]),
        parse_mode="Markdown"
    )
    await callback.answer()

@router.callback_query(F.data == "cancel_participation_ok")
async def cancel_participation_ok(callback: CallbackQuery):
    """Участник сам выходит из сбора SCM Party - роль сбрасывается в PENDING
    (место освобождается), админам уходит уведомление."""
    with Database() as db:
        user_id = db.get_effective_user_id(callback.from_user.id)
        participant = db.get_participant(user_id)
        if not participant or participant.role == ParticipantRole.PENDING:
            await callback.answer("❌ Вы уже не участвуете", show_alert=True)
            return
        old_role = participant.role
        role_name = get_role_name(old_role)
        db.update_participant(user_id, {
            'role': ParticipantRole.PENDING,
            'tickets': 0, 'ruby_amount': 0, 'total_price': 0,
            'receipt_status': 'none', 'approved_at': None,
            'pending_role': None, 'pending_tickets': 0, 'pending_ruby_amount': 0, 'pending_total_price': 0,
        })

    await callback.answer("✅ Вы вышли из сбора")
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await show_profile(callback.message, real_user_id=callback.from_user.id)

    for admin_id_str in get_all_admin_ids():
        admin_id = int(admin_id_str)
        try:
            uname = f"@{callback.from_user.username}" if callback.from_user.username else callback.from_user.full_name
            await callback.bot.send_message(
                admin_id,
                f"❌ {sanitize_text(callback.from_user.full_name)} ({sanitize_text(uname)}) "
                f"сам(а) отменил(а) участие в сборе (была роль: {role_name}).",
            )
        except Exception as e:
            logger.warning(f"Не удалось уведомить админа {admin_id} об отмене участия: {e}")

    await update_party_slots_message(callback.bot)

# ===== СТАТИСТИКА =====

@router.message(Command("stats"))
@require_subscription
async def cmd_stats(message: Message):
    if is_admin(message.from_user.id):
        await show_stats(message)
    else:
        await show_personal_stats(message)

@router.message(F.text == "📊 Статистика")
@require_subscription
async def handle_stats_button(message: Message):
    if is_admin(message.from_user.id):
        await show_stats(message)
    else:
        await show_personal_stats(message)

@router.message(F.text == "🏆 Рейтинг")
@require_subscription
async def handle_rating_button(message: Message):
    await show_badge_rating(message)

@router.callback_query(F.data == "back_to_main_menu")
async def handle_back_to_main_menu(callback: CallbackQuery):
    """БАГ, который это чинит: кнопка "🔙 Главное меню" (back_to_menu_row(),
    стоит на 7 экранах - Профиль/Список/Статистика/Помощь/Поддержка и т.д.) слала
    callback_data="back_to_main_menu", для которого не было ни одного
    обработчика - нажатие уходило в "необработанный callback_query" и ничего
    не происходило. Навигация в этом боте идёт через постоянную reply-клавиатуру
    внизу экрана, а не через инлайн-меню - так что тут просто убираем инлайн-
    кнопки с текущего экрана и напоминаем, где искать меню."""
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await callback.answer("👇 Используйте меню внизу экрана")

def _ru_plural(n: int, one: str, few: str, many: str) -> str:
    n_abs = abs(n) % 100
    if 11 <= n_abs <= 14:
        return many
    n1 = n_abs % 10
    if n1 == 1:
        return one
    if 2 <= n1 <= 4:
        return few
    return many

def build_rating_period_note() -> str:
    with Database() as db:
        period_start_str = db.get_setting('rating_period_start', '')
    if not period_start_str:
        return ""
    try:
        period_start = datetime.fromisoformat(period_start_str)
        reset_date = period_start + timedelta(days=180)
        return f"🔄 Обнулится: {reset_date.strftime('%d.%m.%Y')}"
    except ValueError:
        return ""

_BAR_RANK_COLORS = {1: "🟨", 2: "⬜", 3: "🟧"}
_BAR_DEFAULT_COLOR = "🟦"

def _progress_bar(value: int, max_value: int, rank: int = 0, width: int = 8) -> str:
    """Короткая цветная полоса прогресса (8 клеток) - золото/серебро/бронза
    для топ-3, синий для остальных. Раньше пробовали текстовый блок █, но он
    на некоторых телефонах рендерится огромным чёрным прямоугольником вместо
    тонкой полоски - вернулись к эмодзи-квадратам, но короче (8, не 20), чтобы
    не переноситься на телефоне вместе с текстом рядом."""
    color = _BAR_RANK_COLORS.get(rank, _BAR_DEFAULT_COLOR)
    if max_value <= 0:
        filled = width
    else:
        filled = min(width, max(1 if value > 0 else 0, round(width * value / max_value)))
    return color * filled + "⬛" * (width - filled)

# Пороги для прогресс-бара "🏆 Общий" - НЕ относительно лидера (как в
# _progress_bar выше), а фиксированные абсолютные достижения по количеству
# зачтённых сборов: 1-й квадрат за 10, 2-й за 50, 3-й за 100, дальше каждый
# следующий через +200 (300, 500, 700, 900, 1100).
_RATING_MILESTONES_OVERALL = [10, 50, 100, 300, 500, 700, 900, 1100]

def _progress_bar_milestones(total: int, thresholds: list, rank: int = 0, width: int = 8) -> str:
    """Как _progress_bar, но по ФИКСИРОВАННЫМ порогам количества (не
    относительно лидера/суммы) - каждый квадрат закрашивается, когда total
    достигает соответствующего порога из thresholds."""
    color = _BAR_RANK_COLORS.get(rank, _BAR_DEFAULT_COLOR)
    filled = sum(1 for t in thresholds[:width] if total >= t)
    return color * filled + "⬛" * (width - filled)

def build_rating_text_all(real_user_id: int) -> str:
    with Database() as db:
        top = db.get_badge_leaderboard(limit=15)
        my_stats = db.get_user_badge_stats(real_user_id)
        my_rank = db.get_user_badge_rank(real_user_id)
    period_note = build_rating_period_note()
    season = datetime.now().year

    def stats_line(e) -> str:
        return f"💰{e.times_donat}  💎{e.times_ruby}  🎲{e.times_guest}"

    lines = [
        f"🏆 *РЕЙТИНГ SCM PARTY · СЕЗОН {season}* 🏆",
    ]
    if period_note:
        lines.append(period_note)
    lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")

    if not top:
        lines.append("")
        lines.append("_Пока никто не набрал ни одного зачтённого участия._")
        lines.append("_Будьте первым — участвуйте в сборах!_")
    else:
        medals = ["🥇", "🥈", "🥉"]

        lines.append("")
        for i, e in enumerate(top, 1):
            total = e.times_donat + e.times_ruby + e.times_guest
            bar = _progress_bar_milestones(total, _RATING_MILESTONES_OVERALL, rank=i)
            rank_label = medals[i - 1] if i <= 3 else f"{i:>2} "
            crown = admin_badge(abs(e.user_id))
            you_mark = " 🔸 *(это вы)*" if e.user_id == real_user_id else ""
            lines.append(f"{rank_label}  {crown}*{sanitize_text(e.name)}*{you_mark}")
            lines.append(f"    {bar}  {total} сб")
            lines.append(f"    {stats_line(e)}")
            if i == 3 and len(top) > 3:
                lines.append("┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈")
            elif i < len(top):
                lines.append("")

    lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    lines.append("")
    if my_stats and my_rank:
        my_total = my_stats.times_donat + my_stats.times_ruby + my_stats.times_guest
        bar = _progress_bar_milestones(my_total, _RATING_MILESTONES_OVERALL, rank=my_rank)
        lines.append(f"📍 *ВЫ: #{my_rank}*  {sanitize_text(my_stats.name)}")
        lines.append(f"    {bar}  {my_total} сб")
        lines.append(f"    {stats_line(my_stats)}")
        if my_rank > 10 and top and len(top) >= 10:
            tenth_total = top[9].times_donat + top[9].times_ruby + top[9].times_guest
            diff = tenth_total - my_total + 1
            if diff > 0:
                lines.append(f"    🎯 До топ-10: +{diff} {_ru_plural(diff, 'сбор', 'сбора', 'сборов')}")
    else:
        lines.append("📍 *У вас пока нет зачтённых участий*")
        lines.append("    _Дождитесь настоящего завершения сбора_ 🎉")
    lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")

    return "\n".join(lines)

_RATING_ROLE_META = {
    'donat': {'title': 'РЕЙТИНГ ДОНАТЕРОВ', 'emoji': '💰', 'field': 'times_donat',
              'amount_field': 'tickets_total', 'amount_emoji': '🎫', 'amount_word': 'билет',
              'milestone_source': 'amount', 'milestones': [50, 100, 200, 700, 1200, 1700, 2200, 2700]},
    'ruby': {'title': 'РЕЙТИНГ СПОНСОРОВ', 'emoji': '💎', 'field': 'times_ruby',
             'amount_field': 'ruby_total', 'amount_emoji': '💎', 'amount_word': 'рубин',
             'milestone_source': 'amount', 'milestones': [2000, 10000, 100000, 300000, 500000, 700000, 900000, 1100000]},
    'guest': {'title': 'РЕЙТИНГ ГОСТЕЙ', 'emoji': '🎲', 'field': 'times_guest',
              'amount_field': None, 'amount_emoji': None, 'amount_word': None,
              'milestone_source': 'count', 'milestones': [10, 50, 200, 700, 1200, 1700, 2200, 2700]},
}

def build_rating_text_role(real_user_id: int, role_key: str) -> str:
    meta = _RATING_ROLE_META[role_key]
    with Database() as db:
        top = db.get_badge_leaderboard_by_role(role_key, limit=15)
        my_stats = db.get_user_badge_stats(real_user_id)
        my_rank = db.get_user_badge_rank_by_role(role_key, real_user_id)
    period_note = build_rating_period_note()

    def games_label(n: int) -> str:
        return f"🎮 {n}"

    def amount_label(e) -> str:
        if not meta['amount_field']:
            return ""
        amount = getattr(e, meta['amount_field'])
        return f"  ·  {meta['amount_emoji']} {amount}"

    def bar_value(entry):
        if meta['milestone_source'] == 'amount':
            return getattr(entry, meta['amount_field'])
        return getattr(entry, meta['field'])

    lines = [
        f"{meta['emoji']} *{meta['title']}* {meta['emoji']}",
    ]
    if period_note:
        lines.append(period_note)
    lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")

    if not top:
        lines.append("")
        lines.append("_Пока никто не набрал ни одного зачтённого участия в этой роли._")
    else:
        medals = ["🥇", "🥈", "🥉"]
        # Полоса теперь по ФИКСИРОВАННЫМ порогам (meta['milestones']) - для
        # донатеров/гостей считается по количеству участий в роли, для
        # спонсоров - по сумме потраченных рубинов (см. meta['milestone_source']),
        # у обоих вариантов не относительно лидера.
        milestones = meta['milestones']

        lines.append("")
        for i, e in enumerate(top, 1):
            n = getattr(e, meta['field'])
            bar = _progress_bar_milestones(bar_value(e), milestones, rank=i)
            rank_label = medals[i - 1] if i <= 3 else f"{i:>2} "
            crown = admin_badge(abs(e.user_id))
            you_mark = " 🔸 *(это вы)*" if e.user_id == real_user_id else ""
            lines.append(f"{rank_label}  {crown}*{sanitize_text(e.name)}*{you_mark}")
            lines.append(f"    {bar}  {games_label(n)}{amount_label(e)}")
            if i == 3 and len(top) > 3:
                lines.append("┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈")
            elif i < len(top):
                lines.append("")

    lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
    lines.append("")
    my_n = getattr(my_stats, meta['field']) if my_stats else 0
    if my_stats and my_rank and my_n > 0:
        bar = _progress_bar_milestones(bar_value(my_stats), meta['milestones'], rank=my_rank)
        lines.append(f"📍 *ВЫ: #{my_rank}*  {sanitize_text(my_stats.name)}")
        lines.append(f"    {bar}  {games_label(my_n)}{amount_label(my_stats)}")
        if top and my_rank > 10 and len(top) >= 10:
            tenth_value = bar_value(top[9])
            my_value = bar_value(my_stats)
            diff = tenth_value - my_value + 1
            if diff > 0:
                if meta['milestone_source'] == 'amount':
                    unit_word = _ru_plural(diff, meta['amount_word'], meta['amount_word'] + 'а', meta['amount_word'] + 'ов')
                else:
                    unit_word = _ru_plural(diff, 'сбор', 'сбора', 'сборов')
                lines.append(f"    🎯 До топ-10: +{diff} {unit_word}")
    else:
        lines.append("📍 *У вас пока нет зачтённых участий в этой роли*")
    lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")

    return "\n".join(lines)

async def show_badge_rating(message: Message):
    """Рейтинг/бейджи - видно всем, считаются только сборы, которые реально
    ЗАВЕРШИЛИСЬ (не отменённые досрочно). Обнуляется раз в полгода целиком.
    Вкладки снизу (reply-меню) переключают на рейтинг конкретно по донатерам/
    спонсорам/гостям (с суммарно потраченными билетами/рубинами)."""
    text = build_rating_text_all(message.from_user.id)
    await message.answer(text, reply_markup=Keyboards.rating_menu_keyboard(), parse_mode="Markdown")

@router.message(F.text == "🏆 Общий")
async def handle_rating_tab_all_btn(message: Message):
    real_user_id = message.from_user.id
    text = build_rating_text_all(real_user_id)
    sent = await message.answer(text, reply_markup=Keyboards.rating_menu_keyboard(), parse_mode="Markdown")
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

_RATING_TAB_TEXT_TO_ROLE = {"💰 Донатеры": "donat", "💎 Спонсоры": "ruby", "🎲 Гости": "guest"}

@router.message(F.text.in_(_RATING_TAB_TEXT_TO_ROLE.keys()))
async def handle_rating_tab_role_btn(message: Message):
    # БАГ, который это чинит: переключение между вкладками рейтинга
    # (Общий/Донатеры/Спонсоры/Гости) не удаляло предыдущую вкладку - при
    # частом переключении в чате копились старые версии рейтинга одна под
    # другой. Все остальные подобные вкладочные экраны в боте уже используют
    # clear_previous_tab_after для этого - здесь его просто забыли подключить.
    real_user_id = message.from_user.id
    role_key = _RATING_TAB_TEXT_TO_ROLE[message.text]
    text = build_rating_text_role(real_user_id, role_key)
    sent = await message.answer(text, reply_markup=Keyboards.rating_menu_keyboard(), parse_mode="Markdown")
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

async def show_personal_stats(message: Message):
    """Личная статистика для обычного пользователя - только его собственные данные"""
    user_id = message.from_user.id

    with Database() as db:
        participant = db.get_participant(user_id)

    if not participant:
        await message.answer(
            "📊 *ВАША СТАТИСТИКА*\n\n"
            "Вы ещё не зарегистрированы на SCM Party.\n"
            "Нажмите «🎟 УЧАСТВОВАТЬ», чтобы начать!",
            parse_mode="Markdown"
        )
        return

    role_name = get_role_name(participant.role)
    role_emoji = get_role_emoji(participant.role)

    if participant.role == ParticipantRole.PENDING:
        if participant.receipt_status == 'pending':
            status_line = "🧾 Чек на проверке у администратора"
        elif participant.receipt_status == 'rejected':
            status_line = "❌ Чек отклонён - попробуйте снова"
        else:
            status_line = "⏳ Ожидает выбора роли"
    else:
        status_line = f"{role_emoji} {role_name}"

    text = (
        "📊 *ВАША СТАТИСТИКА SCM PARTY* 📊\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📌 *Статус:* {status_line}\n"
    )

    if participant.role == ParticipantRole.DONAT:
        text += f"🎫 *Билетов:* {participant.tickets}\n"
        text += f"💵 *Сумма:* {participant.total_price}₽\n"
    elif participant.role == ParticipantRole.RUBY:
        text += f"💎 *Рубинов:* {participant.ruby_amount}\n"

    if participant.role != ParticipantRole.PENDING:
        text += f"✅ *Оплачено:* {'Да' if participant.paid else 'Нет'}\n"

    await message.answer(text, parse_mode="Markdown")

def get_active_collection_stat(db: Database, key: str) -> int:
    """Показывать сборовые счётчики только для открытого сбора.

    Автозакрытие старых сборов могло оставить в statistics деньги и
    регистрации прошлого сбора. В закрытом состоянии они не относятся к
    текущей вечеринке, даже если значение пока осталось в базе.
    """
    if db.get_setting('collection_open', '0') != '1':
        return 0
    return db.get_stat(key)


async def show_stats(message: Message, real_user_id: int = None):
    real_user_id = real_user_id or message.from_user.id
    with Database() as db:
        participants = db.get_all_participants()
        donat_count = len([p for p in participants if p.role == ParticipantRole.DONAT])
        ruby_count = len([p for p in participants if p.role == ParticipantRole.RUBY])
        guest_count = len([p for p in participants if p.role == ParticipantRole.GUEST])
        total_tickets = sum(p.tickets for p in participants)
        total_ruby = sum(p.ruby_amount for p in participants)
        total_revenue = get_active_collection_stat(db, 'total_revenue')
        total_registrations = get_active_collection_stat(db, 'total_registrations')

    guest_line = f"🎲 *Гости SCM:* {guest_count}\n" if is_admin(real_user_id) else ""

    stats_text = (
        "📊 *СТАТИСТИКА SCM PARTY* 📊\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"👥 *Всего участников SCM:* {len(participants)}\n"
        f"💰 *Донатеры SCM:* {donat_count}/{get_max_donat()}\n"
        f"💎 *Спонсоры SCM:* {ruby_count}/{get_max_ruby()}\n"
        f"{guest_line}"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        f"🎫 *Билетов SCM продано:* {total_tickets}\n"
        f"💎 *Рубинов SCM собрано:* {total_ruby}\n"
        f"💵 *Собрано SCM:* {total_revenue}₽\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        f"📈 *Всего регистраций SCM:* {total_registrations}"
    )

    sent = await message.answer(stats_text, reply_markup=InlineKeyboardMarkup(inline_keyboard=[back_to_menu_row()]), parse_mode="Markdown")
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

# ===== СПИСОК =====

@router.message(Command("list"))
@require_subscription
async def cmd_list(message: Message):
    await show_list(message)

@router.message(F.text == "📋 Список")
@require_subscription
async def handle_list_button(message: Message):
    await show_list(message)

def format_participant_line(i: int, p: set = None) -> str:
    """Строка списка вида '1. 👑 Имя (@user) ник `Nick` тег `Tag`' -
    ник/тег в кавычках-коде, чтобы Telegram давал скопировать их по тапу.
    Админам (config.ADMIN_IDS) - корона перед именем, во всех списках."""
    crown = admin_badge(abs(p.user_id))
    line = f"{i}. {crown}{sanitize_text(p.name)}"
    if p.username:
        line += f" (@{sanitize_text(p.username)})"
    if p.game_nickname:
        nick = sanitize_text(p.game_nickname.replace('`', ''))
        line += f" ник `{nick}`"
    if p.game_tag:
        tag = sanitize_text(p.game_tag.replace('`', ''))
        line += f" тег `{tag}`"
    return line

def format_pending_user_block(i: int, p: set = None) -> str:
    """Как format_participant_line, но в 2 строки вместо одной длинной -
    имя (ID кликабельный) сверху, ник+тег снизу - удобнее читать список
    "Пользователи бота" (те, кто ещё не выбрал роль)."""
    crown = admin_badge(abs(p.user_id))
    lines = [f"{i}. {crown}{sanitize_text(p.name)} (`{abs(p.user_id)}`)"]
    nick_tag_bits = []
    if p.game_nickname:
        nick_tag_bits.append(f"Ник: `{sanitize_for_code_span(p.game_nickname)}`")
    if p.game_tag:
        nick_tag_bits.append(f"Тег: `{sanitize_for_code_span(p.game_tag)}`")
    if nick_tag_bits:
        lines.append("   " + " ".join(nick_tag_bits))
    return "\n".join(lines)

async def show_list(message: Message):
    real_user_id = message.from_user.id
    with Database() as db:
        participants = db.get_all_participants()

        if not participants:
            sent = await message.answer(
                "📋 *Список участников SCM Party*\n\n"
                "Пока нет зарегистрированных участников\n"
                "Будьте первым на SCM Party! 🎉",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[back_to_menu_row()]),
                parse_mode="Markdown"
            )
            await clear_previous_tab_after(message, real_user_id, sent.message_id)
            return

        donat = [p for p in participants if p.role == ParticipantRole.DONAT]
        ruby = [p for p in participants if p.role == ParticipantRole.RUBY]
        guests = [p for p in participants if p.role == ParticipantRole.GUEST]
        # БАГ, который это чинит: раньше admin_badge() внутри каждого вызова

        text = "📋 *СПИСОК УЧАСТНИКОВ SCM PARTY* 📋\n"
        text += "━━━━━━━━━━━━━━━━━━━━━━\n\n"

        if donat:
            text += "💰 *Донатеры:*\n"
            for i, p in enumerate(donat, 1):
                text += format_participant_line(i, p)
                text += f" — 🎫 {p.tickets}\n"

        if ruby:
            if donat:
                text += "\n"
            text += "💎 *Спонсоры:*\n"
            for i, p in enumerate(ruby, 1):
                text += format_participant_line(i, p)
                text += f" — 💎 {p.ruby_amount}\n"

        if guests and is_admin(message.from_user.id):
            if donat or ruby:
                text += "\n"
            text += "🎲 *Гости:*\n"
            for i, p in enumerate(guests, 1):
                text += format_participant_line(i, p)
                text += "\n"

        text += "\n━━━━━━━━━━━━━━━━━━━━━━\n"
        text += f"🎯 *Всего: {len(donat) + len(ruby) + (len(guests) if is_admin(message.from_user.id) else 0)} участников*"

        sent_ids = await send_long_text(message, text, reply_markup=InlineKeyboardMarkup(inline_keyboard=[back_to_menu_row()]))
        await clear_previous_tab_after(message, real_user_id, sent_ids)

async def send_long_text(message: Message, text: str, chunk_size: int = 3500, reply_markup=None) -> list:
    """Отправляет текст одним сообщением, если он умещается, иначе режет на несколько -
    Telegram отклоняет сообщения длиннее 4096 символов, а раньше при превышении лимита
    (много участников) сообщение просто не уходило и человек видел только начало списка.
    reply_markup (если передан) прикрепляется только к ПОСЛЕДНЕМУ куску.
    Возвращает id всех отправленных сообщений (для последующей чистки при переключении вкладок)."""
    if len(text) <= chunk_size:
        sent = await message.answer(text, parse_mode="Markdown", reply_markup=reply_markup)
        return [sent.message_id]

    lines = text.split('\n')
    chunk = ""
    sent_ids = []
    for line in lines:
        if len(chunk) + len(line) + 1 > chunk_size:
            sent = await message.answer(chunk, parse_mode="Markdown")
            sent_ids.append(sent.message_id)
            chunk = ""
        chunk += line + "\n"
    if chunk.strip():
        sent = await message.answer(chunk, parse_mode="Markdown", reply_markup=reply_markup)
        sent_ids.append(sent.message_id)
    return sent_ids

# ===== ГОСТИ =====

@router.message(Command("guests"))
@require_subscription
async def cmd_guests(message: Message):
    await show_guest_randomizer_entry(message)

@router.message(F.text == "🎲 Гости")
@require_subscription
async def handle_guests_button(message: Message):
    await show_guest_randomizer_entry(message)

async def show_guest_randomizer_entry(message: Message):
    """Точка входа в рандомайзер гостей из /guests и кнопки '🎲 Гости'.
    ВАЖНО: раньше здесь был отдельный, независимый рандомайзер, который выбирал
    гостей среди уже подтверждённых донатеров/спонсоров (перезаписывая им роль!)
    и не проверял лимит мест для гостей. Теперь оба входа (эта команда и кнопка
    в админ-панели) ведут в один и тот же безопасный флоу: кандидаты - только
    PENDING И явно нажавшие "🎲 Хочу быть гостем" (is_guest=True) - не вообще
    все, кто просто ещё не выбрал роль, лимит проверяется, а перед назначением
    всегда показывается превью с возможностью перебросить или отменить."""
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Эта функция доступна только администраторам")
        return

    with Database() as db:
        participants = db.get_all_participants()
        available_count = len([p for p in participants if p.role == ParticipantRole.PENDING and p.is_guest])
        current_guest_count = len([p for p in participants if p.role == ParticipantRole.GUEST])

    max_guest = get_max_guest()
    free_slots = max_guest - current_guest_count

    if free_slots <= 0:
        await message.answer(
            f"❌ *Лимит гостей уже заполнен*\n\n"
            f"Гостей: {current_guest_count}/{max_guest}\n"
            "Увеличьте лимит в «Настройки вечеринок → Пороги и лимиты», чтобы добавить ещё",
            parse_mode="Markdown"
        )
        return

    if available_count < 1:
        await message.answer(
            "❌ *Нет кандидатов для выбора в гости*\n\n"
            "Кандидаты - это участники, которые уже написали боту, но ещё не выбрали роль.",
            parse_mode="Markdown"
        )
        return

    text = (
        "🎲 *РАНДОМАЙЗЕР ГОСТЕЙ SCM PARTY* 🎲\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"👤 Кандидатов: {available_count}\n"
        f"🎟 Свободно мест для гостей: {free_slots}/{max_guest}\n\n"
        "Сколько гостей выбрать?\n"
        "_Сначала покажу превью - сможете отменить, прежде чем гости будут назначены и уведомлены._"
    )
    await message.answer(
        text,
        reply_markup=Keyboards.admin_guest_roll_count(free_slots, available_count),
        parse_mode="Markdown"
    )

@router.message(Command("winner"))
@require_subscription
async def cmd_winner(message: Message):
    await show_winner(message)

@router.message(F.text == "🏆 Победитель")
@require_subscription
async def handle_winner_button(message: Message):
    await show_winner(message)

async def show_winner(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Эта функция доступна только администраторам")
        return

    with Database() as db:
        active = db.get_participants_by_role(ParticipantRole.GUEST)

        if not active:
            await message.answer(
                "❌ *Нет гостей SCM*\n\n"
                "Нельзя выбрать победителя SCM Party без гостей!",
                parse_mode="Markdown"
            )
            return

        winner = random.choice(active)

        text = (
            "🏆 *ПОБЕДИТЕЛЬ SCM PARTY!* 🏆\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"🎉 *{sanitize_text(winner.name)}*"
        )
        if winner.username:
            text += f" (@{sanitize_text(winner.username)})"
        text += "\n\n"

        if winner.role == ParticipantRole.DONAT:
            text += f"🎫 {winner.tickets} билетов SCM"
        elif winner.role == ParticipantRole.RUBY:
            text += f"💎 {winner.ruby_amount} рубинов SCM"
        else:
            text += f"🎲 Гость SCM Party"

        text += "\n\n━━━━━━━━━━━━━━━━━━━━━━\n"
        text += "🔥 *ПОЗДРАВЛЯЕМ ПОБЕДИТЕЛЯ SCM PARTY!* 🎉"

        await message.answer(text, parse_mode="Markdown")

# ===== ПОДДЕРЖКА =====

@router.message(Command("info"))
@router.message(Command("support"))
async def cmd_info(message: Message):
    await show_support_info(message)

@router.message(F.text == "🆘 Поддержка")
async def handle_support_info_button(message: Message):
    await show_support_info(message)

async def show_support_info(message: Message):
    real_user_id = message.from_user.id
    text = (
        "🆘 *ПОДДЕРЖКА*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "💬 [Связь с админом](https://t.me/Scm_maria)\n\n"
        "✉️ [Связь с создателем бота](https://t.me/Ivan_Amen)\n\n"
        "⚠️ *По пустякам не писать* — только то, что реально связано с "
        "проблемами и багами."
    )

    sent = await message.answer(
        text, reply_markup=Keyboards.support_menu_keyboard(),
        parse_mode="Markdown", disable_web_page_preview=True
    )
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

# ===== ОПЛАТА =====

@router.message(Command("payment"))
async def cmd_payment(message: Message):
    await show_payment(message)

@router.message(F.text == "💰 Оплата")
async def handle_payment_button(message: Message):
    await show_payment(message)

async def show_payment(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Эта функция доступна только администраторам")
        return

    pay_info = get_active_payment_info()
    text = (
        "💰 *ИНФОРМАЦИЯ ОБ ОПЛАТЕ SCM PARTY* 💰\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"💳 *Способ:* {pay_info['method_name']}\n"
        f"📝 *Реквизиты:* {pay_info['details']}\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "⚠️ *Важно:*\n"
        "• После оплаты обязательно отправьте фото чека\n"
        "• При возникновении вопросов обратитесь к администратору"
    )

    await message.answer(text, parse_mode="Markdown")

# ===== ПОМОЩЬ =====

@router.message(Command("help"))
async def cmd_help(message: Message):
    await show_help(message)

@router.message(F.text == "ℹ️ Помощь")
async def handle_help_button(message: Message):
    await show_help(message)

def build_help_menu_text(is_admin_user: bool) -> str:
    """Короткий указатель по актуальным разделам справки."""
    text = """📖 *ПОМОЩЬ ПО SCM PARTY*
━━━━━━━━━━━━━━━━━━━━━━

Здесь описаны действующие функции бота и порядок участия в сборах.

👤 *Раздел участника* — регистрация на сбор, роли, оплата и чеки, профиль, история, список, рейтинг.

📌 *Полезные возможности* — смена ника и тега, гости, баллы, отметки и мини-приложение.
"""
    if is_admin_user:
        text += "\n⚙️ *Раздел администратора* — создание и управление сборами, чеки, гости, розыгрыши и настройки.\n"
    text += "\n❓ Возникла проблема? Выберите 🆘 *Поддержка* в главном меню."
    return text

async def show_help(message: Message):
    # БАГ, который это чинит: раньше разделы были инлайн-кнопками (зелёные,
    # прилипают прямо под сообщением) вместо reply-клавиатуры снизу, как
    # везде в остальном боте - выглядело чужеродно и перекрывало обычную
    # панель вместо того, чтобы стать её частью. Теперь reply, как и все
    # остальные подобные экраны (см. "🆘 Поддержка" для образца).
    real_user_id = message.from_user.id
    is_admin_user = is_admin(message.from_user.id)

    sent = await message.answer(
        build_help_menu_text(is_admin_user),
        reply_markup=Keyboards.help_menu_reply(is_admin_user),
        parse_mode="Markdown"
    )
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

@router.message(F.text == "🔙 К разделам помощи")
async def handle_help_back_to_menu(message: Message):
    await show_help(message)

@router.message(F.text == "👤 Раздел участника")
async def handle_help_section_user(message: Message):
    text = """👤 *ПОМОЩЬ: УЧАСТНИК*
━━━━━━━━━━━━━━━━━━━━━━

*🎟 Как записаться на SCM Party*
1. Дождитесь, пока администратор откроет сбор.
2. Нажмите *🎟 УЧАСТВОВАТЬ*. Если ник и тег ещё не зарегистрированы, бот подскажет, что нужно сделать в теме «Ники и теги».
3. Выберите доступную роль:
• 💰 *Донатер* — приобретаете билеты за деньги.
• 💎 *Спонсор* — участвуете за алмазы/рубины SCM.
• 🎲 *Хочу быть гостем* — заявляете о желании участвовать в выборе гостей; само нажатие не гарантирует место.
• 🎖 *Гость без очереди* — только когда эта возможность доступна по условиям сбора и хватает баллов.
4. Следуйте подсказкам по оплате. Для донатера бот покажет реквизиты, для спонсора — нужное количество алмазов/рубинов.
5. Пришлите фото чека или скриншот подтверждения. Участие подтверждается после проверки администратором.

Если чек уже проверяется, повторно отправлять его не нужно.

*👤 Профиль*
Ваш ник, тег, текущая роль, статус оплаты и сведения об участии. Здесь доступны история, докупка при наличии такой возможности, отмена участия и *второй игровой профиль* (другой ник и тег в том же Telegram-аккаунте). Переключайте профиль соответствующими кнопками.

*📋 Список*
Участники текущего сбора по ролям.

*📊 Статистика*
Ваши показатели; у администраторов доступна расширенная статистика.

*🏆 Рейтинг*
Общий рейтинг и рейтинги по ролям.

*🎁 Розыгрыши*
Условия активного розыгрыша, участие и отправка чека. Если розыгрыша нет, бот об этом сообщит.

*🆘 Поддержка*
Напишите администратору или разработчику, если возник вопрос или ошибка.

*💡 Команды*
/start — главное меню
/profile — профиль
/list — список
/stats — статистика
/info — информация о вечеринке
/help — помощь\n/delete_me — удалить собственную регистрацию"""
    sent = await message.answer(format_help_text_html(text), reply_markup=Keyboards.help_back_reply(), parse_mode="HTML")
    await clear_previous_tab_after(message, message.from_user.id, sent.message_id)

@router.message(F.text.in_({"📌 Полезные возможности", "🆕 Что нового"}))
async def handle_help_section_features(message: Message):
    """Справка по действующим возможностям. Старую кнопку «Что нового» также принимаем."""
    text = """📌 *ПОЛЕЗНЫЕ ВОЗМОЖНОСТИ SCM PARTY*
━━━━━━━━━━━━━━━━━━━━━━

*✏️ Смена ника и тега*
Используйте команды в личном чате с ботом:
/nickname НовыйНик
/tag НовыйТег
Если ник и тег привязаны к теме группы, бот обновит запись.\nДля удаления своей регистрации (оба профиля и ник/тег) используйте /delete\\_me с подтверждением.

*🎲 Гости*
Нажмите «🎲 Хочу быть гостем» при выборе роли. Гостей выбирает администратор или рандомайзер. «🎖 Гость без очереди» доступен при выполнении условий по баллам и наличии гостевых мест.

*⭐️ Баллы системы «Е»*
Бот учитывает баллы участников. Текущий баланс можно посмотреть в профиле. Правила начисления и обмена зависят от настроек сообщества.

*☀️ Отметка «Я здесь»*
Если администратор включил проверку активности, нажимайте «☀️ Я здесь» в сообщении группы.

*📋 История участия*
Откройте «👤 Профиль» → «📋 История участия». Записи можно листать по страницам.

*🪙 SCM Clicker*
Если мини-приложение подключено, оно открывается через значок меню Telegram у поля ввода, а не отдельной кнопкой в списке команд.

*🔔 Уведомления*
При запуске сбора и обработке заявки сообщения приходят в личный чат с ботом. Проверьте, что он не заглушён в Telegram.

Чтобы вернуться, нажмите «🔙 К разделам помощи»."""
    sent = await message.answer(format_help_text_html(text), reply_markup=Keyboards.help_back_reply(), parse_mode="HTML")
    await clear_previous_tab_after(message, message.from_user.id, sent.message_id)

@router.message(F.text == "⚙️ Раздел администратора")
async def handle_help_section_admin(message: Message):
    # Проверка прав должна срабатывать, даже если отправить название раздела вручную.
    if not is_admin(message.from_user.id):
        return

    text = """⚙️ *ПОМОЩЬ: АДМИНИСТРАТОР*
━━━━━━━━━━━━━━━━━━━━━━

Откройте *⚙️ Панель администратора* из главного меню.

*🤖 Авторежим*
Пошаговая настройка нового сбора: время, условия участия, реквизиты, лимиты и анонс. После подтверждения сбор публикуется.

*🕹 Ручной сбор*
Запуск только для донатеров, только для спонсоров либо для обеих ролей одновременно.

*🧪 Тестовый сбор*
Проверка записи без реальной оплаты. В разделе есть кнопки проверки, перевода в реальный сбор и завершения теста.

*🎛 Управление SCM вечеринок*
Настройка оплаты и дополнительных пакетов, текста анонса, рассылок и других параметров сборов. В подразделе «➕ Система +» — работа с баллами.

*👥 Управление Учас/Гос*
Создание и добавление участников, просмотр пользователей, удаление из текущего сбора, управление гостями и рандомайзером, проверка неподтверждённых чеков, активность пользователей.

*🎁 Розыгрыш*
Создание розыгрыша, список участников, чеки, ручное добавление/удаление и завершение.

*🎮 Пригласить в игру*
Выбор участников и отправка приглашений.

*📊 Статистика SCM*
Общие показатели участников и сбора.

*📋 Финальный список*
Просмотр подтверждённых участников, компактный список и экспорт в JSON/Excel.

*✅ Завершить/закрыть сбор*
• 🎯 *Завершить* — вечеринка состоялась: участие заносится в историю и рейтинг.
• ⏸ *Закрыть* — сбор отменён: участие не засчитывается.

*👑 Супер админ панель*
Доступна при наличии соответствующих прав: резервные копии, импорт/экспорт, привязка группы, рассылка обновлений, управление администраторами и другие служебные операции.

*💡 Команды*
/admin — админ-панель
/invite — приглашения
/finallist — финальный список

Если функция не видна, проверьте права доступа и состояние сбора. По техническим вопросам используйте 🆘 *Поддержка*."""
    sent = await message.answer(format_help_text_html(text), reply_markup=Keyboards.help_back_reply(), parse_mode="HTML")
    await clear_previous_tab_after(message, message.from_user.id, sent.message_id)

# ===== АДМИН ПАНЕЛЬ =====

@router.message(Command("admin"))
async def cmd_admin(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer(
            "⛔ *Доступ запрещен*\n\n"
            "Эта команда доступна только администраторам SCM Party.",
            parse_mode="Markdown"
        )
        logger.warning(f"⚠️ Несанкционированный доступ к /admin от {message.from_user.id}")
        return

    await show_admin_panel(message)

@router.message(F.text == "⚙️ Панель администратора")
async def handle_admin_button(message: Message):
    await cmd_admin(message)

def build_admin_panel_view() -> str:
    """Собирает текст КОРНЕВОГО экрана админ-панели (статистика). Кнопки
    раздела теперь reply-меню снизу (Keyboards.admin_root_keyboard), а не
    инлайн под этим сообщением - навигация по разделам идёт через них."""
    with Database() as db:
        participants = db.get_all_participants()
        total_revenue = get_active_collection_stat(db, 'total_revenue')
        guest_count = len([p for p in participants if p.role == ParticipantRole.GUEST])
        donat_count = len([p for p in participants if p.role == ParticipantRole.DONAT])
        ruby_count = len([p for p in participants if p.role == ParticipantRole.RUBY])

        party_count = get_party_count()
        min_tickets = get_min_tickets_effective()
        min_ruby = get_min_ruby_effective()
        collection_open = db.get_setting('collection_open', '0') == '1'
        party_time = db.get_setting('party_time', '')

        collection_status = "🚀 Открыт" if collection_open else "⏸ Закрыт"
        created_by_name = db.get_setting('collection_created_by_name', '') if collection_open else ''

        # БАГ, который это чинит: если админ (через Авторежим или Ручной сбор)
        # выставил лимит донатеров = 0 (то есть сбор фактически "только
        # спонсоры") - в самой панели это никак не было видно, только по
        # косвенным цифрам "0/0" рядом с донатерами. Модератор, зашедший
        # позже, легко мог не заметить и решить, что донатеры просто ещё не
        # набрались, а не что их в этом сборе вообще нет.
        max_donat_now = get_max_donat()
        max_ruby_now = get_max_ruby()
        if max_donat_now > 0 and max_ruby_now > 0:
            collection_type = "Донатеры и Спонсоры"
        elif max_donat_now > 0:
            collection_type = "Только Донатеры"
        elif max_ruby_now > 0:
            collection_type = "Только Спонсоры"
        else:
            collection_type = "Не настроен"

        text = (
            "⚙️ *ПАНЕЛЬ АДМИНИСТРАТОРА SCM PARTY* ⚙️\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"👥 *Участников SCM:* {len(participants)}\n"
            f"💰 *Донатеров SCM:* {donat_count}/{get_max_donat()}\n"
            f"💎 *Спонсоров SCM:* {ruby_count}/{get_max_ruby()}\n"
            f"🎲 *Гостей SCM:* {guest_count}\n"
            f"💵 *Собрано SCM:* {total_revenue}₽\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"🕺 *Вечеринок:* {party_count}\n"
            f"🎫 *Мин. билетов:* {min_tickets}\n"
            f"💎 *Мин. рубинов:* {min_ruby}\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            f"📌 *Сбор:* {collection_status}\n"
            f"🗂 *Вид сбора:* {collection_type}\n"
        )
        if party_time:
            text += f"🕐 *Время SCM Party:* {party_time}\n"
        if created_by_name:
            # Кто именно открыл ЭТОТ сбор (Авторежим/Ручной сбор) - видно
            # ТОЛЬКО тут, в админ-панели, участникам нигде не показывается.
            text += f"👤 *Создал сбор:* {sanitize_text(created_by_name)}\n"
        text += "━━━━━━━━━━━━━━━━━━━━━━\n\n👇 *Выберите раздел кнопками снизу:*"

    return text

def _admin_warning_seen(user_id: int) -> bool:
    with Database() as db:
        seen_str = db.get_setting('admin_warning_seen_ids', '')
    seen_ids = {x.strip() for x in seen_str.split(',') if x.strip()}
    return str(user_id) in seen_ids

def _mark_admin_warning_seen(user_id: int):
    with Database() as db:
        seen_str = db.get_setting('admin_warning_seen_ids', '')
        seen_ids = {x.strip() for x in seen_str.split(',') if x.strip()}
        seen_ids.add(str(user_id))
        db.set_setting('admin_warning_seen_ids', ','.join(seen_ids))

ADMIN_WARNING_TEXT = (
    "⚠️ *ВАЖНО - ПРАВИЛА ДЛЯ АДМИНИСТРАТОРОВ SCM PARTY* ⚠️\n"
    "━━━━━━━━━━━━━━━━━━━━━━\n\n"
    "Вы назначены администратором бота. Прежде чем пользоваться панелью - "
    "несколько строгих правил, без исключений:\n\n"
    "🚫 Запрещено фотографировать/скриншотить экран админ-панели и куда-либо "
    "их отправлять\n"
    "🚫 Запрещено снимать видео/скринкасты работы с админ-панелью\n"
    "🚫 Запрещено пересылать, публиковать или любым другим способом "
    "распространять данные, которые видно через панель (списки участников, "
    "реквизиты, статистику, личные данные и т.д.)\n\n"
    "❗️ Любое распространение информации из админ-панели = бан и снятие с "
    "администраторов без разбирательств.\n\n"
    "Нажимая кнопку ниже, вы подтверждаете, что ознакомлены с правилами."
)

async def show_admin_panel(message: Message):
    """Точка входа В админ-панель ИЗ обычного сообщения (/admin, кнопка
    "⚙️ Панель администратора") - шлёт статистику и сразу переключает нижнее
    reply-меню на корневые кнопки разделов админки (admin_root_keyboard).
    Полное пользовательское меню при этом скрывается - возврат на него той же
    кнопкой "🔙 Главное меню" (общий обработчик, реагирует на текст вне
    зависимости от того, откуда в него зашли).

    Для НЕ супер-админов (добавленных через "➕ Добавить администратора") при
    самом первом входе в панель сначала показывается предупреждение о
    конфиденциальности (ADMIN_WARNING_TEXT) - дальше в саму панель пускает
    только после подтверждения (admin_warning_ack). Супер-админы из .env
    предупреждение никогда не видят.

    БАГ, который это чинит: раньше здесь (и в "🔙 Назад к панели", и в 4
    корневых разделах ниже) не было clear_previous_tab_after - трекинг
    предыдущего сообщения экрана добавляли только для ветки "Активность",
    остальная админка молча копила старые экраны в чате: удалялось только
    собственное сообщение админа (нажатие кнопки), а предыдущий ТЕКСТ бота
    оставался висеть."""
    real_user_id = message.from_user.id
    if not is_super_admin(real_user_id) and not _admin_warning_seen(real_user_id):
        await message.answer(
            ADMIN_WARNING_TEXT,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="✅ Понял, продолжить", callback_data="admin_warning_ack")]
            ]),
            parse_mode="Markdown"
        )
        return
    text = build_admin_panel_view()
    with Database() as db:
        collection_already_open = db.get_setting('collection_open', '0') == '1'
    sent = await send_message_with_background(message, text, parse_mode="Markdown", reply_markup=Keyboards.admin_root_keyboard(is_super_admin(real_user_id), show_collection_start=True))
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

@router.callback_query(F.data == "admin_warning_ack")
async def admin_warning_ack(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    _mark_admin_warning_seen(callback.from_user.id)
    try:
        await callback.message.delete()
    except Exception:
        pass
    # Инлайн-сообщение отправлено самим ботом. Подставляем проверенного
    # администратора из callback, как в выборе сбора №1/№2.
    admin_message = callback.message.model_copy(update={"from_user": callback.from_user})
    await show_admin_panel(admin_message)
    await callback.answer()

# ===== АДМИН ОБРАБОТЧИКИ =====

@router.callback_query(F.data == "admin_main")
async def admin_main_menu(callback: CallbackQuery):
    """Некоторые ГЛУБОКИЕ инлайн-экраны (внутри многошаговых мастеров/подтверждений,
    где инлайн остаётся, т.к. там нужны конкретные ID) всё ещё ссылаются на
    "admin_main" как на способ вернуться к статистике корня - редактирует
    текущее сообщение на месте, без инлайн-клавиатуры (она больше не нужна,
    т.к. навигация - через reply-кнопки снизу, уже активные)."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    text = build_admin_panel_view()
    await send_callback_with_background(callback, text, reply_markup=None, parse_mode="Markdown")

    await callback.answer()

@router.callback_query(F.data == "admin_manage_scm")
async def admin_manage_scm(callback: CallbackQuery):
    """Целевая точка "Назад"/"Отмена" у нескольких более глубоких инлайн-
    экранов (настройка оплаты, докупка пакетов, редактирование анонса,
    рассылка, пороги и т.д.).

    БАГ, который это чинит: раньше здесь редактировалось сообщение на инлайн-
    версию этого же меню (Keyboards.admin_manage_scm(), с кнопками прямо под
    текстом) - в чате одновременно оказывались ДВА одинаковых на вид меню:
    это инлайн-сообщение сверху И reply-клавиатура снизу у поля ввода (с
    немного другим текстом кнопок и БЕЗ "Настроить пороги", которую из
    reply-версии убрали раньше) - выглядело как дублирующаяся, рассинхронная
    навигация. Теперь просто убираем инлайн-клавиатуру у старого сообщения
    и отправляем СВЕЖИМ сообщением ту же reply-версию, что и обычный вход в
    раздел (с удалением предыдущего экрана вкладки, как везде)."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await _render_back_manage_scm(callback.message, callback.from_user.id)
    await callback.answer()

# ===== АДАПТЕР: ОТКРЫТИЕ CALLBACK-ЭКРАНОВ АДМИНКИ ИЗ REPLY-КНОПОК =====
# Многие экраны админ-панели по-прежнему написаны как callback_query-хендлеры
# (правят предыдущее inline-сообщение на месте) - это нормально и не должно
# меняться там, где дальше внутри экрана нужны конкретные ID записей (бэкапы,
# участники, страницы списков) - reply-кнопки физически не могут нести такой
# ID, только статичный текст. Чтобы не дублировать код каждого такого экрана
# заново под reply-кнопки, ниже - маленький адаптер: шлёт временное сообщение
# ("заглушку", тем же send_message_with_background, что и обычные экраны - если
# включён фон, заглушка сразу фото, чтобы её можно было штатно отредактировать
# через edit_media), а затем вызывает ОРИГИНАЛЬНЫЙ callback-обработчик экрана,
# подставляя вместо настоящего CallbackQuery объект, у которого .message
# указывает на эту заглушку. Обработчик просто редактирует её на месте, как
# редактировал бы настоящее inline-сообщение - вся дальнейшая вложенная
# навигация (списки, подтверждения, ID записей) переиспользуется без единой
# правки исходного кода экрана.
class _FakeCallbackFromMessage:
    def __init__(self, message: Message, placeholder: Message):
        self.message = placeholder
        self.from_user = message.from_user
        self.bot = message.bot
        self.data = None

    async def answer(self, *args, **kwargs):
        pass  # у reply-кнопки нет "тоста" callback.answer() - тихо игнорируем

async def _admin_open_via_message(message: Message, target_handler, state: FSMContext = None):
    placeholder = await send_message_with_background(message, "⏳", parse_mode=None)
    fake_callback = _FakeCallbackFromMessage(message, placeholder)
    if state is not None:
        await target_handler(fake_callback, state)
    else:
        await target_handler(fake_callback)

@router.message(F.text == "🔙 Назад к панели")
async def handle_admin_back_to_panel(message: Message):
    if not is_admin(message.from_user.id):
        return
    real_user_id = message.from_user.id
    text = build_admin_panel_view()
    with Database() as db:
        collection_already_open = db.get_setting('collection_open', '0') == '1'
    sent = await send_message_with_background(message, text, parse_mode="Markdown", reply_markup=Keyboards.admin_root_keyboard(is_super_admin(real_user_id), show_collection_start=True))
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

# ----- КОРЕНЬ АДМИНКИ: 9 ПУНКТОВ REPLY-КЛАВИАТУРЫ -----

def collection_two_roster_text(db, *, guests_only: bool = False, include_pending: bool = False) -> str:
    """Produce a collection-2-only roster; unpaid entries never reach the final list."""
    rows = []
    for entry in db.get_collection_entries(2):
        if guests_only and (not entry.is_guest or entry.approved_at is not None or entry.receipt_status == "rejected"):
            continue
        if not include_pending and not guests_only and not (
                (entry.is_guest and entry.approved_at) or
                (not entry.is_guest and entry.receipt_status == "approved")):
            continue
        person = db.get_participant(entry.user_id)
        label = (getattr(entry, "game_nickname", "") or (person.game_nickname if person else "") or
                 getattr(entry, "display_name", "") or (person.name if person else "") or str(entry.user_id))
        label = re.sub(r"[\r\n\t]+", " ", str(label)).strip()[:80]
        role_label = {"donat": "🎟 Дилер", "ruby": "💎 Спонсор", "guest": "🎲 Гость"}.get(entry.role, entry.role)
        count_label = (f" · {entry.tickets} бил." if entry.role == "donat"
                       else f" · {entry.ruby_amount} алм." if entry.role == "ruby" else "")
        pending_label = (
            (" · гость подтверждён" if entry.approved_at else
             " · гость отклонён" if entry.receipt_status == "rejected" else
             " · кандидат в гости") if entry.is_guest else
            f" · чек: {entry.receipt_status}" if include_pending else ""
        )
        rows.append(f"{len(rows) + 1}. {label} — {role_label}{count_label}{pending_label}")
    title = ("🔵 КАНДИДАТЫ В ГОСТИ — СБОР №2" if guests_only else
             "🔵 ВСЕ ЗАЯВКИ СБОРА №2" if include_pending else "🔵 ФИНАЛЬНЫЙ СПИСОК СБОРА №2")
    description = ("В финальный список включены только гости и участники с подтверждённым чеком.\n"
                   if not guests_only and not include_pending else "")
    result = title + "\n\n" + description + ("\n".join(rows) if rows else "Список пока пуст.")
    return result


def collection_slot_picker(action: str) -> InlineKeyboardMarkup:
    """Choose a collection; only supported slot-2 admin actions are enabled."""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🟢 Сбор №1 — основной", callback_data=f"collection_slot:{action}:1")],
        [InlineKeyboardButton(text="🔵 Сбор №2 — дополнительный", callback_data=f"collection_slot:{action}:2")],
    ])


async def prompt_collection_slot(message: Message, action: str):
    second_chat, second_topic = get_collection_two_topic()
    second_status = (f"Привязан: {second_chat}/{second_topic}"
                     if second_chat and second_topic else "Топик пока не привязан")
    with Database() as db:
        two = db.get_collection_summary(2)
    await message.answer(
        "📂 ВЫБЕРИТЕ СБОР\n\n"
        "🟢 №1 — основная система, собственные участники и чеки.\n"
        f"🔵 №2 — {second_status}; статус: {two['status']}.\n\n"
        "Сбор №2 имеет независимые заявки, отдельные чеки, тарифы, топик "
        "и управление запуском/закрытием.",
        reply_markup=collection_slot_picker(action), parse_mode=None,
    )


@router.callback_query(F.data.startswith("collection_slot:"))
async def handle_collection_slot_choice(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    try:
        _, action, slot_str = callback.data.split(":")
        slot = int(slot_str)
    except (ValueError, AttributeError):
        await callback.answer("Некорректный выбор", show_alert=True)
        return
    if action not in ("auto", "manual", "test", "final", "guests", "complete", "close", "invite") or slot not in (1, 2):
        await callback.answer("Некорректный выбор", show_alert=True)
        return
    if action == "invite":
        if callback.message.chat.type != "private":
            await callback.answer("Откройте личный чат с ботом.", show_alert=True)
            return
        if slot == 2:
            if not is_super_admin(callback.from_user.id):
                await callback.answer("Приглашения второго сбора отправляет супер-администратор.", show_alert=True)
                return
            with Database() as db:
                current = db.get_collection_slot(2)
            if current is None or current.status != "open":
                await callback.answer("Сбор №2 не открыт.", show_alert=True)
                return
        await state.clear()
        await state.update_data(invite_collection_slot=slot)
        await render_invite_collector_list(callback, 0)
        await callback.answer()
        return
    if slot == 2:
        if action in ("auto", "manual", "test"):
            if not is_super_admin(callback.from_user.id) or callback.message.chat.type != "private":
                await callback.answer("Сбор №2 настраивается супер-администратором в личном чате.", show_alert=True)
                return
            with Database() as db:
                current = db.get_collection_slot(2)
            if current is None or not current.chat_id or not current.topic_id:
                await callback.answer("Сначала привяжите топик сбора №2.", show_alert=True)
                return
            if current.status == "open":
                if action == "test" and current.mode == "test":
                    await callback.message.answer(
                        "🧪 Тестовый сбор №2 уже открыт. Выберите действие:",
                        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                            [InlineKeyboardButton(text="✅ Перевести в реальный сбор",
                                                  callback_data="scm2_test_convert")],
                            [InlineKeyboardButton(text="❌ Завершить тестовый сбор",
                                                  callback_data="scm2_status:closed")],
                        ]),
                    )
                    await callback.answer()
                    return
                await callback.answer("Сбор №2 уже открыт. Сначала завершите текущий раунд.", show_alert=True)
                return
            if current.status in ("closed", "finished"):
                await callback.message.answer(
                    "🔵 Подготовить новый раунд сбора №2? Предыдущие заявки, "
                    "чеки и настройки будут сохранены в резервной копии и архиве. "
                    "Сбор №1 не изменится.",
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                        InlineKeyboardButton(
                            text="✅ Создать новый раунд",
                            callback_data=f"scm2_begin_new:{action}",
                        ),
                        InlineKeyboardButton(text="❌ Отмена", callback_data="admin_main"),
                    ]]),
                )
                await callback.answer()
                return
        if action in ("final", "guests"):
            with Database() as db:
                roster = collection_two_roster_text(db, guests_only=(action == "guests"))
            for page in split_roster_message(roster):
                await callback.message.answer(page, parse_mode=None)
            await callback.answer()
            return
        if action == "auto":
            if not is_super_admin(callback.from_user.id):
                await callback.answer("Сбор №2 настраивается супер-администратором.", show_alert=True)
                return
            await admin_auto_mode_start(callback, state, collection_slot=2)
            return
        if action == "manual":
            if not is_super_admin(callback.from_user.id):
                await callback.answer("Сбор №2 настраивается супер-администратором.", show_alert=True)
                return
            await callback.message.answer(
                "🔵 РУЧНОЙ СБОР №2\n\nВыберите роли, затем настройте анонс и остальные параметры:",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="🎫 Только дилеры", callback_data="scm2_manual_roles:donat")],
                    [InlineKeyboardButton(text="💎 Только спонсоры", callback_data="scm2_manual_roles:ruby")],
                    [InlineKeyboardButton(text="🎫💎 Дилеры и спонсоры", callback_data="scm2_manual_roles:both")],
                ]),
            )
            await callback.answer()
            return
        if action in ("complete", "close"):
            if not is_super_admin(callback.from_user.id):
                await callback.answer("Сбор №2 может завершать только супер-администратор.", show_alert=True)
                return
            with Database() as db:
                second = db.get_collection_slot(2)
            if second is None or second.status != "open":
                await callback.answer("Сбор №2 сейчас не открыт.", show_alert=True)
                return
            target = "finished" if action == "complete" else "closed"
            await callback.message.answer(
                ("🎯 Завершить сбор №2? Будет опубликован финальный список подтверждённых участников."
                 if action == "complete" else
                 "⏸ Закрыть сбор №2? Приём заявок остановится. Возможные возвраты выполняются вручную."),
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="✅ Подтвердить", callback_data=f"scm2_confirm:{target}"),
                    InlineKeyboardButton(text="❌ Отмена", callback_data="collection_two_status_menu"),
                ]]),
            )
            await callback.answer()
            return
        if action == "test":
            if not is_super_admin(callback.from_user.id):
                await callback.answer("Сбор №2 настраивается супер-администратором.", show_alert=True)
                return
            await admin_test_mode_start(callback, state, collection_slot=2)
            return
    await callback.answer()
    if action == "auto":
        await admin_auto_mode_start(callback, state)
    elif action == "complete":
        await admin_complete(callback, state)
    elif action == "close":
        await admin_close_collection_start(callback, state)
    else:
        # Callback messages are authored by the bot; pass the verified
        # requesting admin identity to existing message-based handlers.
        admin_message = callback.message.model_copy(update={"from_user": callback.from_user})
        if action == "manual":
            await handle_admin_manual_collection_btn(admin_message)
        elif action == "test":
            await handle_admin_test_collection_btn(admin_message)
        elif action == "final":
            await cmd_final_list(admin_message)
        elif action == "guests":
            await handle_guest_preliminary_list_btn(admin_message)


@router.callback_query(F.data == "scm2_test_convert")
async def collection_two_test_convert(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id) or callback.message.chat.type != "private":
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    try:
        with Database() as db:
            slot = db.get_collection_slot(2)
            settings = json.loads(slot.settings_json or "{}") if slot else {}
            recipients = db.convert_collection_two_test_to_real()
            role_by_user = {
                entry.user_id: entry.role
                for entry in db.get_collection_entries(2)
                if entry.user_id in set(recipients)
            }
    except (ValueError, TypeError) as exc:
        await callback.answer(str(exc)[:180], show_alert=True)
        return
    await callback.answer("✅ Тестовый сбор переведён в реальный")
    details = settings.get("payment_details", "")
    sent_count = 0
    for user_id in recipients:
        if role_by_user.get(user_id) == "ruby":
            text = (
                "🔵 Тестовый сбор №2 переведён в реальный. "
                "Переводить деньги не требуется: отправьте скриншот алмазов через /scm2."
            )
        else:
            text = (
                "🔵 Тестовый сбор №2 переведён в реальный. "
                "Отправьте чек об оплате через /scm2."
                + (f"\n\nРеквизиты:\n{details}" if details else "")
            )
        try:
            await callback.bot.send_message(user_id, text, parse_mode=None)
            sent_count += 1
        except Exception:
            logger.warning("Не удалось уведомить участника №2 %s о переводе тестового сбора", user_id)
    await callback.message.answer(
        f"✅ Сбор №2 переведён в реальный. Резервная копия перед переводом сохранена. "
        f"Оповещено участников: {sent_count} из {len(recipients)}. "
        "После проверки чеков подтверждайте участников как обычно."
    )


@router.callback_query(F.data.startswith("scm2_begin_new:"))
async def collection_two_begin_new_round(callback: CallbackQuery, state: FSMContext):
    if not is_super_admin(callback.from_user.id) or callback.message.chat.type != "private":
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    action = callback.data.partition(":")[2]
    if action not in ("auto", "manual", "test"):
        await callback.answer("Неверный режим", show_alert=True)
        return
    try:
        with Database() as db:
            db.change_collection_status(2, "draft")
    except ValueError as exc:
        await callback.answer(str(exc)[:180], show_alert=True)
        return
    # Restart the same selection flow after the old round is backed up and
    # archived atomically. The callback is answered by the delegated handler.
    selected = callback.model_copy(update={"data": f"collection_slot:{action}:2"})
    await handle_collection_slot_choice(selected, state)


@router.callback_query(F.data.startswith("scm2_manual_roles:"))
async def collection_two_manual_roles(callback: CallbackQuery, state: FSMContext):
    if not is_super_admin(callback.from_user.id) or callback.message.chat.type != "private":
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    choices = {"donat": (True, False), "ruby": (False, True), "both": (True, True)}
    roles = choices.get(callback.data.partition(":")[2])
    if roles is None:
        await callback.answer("Некорректный тип сбора", show_alert=True)
        return
    admin_message = callback.message.model_copy(update={"from_user": callback.from_user})
    await start_manual_collection_wizard(
        admin_message, state, include_donat=roles[0],
        include_ruby=roles[1], collection_slot=2,
    )
    await callback.answer()


@router.message(F.text == "🤖 Авторежим")
async def handle_admin_auto_mode_btn(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await prompt_collection_slot(message, "auto")

def build_manage_scm_menu_text() -> str:
    return (
        "🎛 *УПРАВЛЕНИЕ SCM PARTY*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "💰 Настройка оплаты/доп. пакетов - способ оплаты, реквизиты, докупка билетов/рубинов существующим участникам\n"
        "📝 Настройка Анонса - текст анонса + время начала (спрашивается сразу после текста)"
    )

@router.message(F.text == "🎛 Управление SCM вечеринок")
async def handle_admin_manage_scm_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    real_user_id = message.from_user.id
    sent = await message.answer(build_manage_scm_menu_text(), reply_markup=Keyboards.admin_manage_scm_reply(), parse_mode="Markdown")
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

def build_manage_users_menu_text() -> str:
    """Текст раздела "Управление Учас/Гос" - вынесено в функцию, чтобы им
    мог пользоваться и вход в раздел, и возврат "🔙 Назад" из более глубокого
    "Активность пользователей"."""
    return (
        "👥 *УПРАВЛЕНИЕ УЧАСТНИКАМИ И ГОСТЯМИ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "👤 Управление пользователями - пользователи бота, удаление участников\n"
        "🎲 Гости SCM - управление гостями (рандомайзер, список, удаление)"
    )

@router.message(F.text == "👥 Управление Учас/Гос")
async def handle_admin_manage_users_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    real_user_id = message.from_user.id
    sent = await message.answer(build_manage_users_menu_text(), reply_markup=Keyboards.admin_manage_users_reply(), parse_mode="Markdown")
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

@router.message(F.text == "📊 Статистика SCM")
async def handle_admin_stats_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    await show_stats(message, real_user_id=message.from_user.id)

@router.message(F.text == "📋 Финальный список")
async def handle_admin_final_list_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    await prompt_collection_slot(message, "final")

@router.message(F.text == "📋 Компактный список")
async def handle_final_compact_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, final_compact)

@router.message(F.text == "📄 Экспорт в JSON")
async def handle_final_export_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, final_export)

@router.message(F.text == "📊 Экспорт в Excel")
async def handle_final_export_excel_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    await final_export_excel(message)

@router.message(F.text == "🎮 Пригласить в игру")
async def handle_admin_invite_btn(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await state.clear()
    await prompt_collection_slot(message, "invite")

@router.message(F.text == "✅ Завершить/закрыть сбор")
async def handle_admin_finish_close_menu_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    real_user_id = message.from_user.id
    sent = await message.answer(
        "✅ *ЗАВЕРШИТЬ / ЗАКРЫТЬ СБОР*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "🎯 *Завершить сбор* — вечеринка СОСТОЯЛАСЬ:\n"
        "• Всем участникам засчитывается участие в рейтинг и «Историю участия»\n"
        "• Счётчик «Количество вечеринок» +1\n"
        "• Всем уходит приглашение «Игра начинается»\n\n"
        "⏸ *Закрыть сбор* — досрочная ОТМЕНА (не набрали нужное количество, "
        "передумали, ошиблись в настройках):\n"
        "• Участники просто сбрасываются в ожидание\n"
        "• НЕ засчитывается в рейтинг/историю\n"
        "• НЕ увеличивает счётчик вечеринок\n"
        "• Никому не уходит приглашение в игру",
        reply_markup=Keyboards.admin_finish_close_reply(),
        parse_mode="Markdown"
    )
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

@router.message(F.text == "🎯 Завершить сбор")
async def handle_admin_complete_btn(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await prompt_collection_slot(message, "complete")

def build_danger_zone_menu_text() -> str:
    return (
        "👑 *СУПЕР АДМИН ПАНЕЛЬ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Здесь опасные и служебные штуки. Бэкапы создаются автоматически "
        "перед закрытием сбора и полным сбросом - но можно "
        "сделать и вручную в любой момент."
    )

@router.message(F.text == "👑 Супер админ панель")
async def handle_admin_danger_zone_btn(message: Message):
    """Доступ только супер-админам из .env (is_super_admin), не любому
    админу - сама кнопка теперь и физически отсутствует в reply-клавиатуре
    для остальных (Keyboards.admin_root_keyboard), эта проверка - вторая
    линия защиты на случай прямого ввода текста в обход клавиатуры."""
    if not is_super_admin(message.from_user.id):
        return
    real_user_id = message.from_user.id
    sent = await message.answer(
        build_danger_zone_menu_text(),
        reply_markup=Keyboards.admin_danger_zone_reply(is_super_admin(real_user_id)),
        parse_mode="Markdown"
    )
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

class SecondCollectionUserStates(StatesGroup):
    waiting_receipt = State()


async def notify_collection_two_superadmins(bot, text: str, callback_data: str):
    """Inform only env-configured SCM superadmins; never disclose receipts in groups."""
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔎 Открыть заявки №2", callback_data=callback_data)
    ]])
    # In SCM Bot, superadmins are the original ADMIN_IDS in .env;
    # runtime-added admins are excluded by is_super_admin().
    for admin_id in sorted(set(config.ADMIN_IDS)):
        if admin_id > 0 and is_super_admin(admin_id):
            await safe_send_message(
                bot, admin_id, text, reply_markup=keyboard, parse_mode=None,
            )


async def maybe_trigger_collection_two_randomizer(bot):
    """Choose slot-two guests exactly once when both paid role caps fill."""
    try:
        with Database() as db:
            winners = db.maybe_draw_collection_two_guests()
            slot = db.get_collection_slot(2) if winners else None
        if not winners:
            return
    except Exception:
        logger.exception("Ошибка автоматического розыгрыша гостей сбора №2")
        return
    await update_collection_two_slots_message(bot)
    winner_lines = [f"🎲 {name}" for _, name in winners]
    topic_text = "🔵 Гости сбора №2 выбраны автоматически:\n" + "\n".join(winner_lines)
    if slot and slot.chat_id and slot.topic_id:
        await safe_send_message(bot, slot.chat_id, topic_text,
                                message_thread_id=slot.topic_id, parse_mode=None)
    for user_id, _ in winners:
        await safe_send_message(
            bot, user_id,
            "🎉 Вы получили гостевое место во втором сборе SCM! "
            "Следите за приглашением в игру.",
            parse_mode=None,
        )
    await notify_collection_two_superadmins(
        bot, f"🎲 Рандомайзер второго сбора выбрал {len(winners)} гостей.\n"
             + "\n".join(winner_lines),
        "collection_two_guest_candidates",
    )


@router.message(Command("scm2"))
async def collection_two_user_menu(message: Message):
    if message.chat.type != "private":
        return
    with Database() as db:
        slot = db.get_collection_slot(2)
        entry = db.get_collection_entry(2, message.from_user.id)
        pending_topups = (
            sum(item.quantity for item in db.get_collection_two_topups(
                status="pending_review", user_id=message.from_user.id
            ) if item.role == entry.role)
            if entry is not None and entry.role in ("donat", "ruby") else 0
        )
    if entry is None and (slot is None or slot.status != "open"):
        await message.answer("🔵 Сбор №2 сейчас не принимает заявки.")
        return
    if entry is None:
        await message.answer(
            "🔵 Сбор №2\n\n"
            "Для участия нажмите «🎟 УЧАСТВОВАТЬ» и выберите сбор №2. "
            "После выбора роли и количества здесь можно проверить заявку и отправить чек, "
            "когда администратор настроит стоимость."
        )
        return
    if entry.role == "guest":
        if entry.receipt_status == "rejected":
            status_text = "❌ Ваша заявка гостя во второй сбор отклонена."
        elif entry.approved_at is None:
            status_text = "🔵 Ваша заявка гостя во второй сбор ожидает решения администратора."
        else:
            status_text = "✅ Вы подтверждены гостем во втором сборе. Чек не требуется."
        cancel_guest = (slot is not None and slot.status == "open"
                        and entry.approved_at is None)
        guest_markup = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🚫 Отозвать заявку №2", callback_data="scm2_cancel_request")
        ]]) if cancel_guest else None
        await message.answer(status_text, reply_markup=guest_markup)
        return
    can_send = (slot is not None and slot.status == "open"
                and entry.receipt_status in ("not_submitted", "rejected"))
    options = ([
        [InlineKeyboardButton(text="🧾 Отправить чек во второй сбор", callback_data="scm2_send_receipt")],
        [InlineKeyboardButton(text="🚫 Отозвать заявку №2", callback_data="scm2_cancel_request")],
    ] if can_send else [])
    role_label = {"donat": "Дилер", "ruby": "Спонсор"}.get(entry.role, entry.role)
    unit_line = (
        f"🎟 Билетов: {entry.tickets}. Сумма: {entry.total_price} ₽."
        if entry.role == "donat" else f"💎 Алмазов: {entry.ruby_amount}."
    )
    status_label = {
        "not_submitted": "чек не отправлен",
        "rejected": "чек отклонён",
        "pending": "ожидает проверки",
        "approved": "подтверждён",
        "not_required": "чек не требуется",
    }.get(entry.receipt_status, entry.receipt_status)
    balance = format_collection_two_quantity_summary(
        entry.role,
        entry.tickets if entry.role == "donat" else entry.ruby_amount,
        pending=pending_topups, total_price=entry.total_price,
    )
    await message.answer(
        f"🔵 Сбор №2\n🎭 Роль: {role_label}\n"
        f"{balance}\n🧾 Статус основной заявки: {status_label}",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=options) if options else None,
        parse_mode=None,
    )


@router.callback_query(F.data == "scm2_cancel_request")
async def collection_two_cancel_request(callback: CallbackQuery):
    if callback.message.chat.type != "private":
        await callback.answer("Откройте личный чат с ботом.", show_alert=True)
        return
    await callback.message.answer(
        "🚫 Отозвать неподтверждённую заявку во второй сбор? "
        "Это освободит место, а текущий выбор роли и количества будет удалён.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Да, отозвать", callback_data="scm2_cancel_confirm"),
            InlineKeyboardButton(text="❌ Нет", callback_data="scm_choose:2"),
        ]]),
    )
    await callback.answer()


@router.callback_query(F.data == "scm2_cancel_confirm")
async def collection_two_cancel_confirm(callback: CallbackQuery, state: FSMContext):
    if callback.message.chat.type != "private":
        await callback.answer("Откройте личный чат с ботом.", show_alert=True)
        return
    try:
        with Database() as db:
            db.cancel_collection_two_application(callback.from_user.id)
        await state.clear()
    except ValueError as exc:
        await callback.answer(str(exc)[:180], show_alert=True)
        return
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await callback.message.answer(
        "✅ Заявка в сбор №2 отозвана. Чтобы выбрать роль заново, нажмите «🎟 УЧАСТВОВАТЬ»."
    )
    await update_collection_two_slots_message(callback.bot)
    await callback.answer()


@router.callback_query(F.data == "scm2_send_receipt")
async def collection_two_receipt_start(callback: CallbackQuery, state: FSMContext):
    if callback.message.chat.type != "private":
        await callback.answer("Откройте личный чат с ботом.", show_alert=True)
        return
    with Database() as db:
        slot = db.get_collection_slot(2)
        entry = db.get_collection_entry(2, callback.from_user.id)
    if slot is None or slot.status != "open" or entry is None or entry.role not in ("donat", "ruby"):
        await callback.answer("Отправка чека недоступна.", show_alert=True)
        return
    if entry.receipt_status == "approved":
        await callback.answer("Чек уже подтверждён.", show_alert=True)
        return
    if entry.receipt_status == "pending" and entry.receipt_file_id:
        await callback.answer("Чек уже ожидает проверки администратором.", show_alert=True)
        return
    if slot.mode == "test":
        await callback.answer("Тестовый сбор: чеки пока не нужны.", show_alert=True)
        return
    if entry.role == "donat" and (entry.total_price or 0) <= 0:
        await callback.answer("Стоимость заявки не настроена. Не оплачивайте.", show_alert=True)
        return
    await state.set_state(SecondCollectionUserStates.waiting_receipt)
    await callback.message.answer(
        ("🔵 Сбор №2 — отправка чека дилера.\n"
         f"🎟 Билетов: {entry.tickets}\n"
         f"💰 Сумма: {entry.total_price} ₽\n\n"
         "🧾 Пришлите фото чека или документ одним сообщением. "
         if entry.role == "donat" else
         "🔵 Сбор №2 — подтверждение спонсора.\n"
         f"💎 Алмазов: {entry.ruby_amount}\n\n"
         "💎 Пришлите скриншот с подтверждением алмазов (фото или документ). ")
        + "Для отмены: /cancel.",
        parse_mode=None,
    )
    await callback.answer()


def format_collection_two_receipt_caption(*, user_id: int, role: str,
                                          tickets: int, ruby_amount: int,
                                          total_price: int, game_nickname: str = "",
                                          game_tag: str = "", display_name: str = "") -> str:
    """Same plain-text caption for new and pending checks in collection 2."""
    role_label = {"donat": "Дилер", "ruby": "Спонсор", "guest": "Гость"}.get(role, role)
    unit_line = (f"🎟 Куплено билетов: {tickets}" if role == "donat"
                 else f"💎 Алмазы: {ruby_amount} 💎" if role == "ruby"
                 else "🎭 Участие гостя")
    pay_line = (f"💰 Сумма: {total_price} ₽" if role == "donat"
                else "💎 Денежный перевод не требуется" if role == "ruby" else "")
    # Plain text and short untrusted fields keep Telegram photo captions valid.
    nick = str(game_nickname or "не указан").strip()[:100]
    tag = str(game_tag or "не указан").strip()[:100]
    name = str(display_name or "не указан").strip()[:100]
    return ("🔵 Сбор №2 — чек на проверку\n"
            f"👤 Telegram: {name}\n"
            f"🎮 Игровой ник: {nick}\n🏷 Игровой тег: {tag}\n"
            f"🆔 Telegram ID: {user_id}\n🎭 Роль: {role_label}\n"
            f"{unit_line}\n{pay_line}")


def format_collection_two_receipt_user_result(
        *, approved: bool, role: str, tickets: int = 0,
        ruby_amount: int = 0, total_price: int = 0,
        start_time: str = "") -> str:
    """Match the first collection's receipt outcome UX using slot-two data.

    'ruby' is the legacy DB code for sponsor diamonds; it is not a cash
    purchase. Use the slot's own time, never first-collection party_date.
    """
    role_label = "🎟 Дилер" if role == "donat" else "💎 Спонсор"
    unit_line = (
        f"🎫 {tickets} билетов, {total_price} ₽"
        if role == "donat" else f"💎 {ruby_amount} алмазов"
    )
    if approved:
        time_line = (
            f"🕐 Время сбора №2: {start_time}"
            if start_time else "🕐 Время сбора №2 уточняется"
        )
        return (
            "🎉 Ваш чек подтверждён администратором!\n\n"
            "🔵 Сбор №2\n"
            f"📌 Роль: {role_label}\n"
            f"{unit_line}\n"
            f"{time_line}\n\n"
            "🔥 Ждём вас на SCM Party!\n"
            "📱 Проверить участие: «🎟 УЧАСТВОВАТЬ» → «Сбор №2»."
        )
    explanation = (
        "Возможно, чек нечитаем или сумма оплаты не совпадает."
        if role == "donat" else
        "Возможно, скриншот нечитаем или количество алмазов не совпадает."
    )
    return (
        "❌ Ваш чек отклонён администратором\n\n"
        "🔵 Сбор №2\n"
        f"📌 Роль: {role_label}\n"
        f"{unit_line}\n\n"
        f"{explanation}\n"
        "Попробуйте снова: нажмите «🎟 УЧАСТВОВАТЬ» → «Сбор №2» "
        "и отправьте новый чек. Если нужно изменить роль или количество, "
        "сначала отзовите неподтверждённую заявку."
    )


def collection_two_receipt_review_keyboard(user_id: int, file_id: str) -> InlineKeyboardMarkup:
    """All three actions for the same pending primary receipt; Telegram callbacks <64 bytes."""
    token = hashlib.sha256(file_id.encode()).hexdigest()[:16]
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Подтвердить",
                              callback_data=f"scm2_receipt:yes:{user_id}:{token}")],
        [InlineKeyboardButton(text="❌ Отклонить",
                              callback_data=f"scm2_receipt:no:{user_id}:{token}")],
        [InlineKeyboardButton(text="❓ Вопрос",
                              callback_data=f"scm2_q:r:{user_id}:{token}")],
    ])


def collection_two_topup_review_keyboard(topup) -> InlineKeyboardMarkup:
    """Approve, reject and ask a question about this *specific* submitted topup."""
    token = Database.collection_two_topup_token(topup)
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Подтвердить",
                              callback_data=f"scm2_topup_review:yes:{topup.id}:{token}")],
        [InlineKeyboardButton(text="❌ Отклонить",
                              callback_data=f"scm2_topup_review:no:{topup.id}:{token}")],
        [InlineKeyboardButton(text="❓ Вопрос",
                              callback_data=f"scm2_q:t:{topup.id}:{token}")],
    ])


def get_collection_two_question_recipient(db, *, kind: str, record_id: int,
                                          token: str) -> int:
    """Verify button belongs to a current, still-pending receipt in slot #2."""
    if type(record_id) is not int or record_id <= 0 or not re.fullmatch(r"[0-9a-f]{16}", token or ""):
        raise ValueError("Некорректная кнопка вопроса")
    if kind == "r":
        entry = db.get_collection_entry(2, record_id)
        if entry is None or entry.receipt_status != "pending" or not entry.receipt_file_id:
            raise ValueError("Чек уже обработан или недоступен")
        fresh_token = hashlib.sha256(entry.receipt_file_id.encode()).hexdigest()[:16]
        recipient = entry.user_id
    elif kind == "t":
        topup = db.get_collection_two_topup(record_id)
        if topup is None or topup.status != "pending_review" or not topup.receipt_file_id:
            raise ValueError("Чек докупки уже обработан или недоступен")
        fresh_token = Database.collection_two_topup_token(topup)
        recipient = topup.user_id
    else:
        raise ValueError("Некорректный вид чека")
    if not hmac.compare_digest(fresh_token, token):
        raise ValueError("Кнопка устарела. Откройте актуальный чек")
    return recipient


class CollectionTwoReceiptQuestionAdminStates(StatesGroup):
    waiting_question = State()


class CollectionTwoReceiptQuestionUserStates(StatesGroup):
    waiting_answer = State()


@router.callback_query(F.data.startswith("scm2_q:"))
async def collection_two_question_start(callback: CallbackQuery, state: FSMContext):
    if callback.message.chat.type != "private" or not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    try:
        parts = (callback.data or "").split(":")
        if len(parts) != 4:
            raise ValueError("Недействительная кнопка вопроса")
        _, kind, raw_id, token = parts
        record_id = int(raw_id)
        with Database() as db:
            recipient = get_collection_two_question_recipient(
                db, kind=kind, record_id=record_id, token=token,
            )
    except (TypeError, ValueError) as exc:
        await callback.answer(str(exc)[:180], show_alert=True)
        return
    await state.clear()
    await state.update_data(
        collection_two_question_kind=kind,
        collection_two_question_record=record_id,
        collection_two_question_token=token,
        collection_two_question_recipient=recipient,
    )
    await state.set_state(CollectionTwoReceiptQuestionAdminStates.waiting_question)
    subject = "докупке" if kind == "t" else "чеку"
    await callback.message.answer(
        f"❓ Сбор №2. Напишите вопрос пользователю {recipient} по {subject} "
        "следующим сообщением.\n"
        "Для отмены: /cancel.",
        parse_mode=None,
    )
    await callback.answer()


@router.message(CollectionTwoReceiptQuestionAdminStates.waiting_question)
async def collection_two_question_send(message: Message, state: FSMContext):
    if message.chat.type != "private" or not is_admin(message.from_user.id):
        await state.clear()
        return
    question = (message.text or "").strip()
    if question.lower() == "/cancel":
        await state.clear()
        await message.answer("Отправка вопроса по чеку сбора №2 отменена.")
        return
    if not 1 <= len(question) <= 1500:
        await message.answer("Напишите текст вопроса от 1 до 1500 символов.")
        return
    saved = await state.get_data()
    try:
        kind = saved["collection_two_question_kind"]
        record_id = int(saved["collection_two_question_record"])
        token = saved["collection_two_question_token"]
        recipient = int(saved["collection_two_question_recipient"])
        with Database() as db:
            current_recipient = get_collection_two_question_recipient(
                db, kind=kind, record_id=record_id, token=token,
            )
        if current_recipient != recipient:
            raise ValueError("Чек больше не принадлежит указанному пользователю")
    except (ValueError, TypeError, KeyError) as exc:
        await state.clear()
        await message.answer(f"❌ {exc}. Начните с актуального чека.")
        return
    label = "докупке" if kind == "t" else "чеку"
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="↩ Ответить администратору",
            callback_data=f"scm2_qa:{kind}:{message.from_user.id}:{record_id}:{token}",
        )
    ]])
    try:
        await message.bot.send_message(
            resolve_chat_id(recipient),
            f"❓ Вопрос администратора по {label} сбора №2:\n\n"
            f"{question}\n\n"
            "Чтобы ответить, нажмите кнопку ниже.",
            reply_markup=keyboard,
            parse_mode=None,
        )
    except Exception:
        logger.exception(
            "Не удалось отправить вопрос админа %s о чеке №2 пользователю %s",
            message.from_user.id, recipient,
        )
        await message.answer(
            "❌ Вопрос не доставлен. Проверьте, что пользователь начал диалог с ботом. "
            "Можно повторить сообщение или отменить: /cancel."
        )
        return
    await state.clear()
    await message.answer("✅ Вопрос по чеку сбора №2 отправлен пользователю.")


@router.callback_query(F.data.startswith("scm2_qa:"))
async def collection_two_question_answer_start(callback: CallbackQuery, state: FSMContext):
    if callback.message.chat.type != "private":
        await callback.answer("Ответьте в личном чате с ботом.", show_alert=True)
        return
    try:
        parts = (callback.data or "").split(":")
        if len(parts) != 5 or parts[1] not in ("r", "t"):
            raise ValueError("Недействительная кнопка ответа")
        _, kind, admin_raw, record_raw, token = parts
        admin_id, record_id = int(admin_raw), int(record_raw)
        if not is_admin(admin_id) or admin_id <= 0 or record_id <= 0:
            raise ValueError("Администратор больше недоступен")
        with Database() as db:
            owner_id = get_collection_two_question_recipient(
                db, kind=kind, record_id=record_id, token=token,
            )
        if owner_id != callback.from_user.id:
            raise ValueError("Этот чек принадлежит другому пользователю")
    except (ValueError, TypeError) as exc:
        await callback.answer(str(exc)[:180], show_alert=True)
        return
    await state.clear()
    await state.update_data(
        collection_two_reply_kind=kind,
        collection_two_reply_record=record_id,
        collection_two_reply_admin=admin_id,
        collection_two_reply_token=token,
    )
    await state.set_state(CollectionTwoReceiptQuestionUserStates.waiting_answer)
    await callback.message.answer(
        "↩ Напишите ответ администратору по чеку сбора №2 одним текстовым сообщением. "
        "Для отмены: /cancel.",
        parse_mode=None,
    )
    await callback.answer()


@router.message(CollectionTwoReceiptQuestionUserStates.waiting_answer)
async def collection_two_question_answer_send(message: Message, state: FSMContext):
    if message.chat.type != "private":
        return
    answer = (message.text or "").strip()
    if answer.lower() == "/cancel":
        await state.clear()
        await message.answer("Ответ на вопрос отменён.")
        return
    if not 1 <= len(answer) <= 1500:
        await message.answer("Напишите ответ текстом, не более 1500 символов.")
        return
    saved = await state.get_data()
    try:
        kind = saved["collection_two_reply_kind"]
        record_id = int(saved["collection_two_reply_record"])
        admin_id = int(saved["collection_two_reply_admin"])
        token = saved["collection_two_reply_token"]
        if not is_admin(admin_id):
            raise ValueError("Администратор больше недоступен")
        with Database() as db:
            owner_id = get_collection_two_question_recipient(
                db, kind=kind, record_id=record_id, token=token,
            )
        if owner_id != message.from_user.id:
            raise ValueError("Этот чек принадлежит другому пользователю")
    except (ValueError, TypeError, KeyError) as exc:
        await state.clear()
        await message.answer(f"❌ {exc}")
        return
    subject = f"докупка №{record_id}" if kind == "t" else "первичная оплата"
    try:
        await message.bot.send_message(
            resolve_chat_id(admin_id),
            f"↩ Ответ на вопрос по чеку сбора №2 ({subject})\n"
            f"👤 Telegram ID: {message.from_user.id}\n"
            f"Имя: {str(message.from_user.full_name or 'Не указано')[:80]}\n\n"
            f"{answer}",
            parse_mode=None,
        )
    except Exception:
        logger.exception(
            "Не удалось переслать ответ участника %s администратору %s",
            message.from_user.id, admin_id,
        )
        await message.answer(
            "⚠️ Ответ пока не доставлен. Повторите сообщение или отмените: /cancel."
        )
        return
    await state.clear()
    await message.answer(
        "✅ Ваш ответ отправлен администратору. "
        "Подтверждение или отклонение чека выполняется администратором отдельно.",
        parse_mode=None,
    )


async def deliver_collection_two_receipt_to_admins(bot, *, user_id: int,
                                                 role: str, tickets: int,
                                                 ruby_amount: int, total_price: int,
                                                 file_id: str, is_document: bool,
                                                 game_nickname: str = "", game_tag: str = "",
                                                 display_name: str = "") -> int:
    """Deliver the actual receipt with decision buttons to ALL authorized SCM admins."""
    caption = format_collection_two_receipt_caption(
        user_id=user_id, role=role, tickets=tickets,
        ruby_amount=ruby_amount, total_price=total_price,
        game_nickname=game_nickname, game_tag=game_tag,
        display_name=display_name,
    )
    markup = collection_two_receipt_review_keyboard(user_id, file_id)

    async def deliver(admin_id: int) -> bool:
        try:
            if is_document:
                await asyncio.wait_for(
                    bot.send_document(admin_id, file_id, caption=caption,
                                      reply_markup=markup, parse_mode=None), timeout=12,
                )
            else:
                await asyncio.wait_for(
                    bot.send_photo(admin_id, file_id, caption=caption,
                                   reply_markup=markup, parse_mode=None), timeout=12,
                )
            return True
        except Exception:
            logger.exception("Не удалось отправить чек сбора №2 администратору %s", admin_id)
            return False

    recipients = sorted({
        int(value) for value in get_all_admin_ids()
        if int(value) > 0 and is_admin(int(value))
    })
    if not recipients:
        logger.error("Для проверки чеков сбора №2 не назначены администраторы")
        return 0
    deliveries = await asyncio.gather(*(deliver(admin_id) for admin_id in recipients))
    return sum(deliveries)


@router.message(SecondCollectionUserStates.waiting_receipt)
async def collection_two_receipt_save(message: Message, state: FSMContext):
    if message.chat.type != "private":
        return
    if (message.text or "").strip().lower() == "/cancel":
        await state.clear()
        await message.answer("Отправка чека отменена.")
        return
    file_id = (
        message.photo[-1].file_id if message.photo else
        message.document.file_id if message.document else None
    )
    if not file_id:
        await message.answer("❌ Пришлите фото чека или файл документа.")
        return
    try:
        with Database() as db:
            db.submit_collection_receipt(2, message.from_user.id, file_id)
            entry = db.get_collection_entry(2, message.from_user.id)
            receipt_info = {
                "user_id": message.from_user.id,
                "role": entry.role,
                "game_nickname": entry.game_nickname or "",
                "game_tag": entry.game_tag or "",
                "display_name": entry.display_name or "",
                "tickets": entry.tickets or 0,
                "ruby_amount": entry.ruby_amount or 0,
                "total_price": entry.total_price or 0,
                "file_id": file_id,
                "is_document": bool(message.document),
            }
    except ValueError as exc:
        await message.answer(f"❌ {exc}")
        await state.clear()
        return
    await state.clear()
    delivered = await deliver_collection_two_receipt_to_admins(
        message.bot, **receipt_info,
    )
    # The receipt was already committed to the collection-two database.
    # A missing menu/settings table or a temporary read error must not
    # prevent the actual receipt-status notification from being sent.
    try:
        user_keyboard = await main_keyboard_for(
            message.from_user.id, is_admin(message.from_user.id))
    except Exception:
        logger.warning(
            "Не удалось восстановить главное меню после чека №2 для %s",
            message.from_user.id, exc_info=True,
        )
        user_keyboard = None
    if delivered:
        await message.answer(
            "📩 Чек сбора №2 отправлен администраторам на проверку!\n\n"
            "Как только администратор подтвердит чек, вам придёт уведомление, "
            "и участие в сборе №2 будет подтверждено автоматически.\n\n"
            "Статус можно посмотреть через «🎟 УЧАСТВОВАТЬ» → «Сбор №2».",
            reply_markup=user_keyboard,
            parse_mode=None,
        )
    else:
        await message.answer(
            "⚠️ Чек сохранён, но не удалось доставить его администраторам автоматически.\n\n"
            "Он остаётся в заявке на сбор №2 — администратор сможет проверить "
            "его вручную в разделе чеков второго сбора. При необходимости "
            "сообщите администратору, что отправляли чек.",
            reply_markup=user_keyboard,
            parse_mode=None,
        )


class SecondCollectionAdminStates(StatesGroup):
    waiting_participant = State()
    waiting_tariffs = State()
    waiting_limits = State()
    waiting_start_time = State()


@router.callback_query(F.data == "collection_two_set_time")
async def collection_two_time_start(callback: CallbackQuery, state: FSMContext):
    if not is_super_admin(callback.from_user.id) or callback.message.chat.type != "private":
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    await state.set_state(SecondCollectionAdminStates.waiting_start_time)
    await callback.message.answer(
        f"🕒 Введите время сбора №2 в формате ЧЧ:ММ (например, 21:00). "
        f"Часовой пояс бота: {config.BOT_TIMEZONE}. Отмена: /cancel. "
        "При включённом автооткрытии сбор №2 запустится в указанную минуту, если его статус — «Подготовка»."
    )
    await callback.answer()


@router.message(SecondCollectionAdminStates.waiting_start_time)
async def collection_two_time_save(message: Message, state: FSMContext):
    if message.chat.type != "private" or not is_super_admin(message.from_user.id):
        await state.clear()
        return
    value = (message.text or "").strip()
    if value.lower() in ("/cancel", "отмена"):
        await state.clear()
        await message.answer("Настройка времени отменена.")
        return
    try:
        with Database() as db:
            db.set_collection_two_time(value)
    except ValueError as exc:
        await message.answer(f"❌ {exc}")
        return
    await state.clear()
    await message.answer(
        f"✅ Время сбора №2: {value} ({config.BOT_TIMEZONE}). "
        "Время используется при включённом автооткрытии из панели сборов."
    )


@router.callback_query(F.data == "collection_two_set_tariffs")
async def collection_two_tariffs_start(callback: CallbackQuery, state: FSMContext):
    if not is_super_admin(callback.from_user.id) or callback.message.chat.type != "private":
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    await state.set_state(SecondCollectionAdminStates.waiting_tariffs)
    await callback.message.answer("🔵 Укажите цены билета и рубина через пробел (например: 100 50). Отмена: /cancel.")
    await callback.answer()


@router.message(SecondCollectionAdminStates.waiting_tariffs)
async def collection_two_tariffs_save(message: Message, state: FSMContext):
    if message.chat.type != "private" or not is_super_admin(message.from_user.id):
        await state.clear()
        return
    values = (message.text or "").strip().split()
    if len(values) == 1 and values[0].lower() in ("/cancel", "отмена"):
        await state.clear()
        await message.answer("Настройка тарифов отменена.")
        return
    if len(values) != 2 or not all(v.isascii() and v.isdecimal() for v in values):
        await message.answer("❌ Укажите две положительные целые цены, например: 100 50.")
        return
    try:
        with Database() as db:
            db.set_collection_two_tariffs(int(values[0]), int(values[1]))
    except ValueError as exc:
        await message.answer(f"❌ {exc}")
        return
    await state.clear()
    await message.answer(f"✅ Тарифы сбора №2 сохранены. Билет: {values[0]}; рубин: {values[1]}. Ранее созданные заявки не пересчитаны.")


@router.callback_query(F.data == "collection_two_set_limits")
async def collection_two_limits_start(callback: CallbackQuery, state: FSMContext):
    if not is_super_admin(callback.from_user.id) or callback.message.chat.type != "private":
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    with Database() as db:
        limits = db.get_collection_two_limits()
    await state.set_state(SecondCollectionAdminStates.waiting_limits)
    await callback.message.answer(
        "👥 Лимиты второго сбора: дилеры / спонсоры / подтверждённые гости.\n"
        f"Сейчас: {limits['donat']} {limits['ruby']} {limits['guest']}.\n"
        "Отправьте три целых числа через пробел, например 15 4 3.\n"
        "Ноль запрещает новые места этой роли. Для изменения закройте приём заявок. /cancel",
    )
    await callback.answer()


@router.message(SecondCollectionAdminStates.waiting_limits)
async def collection_two_limits_save(message: Message, state: FSMContext):
    if message.chat.type != "private" or not is_super_admin(message.from_user.id):
        await state.clear()
        return
    parts = (message.text or "").strip().split()
    if parts == ["/cancel"] or parts == ["отмена"]:
        await state.clear()
        await message.answer("Изменение лимитов отменено.")
        return
    if len(parts) != 3 or not all(p.isascii() and p.isdecimal() for p in parts):
        await message.answer("❌ Укажите три целых числа: дилеры спонсоры гости.")
        return
    try:
        with Database() as db:
            limits = db.set_collection_two_limits(*(int(p) for p in parts))
    except ValueError as exc:
        await message.answer(f"❌ {exc}")
        return
    await state.clear()
    await message.answer(
        f"✅ Лимиты второго сбора: {limits['donat']} дилеров, "
        f"{limits['ruby']} спонсоров, {limits['guest']} гостей."
    )


@router.callback_query(F.data == "collection_two_add_participant")
async def collection_two_add_participant_start(callback: CallbackQuery, state: FSMContext):
    if not is_super_admin(callback.from_user.id) or callback.message.chat.type != "private":
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    with Database() as db:
        slot = db.get_collection_slot(2)
    if slot is None or not slot.chat_id or not slot.topic_id:
        await callback.answer("Сначала привяжите топик сбора №2.", show_alert=True)
        return
    await state.set_state(SecondCollectionAdminStates.waiting_participant)
    await callback.message.answer(
        "🔵 Добавление участника в сбор №2\n\n"
        "Введите Telegram ID, роль и количество через пробел.\n"
        "Роли: donat, ruby, guest.\n"
        "Пример: 123456789 donat 3\nДля гостя: 123456789 guest.\n\n"
        "Для отмены отправьте /cancel."
    )
    await callback.answer()


@router.message(SecondCollectionAdminStates.waiting_participant)
async def collection_two_add_participant_save(message: Message, state: FSMContext):
    if message.chat.type != "private" or not is_super_admin(message.from_user.id):
        await state.clear()
        return
    fields = (message.text or "").strip().split()
    if fields and fields[0].lower() in ("/cancel", "отмена"):
        await state.clear()
        await message.answer("Добавление отменено.")
        return
    if (len(fields) not in (2, 3) or not fields[0].isascii()
            or not fields[0].isdigit() or fields[1].lower() not in ("donat", "ruby", "guest")):
        await message.answer("❌ Формат: Telegram_ID donat/ruby/guest [количество]. Например: 123456789 donat 3")
        return
    user_id, role = int(fields[0]), fields[1].lower()
    try:
        if role == "guest":
            if len(fields) != 2:
                raise ValueError("Для гостя количество не требуется")
            amount = 1
        else:
            if len(fields) != 3 or not fields[2].isascii() or not fields[2].isdecimal():
                raise ValueError("Укажите количество: 1, 3, 5 или 10")
            amount = int(fields[2])
        with Database() as db:
            entry = db.register_collection_two(user_id, role, amount)
            if role == "guest":
                db.review_collection_guest(user_id, True)
    except ValueError as exc:
        await message.answer(f"❌ {exc}")
        return
    await state.clear()
    await update_collection_two_slots_message(message.bot)
    await message.answer(
        f"✅ Пользователь {user_id} внесён в сбор №2. "
        + ("Гость подтверждён администратором." if role == "guest" else
           f"Количество: {amount}, стоимость: {entry.total_price} ₽. "
           "Участие будет подтверждено только после проверки чека.")
    )

@router.callback_query(F.data == "collection_two_guest_candidates")
async def collection_two_guest_candidates(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id) or callback.message.chat.type != "private":
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    with Database() as db:
        pending = [entry for entry in db.get_collection_entries(2)
                   if entry.is_guest and entry.approved_at is None and entry.receipt_status != "rejected"]
        approved = [entry for entry in db.get_collection_entries(2)
                    if entry.is_guest and entry.approved_at is not None]
    await callback.message.answer(
        f"🎲 Кандидатов в гости №2: {len(pending)}. Подтверждено: {len(approved)}.\n"
        "Одобрение гостя не подтверждает какую-либо оплату.",
        parse_mode=None,
    )
    for entry in pending[:20]:
        await callback.message.answer(
            f"🎲 Заявка гостя: {entry.user_id}",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="✅ Принять", callback_data=f"scm2_guest:yes:{entry.user_id}"),
                InlineKeyboardButton(text="❌ Отклонить", callback_data=f"scm2_guest:no:{entry.user_id}"),
            ]]),
        )
    if len(pending) > 20:
        await callback.message.answer("Показаны первые 20 кандидатов. После обработки откройте список заново.")
    await callback.answer()


@router.callback_query(F.data.startswith("scm2_guest:"))
async def collection_two_guest_review(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id) or callback.message.chat.type != "private":
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    try:
        _, decision, raw_user = callback.data.split(":")
        if decision not in ("yes", "no"):
            raise ValueError("Недопустимое решение")
        user_id = int(raw_user)
        with Database() as db:
            db.review_collection_guest(user_id, approve=(decision == "yes"))
    except (ValueError, TypeError) as exc:
        await callback.answer(str(exc)[:180], show_alert=True)
        return
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        logger.warning("Не удалось обновить кнопку гостя %s", user_id)
    await callback.message.answer("✅ Заявка гостя обновлена.")
    await update_collection_two_slots_message(callback.bot)
    try:
        await callback.bot.send_message(
            user_id,
            "✅ Вы приняты гостем в сбор №2." if decision == "yes"
            else "❌ Ваша заявка гостя во второй сбор отклонена.",
        )
    except Exception:
        logger.warning("Не удалось уведомить гостя %s", user_id)
    await callback.answer()


@router.callback_query(F.data.startswith("collection_two_pending_receipts:"))
@router.callback_query(F.data == "collection_two_pending_receipts")
async def collection_two_pending_receipts(callback: CallbackQuery):
    if not is_admin(callback.from_user.id) or callback.message.chat.type != "private":
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    try:
        page = int(callback.data.partition(":")[2]) if ":" in callback.data else 0
    except (ValueError, TypeError):
        await callback.answer("Некорректная страница.", show_alert=True)
        return
    if page < 0:
        await callback.answer("Некорректная страница.", show_alert=True)
        return
    with Database() as db:
        pending = [
            entry for entry in db.get_collection_entries(2)
            if entry.receipt_status == "pending" and entry.receipt_file_id
        ]
    if not pending:
        await callback.message.answer("🔵 Сбор №2: чеков на проверке нет.")
    else:
        total_pages = (len(pending) + 19) // 20
        if page >= total_pages:
            await callback.answer("Эта страница больше не доступна.", show_alert=True)
            return
        await callback.message.answer(f"🔵 Чеки сбора №2 на проверке: {len(pending)}. Страница {page + 1}/{total_pages}.")
        for entry in pending[page * 20:(page + 1) * 20]:
            markup = collection_two_receipt_review_keyboard(
                entry.user_id, entry.receipt_file_id,
            )
            details = format_collection_two_receipt_caption(
                user_id=entry.user_id, role=entry.role,
                tickets=entry.tickets or 0, ruby_amount=entry.ruby_amount or 0,
                total_price=entry.total_price or 0,
                game_nickname=entry.game_nickname or "",
                game_tag=entry.game_tag or "",
                display_name=getattr(entry, "display_name", "") or "",
            )
            try:
                await callback.message.answer_document(
                    document=entry.receipt_file_id,
                    caption=details,
                    reply_markup=markup,
                    parse_mode=None,
                )
            except Exception:
                try:
                    await callback.message.answer_photo(
                        photo=entry.receipt_file_id,
                        caption=details,
                        reply_markup=markup,
                        parse_mode=None,
                    )
                except Exception:
                    logger.exception("Не удалось показать чек сбора №2 пользователя %s", entry.user_id)
                    await callback.message.answer(
                        details + "\n⚠️ Не удалось загрузить файл чека. "
                        "Не подтверждайте оплату до проверки документа.",
                        parse_mode=None,
                    )
        if total_pages > 1:
            nav = []
            if page > 0:
                nav.append(InlineKeyboardButton(text="⬅️ Назад", callback_data=f"collection_two_pending_receipts:{page - 1}"))
            if page + 1 < total_pages:
                nav.append(InlineKeyboardButton(text="Далее ➡️", callback_data=f"collection_two_pending_receipts:{page + 1}"))
            await callback.message.answer("📄 Другие чеки:", reply_markup=InlineKeyboardMarkup(inline_keyboard=[nav]))
    await callback.answer()


@router.callback_query(F.data.startswith("scm2_receipt:"))
async def collection_two_review_receipt(callback: CallbackQuery):
    if not is_admin(callback.from_user.id) or callback.message.chat.type != "private":
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    try:
        parts = callback.data.split(":")
        if len(parts) != 4:
            raise ValueError("Старая кнопка чека недействительна. Откройте актуальные чеки сбора №2")
        _, decision, user_id_raw, receipt_token = parts
        if decision not in ("yes", "no") or not re.fullmatch(r"[0-9a-f]{16}", receipt_token):
            raise ValueError("Некорректное решение или идентификатор чека")
        user_id = int(user_id_raw)
        with Database() as db:
            reviewed_entry = db.review_collection_receipt(
                2, user_id, approve=(decision == "yes"),
                expected_receipt_token=receipt_token,
            )
            # Copy the result while the SQLAlchemy session is still open.
            # These are collection-two values; never read the legacy Participant.
            role = reviewed_entry.role
            tickets = reviewed_entry.tickets or 0
            diamonds = reviewed_entry.ruby_amount or 0
            price = reviewed_entry.total_price or 0
            raw_time = db.get_collection_two_time()
            start_time = raw_time if isinstance(raw_time, str) else ""
        user_notice = format_collection_two_receipt_user_result(
            approved=(decision == "yes"), role=role,
            tickets=tickets, ruby_amount=diamonds,
            total_price=price, start_time=start_time,
        )
    except (ValueError, TypeError) as exc:
        await callback.answer(str(exc)[:180], show_alert=True)
        return
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        logger.exception("Не удалось убрать кнопки проверки чека сбора №2: %s", user_id)
    await callback.answer("✅ Подтверждено" if decision == "yes" else "❌ Отклонено")
    await callback.message.answer(
        f"🔵 Сбор №2: чек пользователя {user_id} "
        + ("подтверждён." if decision == "yes" else "отклонён."),
        parse_mode=None,
    )
    try:
        markup = None if decision == "yes" else InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(
                text="🧾 Отправить новый чек в сбор №2",
                callback_data="scm2_send_receipt",
            )
        ]])
        await callback.bot.send_message(
            user_id, user_notice, reply_markup=markup, parse_mode=None,
        )
    except Exception:
        logger.exception("Не удалось уведомить пользователя %s о решении по чеку №2", user_id)
        try:
            await callback.message.answer(
                f"⚠️ Чек сборa №2 обработан, но уведомление пользователю {user_id} "
                "не доставлено. Сообщите ему решение отдельно.",
                parse_mode=None,
            )
        except Exception:
            pass
    if decision == "yes":
        await maybe_trigger_collection_two_randomizer(callback.bot)
    await update_collection_two_slots_message(callback.bot)


@router.callback_query(F.data.startswith("scm2_auto_open:"))
async def collection_two_auto_open_toggle(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id) or callback.message.chat.type != "private":
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    value = callback.data.partition(":")[2]
    if value not in ("on", "off"):
        await callback.answer("Некорректное действие.", show_alert=True)
        return
    try:
        with Database() as db:
            db.set_collection_two_auto_open(value == "on")
    except ValueError as exc:
        await callback.answer(str(exc)[:180], show_alert=True)
        return
    await callback.answer("Настройка сохранена.")
    await callback.message.answer("⏰ Автооткрытие сбора №2 " + ("включено. В заданную минуту откроется только сбор в статусе «Подготовка» (при настроенных тарифах и топике)." if value == "on" else "выключено."))


@router.callback_query(F.data == "scm2_auto_open_menu")
async def collection_two_auto_open_menu(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id) or callback.message.chat.type != "private":
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    with Database() as db:
        enabled = db.get_collection_two_auto_open()
        start = db.get_collection_two_time()
    await callback.message.answer(
        f"⏰ Автооткрытие сбора №2: {'включено' if enabled else 'выключено'}. Время: {start or 'не задано'} ({config.BOT_TIMEZONE}).",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Включить", callback_data="scm2_auto_open:on"),
            InlineKeyboardButton(text="⛔ Выключить", callback_data="scm2_auto_open:off"),
        ]]),
    )
    await callback.answer()


@router.callback_query(F.data == "collection_two_status_menu")
async def collection_two_status_menu(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id) or callback.message.chat.type != "private":
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    with Database() as db:
        slot = db.get_collection_slot(2)
    if slot is None:
        await callback.answer("Сначала привяжите топик сбора №2.", show_alert=True)
        return
    transitions = {
        "closed": ("draft",),
        "draft": ("open", "closed"),
        "open": ("finished", "closed"),
        "finished": ("draft",),
    }
    labels = {"closed": "Закрыт", "draft": "Подготовка", "open": "Открыт", "finished": "Завершён"}
    buttons = [[InlineKeyboardButton(text=f"➡️ {labels[value]}", callback_data=f"scm2_status:{value}")]
               for value in transitions.get(slot.status, ())]
    await callback.message.answer(f"🔵 Сбор №2: {labels.get(slot.status, slot.status)}. Выберите новый статус:",
                                  reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
    await callback.answer()


async def _apply_collection_two_status(callback: CallbackQuery, status: str):
    if not is_super_admin(callback.from_user.id) or callback.message.chat.type != "private":
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    try:
        with Database() as db:
            updated = db.change_collection_status(2, status)
            target_chat, target_topic = updated.chat_id, updated.topic_id
            published_roster = collection_two_roster_text(db) if status == "finished" else ""
    except ValueError as exc:
        await callback.answer(str(exc)[:180], show_alert=True)
        return
    await update_collection_two_slots_message(callback.bot)
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        logger.warning("Не удалось убрать старые кнопки статуса второго сбора")
    await callback.message.answer(f"✅ Статус сбора №2 изменён: {status}. Сбор №1 не затронут.")
    announcements = {
        "open": "🔵 Сбор №2 открыт! Нажмите «🎟 УЧАСТВОВАТЬ» в личном чате с ботом и выберите сбор №2.",
        "closed": "⏸ Сбор №2 закрыт администратором. Приём заявок и чеков остановлен.",
        "finished": "✅ Сбор №2 завершён!\n\n" + published_roster,
    }
    if status in announcements and target_chat and target_topic:
        delivered = True
        for page in split_roster_message(announcements[status]):
            if not await safe_send_message(
                callback.bot, target_chat, page,
                message_thread_id=target_topic, parse_mode=None,
            ):
                delivered = False
                break
        if not delivered:
            await callback.message.answer(
                "⚠️ Статус сохранён, но сообщение в топик №2 не отправлено. "
                "Проверьте права бота на публикацию в теме.",
            )
    await callback.answer()


@router.callback_query(F.data.startswith("scm2_status:"))
async def collection_two_status_change(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id) or callback.message.chat.type != "private":
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    status = callback.data.partition(":")[2]
    if status not in ("closed", "draft", "open", "finished"):
        await callback.answer("Недопустимый статус.", show_alert=True)
        return
    if status in ("closed", "draft", "finished"):
        explanations = {
            "closed": "⏸ Закрыть сбор №2? Приём заявок прекратится. Возвраты по оплатам выполняются вручную.",
            "draft": "🗂 Начать новую подготовку №2? Предыдущие заявки и чеки перейдут в архив, текущий список станет пустым.",
            "finished": "🎯 Завершить сбор №2? В его топике появится финальный список только подтверждённых участников.",
        }
        await callback.message.answer(
            explanations[status],
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="✅ Подтвердить", callback_data=f"scm2_confirm:{status}"),
                InlineKeyboardButton(text="❌ Отмена", callback_data="collection_two_status_menu"),
            ]]),
        )
        await callback.answer()
        return
    await _apply_collection_two_status(callback, status)


@router.callback_query(F.data.startswith("scm2_confirm:"))
async def collection_two_status_confirm(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id) or callback.message.chat.type != "private":
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    status = callback.data.partition(":")[2]
    if status not in ("closed", "draft", "finished"):
        await callback.answer("Недопустимое действие.", show_alert=True)
        return
    await _apply_collection_two_status(callback, status)


@router.callback_query(F.data == "collection_two_archive")
async def collection_two_archive(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id) or callback.message.chat.type != "private":
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    with Database() as db:
        rows = db.get_collection_two_archive(50)
    messages = ["📜 Последние 50 архивных заявок сборов №2:", ""]
    for row in rows:
        label = {"donat": "Дилер", "ruby": "Спонсор", "guest": "Гость"}.get(row.role, row.role)
        messages.append(
            f"{row.archived_at:%d.%m.%Y %H:%M} · {row.user_id} · {label} · "
            f"{row.receipt_status} · {row.outcome}"
        )
    result = "\n".join(messages) if rows else "📜 История второго сбора пока пуста."
    await callback.message.answer(result[:3950], parse_mode=None)
    await callback.answer()


def build_collection_topics_text(primary_chat, primary_topic, second_chat, second_topic,
                                 second_time, second_auto_open, second_summary,
                                 limits_two, timezone) -> str:
    """Format topics panel using HTML-safe dynamic values.

    Markdown failed on 'not_configured' (unmatched underscore) when
    the second collection was not configured.
    """
    safe = lambda value: html_escape(str(value), quote=False)
    return (
        "📂 <b>ТОПИКИ СБОРОВ</b>\n\n"
        f"🟢 Сбор №1: <code>{safe(primary_chat)}/{safe(primary_topic)}</code>\n"
        f"🔵 Сбор №2: <code>{safe(second_chat)}/{safe(second_topic)}</code>\n"
        f"🕒 Время сбора №2: {safe(second_time or 'не задано')} ({safe(timezone)})\n"
        f"⏰ Автооткрытие сбора №2: {'включено' if second_auto_open else 'выключено'}\n"
        f"👥 Лимиты №2: дилеров {safe(limits_two['donat'])}, "
        f"спонсоров {safe(limits_two['ruby'])}, гостей {safe(limits_two['guest'])}\n"
        f"📊 Сбор №2: статус {safe(second_summary['status'])}, "
        f"участников {safe(second_summary['total'])}, "
        f"дилеров {safe(second_summary['dealers'])}, "
        f"спонсоров {safe(second_summary['sponsors'])}, "
        f"подтверждённых гостей {safe(second_summary['guests'])}, "
        f"кандидатов в гости {safe(second_summary.get('guest_candidates', 0))}, "
        f"чеков на проверке {safe(second_summary['pending_receipts'])}\n\n"
        "🔒 В обоих привязанных топиках бот удаляет сообщения обычных пользователей.\n"
        "ℹ️ Сбор №2 имеет отдельные заявки, тарифы и проверку чеков. "
        "Кандидаты в гости проходят одобрение администратора."
    )


@router.message(F.text == "📂 Топики сборов")
async def admin_collection_topics(message: Message):
    if message.chat.type != "private" or not is_super_admin(message.from_user.id):
        return
    primary_chat, primary_topic = get_welcome_chat_id(), get_welcome_topic_id()
    second_chat, second_topic = get_collection_two_topic()
    with Database() as db:
        second_summary = db.get_collection_summary(2)
        limits_two = db.get_collection_two_limits()
        second_time = db.get_collection_two_time()
        second_auto_open = db.get_collection_two_auto_open()
    text = build_collection_topics_text(
        primary_chat, primary_topic, second_chat, second_topic,
        second_time, second_auto_open, second_summary, limits_two, config.BOT_TIMEZONE,
    )
    await message.answer(
        text,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🟢 Привязать топик №1", callback_data="admin_bind_welcome_room")],
            [InlineKeyboardButton(text="🔵 Привязать топик №2", callback_data="admin_bind_collection_two")],
        ]),
        parse_mode="HTML",
    )


# ----- "ЗАКРЫТИЕ СБОРА" -----

@router.message(F.text == "⏸ Закрыть сбор")
async def handle_admin_close_collection_btn(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await prompt_collection_slot(message, "close")

# ----- "УПРАВЛЕНИЕ SCM ВЕЧЕРИНОК": 4 ПУНКТА -----

def build_scm_settings_text() -> str:
    with Database() as db:
        participants = db.get_all_participants()
        total_revenue = get_active_collection_stat(db, 'total_revenue')
        guest_count = len([p for p in participants if p.role == ParticipantRole.GUEST])
        donat_count = len([p for p in participants if p.role == ParticipantRole.DONAT])
        ruby_count = len([p for p in participants if p.role == ParticipantRole.RUBY])

    party_count = get_party_count()
    min_tickets = get_min_tickets_effective()
    min_ruby = get_min_ruby_effective()

    return (
        "⚙️ *ПОЛНЫЕ НАСТРОЙКИ SCM PARTY* ⚙️\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "📊 *Настройки вечеринок:*\n"
        f"🕺 Количество вечеринок: {party_count}\n"
        f"🎫 Мин. билетов: {min_tickets}\n"
        f"💎 Мин. рубинов: {min_ruby}\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "💰 *Настройки оплаты:*\n"
        f"💳 Способ: {get_active_payment_info()['method_name']}\n"
        f"📝 Реквизиты: {get_active_payment_info()['details']}\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "👥 *Статистика:*\n"
        f"👤 Участников: {len(participants)}\n"
        f"💰 Донатеров: {donat_count}\n"
        f"💎 Спонсоров: {ruby_count}\n"
        f"🎲 Гостей: {guest_count}\n"
        f"💵 Собрано: {total_revenue}₽"
    )

@router.message(F.text == "💰 Настройка оплаты/доп. пакетов")
async def handle_admin_settings_full_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    real_user_id = message.from_user.id
    temp_data.setdefault(real_user_id, {})['admin_back_target'] = 'manage_scm'
    sent = await message.answer(build_scm_settings_text(), reply_markup=Keyboards.admin_scm_settings_reply(), parse_mode="Markdown")
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

@router.message(F.text == "📊 Настроить пороги")
async def handle_admin_edit_thresholds_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    await render_thresholds_slot_picker(message, message.from_user.id)

@router.message(F.text == "💰 Настройка оплаты")
async def handle_admin_edit_payment_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    await render_payment_slot_picker(message, message.from_user.id)

@router.message(F.text == "📦 Докупить пакеты")
async def handle_admin_topup_start_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    await render_topup_slot_picker(message, message.from_user.id)

@router.message(F.text == "📝 Настройка Анонса")
async def handle_admin_announce_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    real_user_id = message.from_user.id
    temp_data.setdefault(real_user_id, {})['admin_back_target'] = 'manage_scm'
    with Database() as db:
        body = get_party_announce_text(db)
        party_time = db.get_setting('party_time', '')
    text = (
        "📝 *АНОНС SCM PARTY*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🕐 Время начала: *{party_time or 'не задано'}*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"{body}"
    )
    sent = await message.answer(text, reply_markup=Keyboards.admin_announce_reply(), parse_mode="Markdown")
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

@router.message(F.text == "✏️ Редактировать")
async def handle_admin_announce_edit_btn(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, admin_announce_edit, state)

@router.message(F.text == "📤 Отправить анонс в группу")
async def handle_admin_announce_send_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, admin_announce_send)

@router.message(F.text == "📣 Рассылка")
async def handle_admin_broadcast_btn(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, admin_broadcast_start, state)

@router.message(F.text == "🎮 Сборы игроков")
async def handle_admin_usercol_view_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, admin_usercol_view)

# ===== СИСТЕМА "+" (админ-раздел) =====

@router.message(F.text == "➕ Система +")
async def handle_admin_plus_system_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    await _render_back_plus_system_menu(message, message.from_user.id)

def build_plus_list_text(chat_id: int, page: int) -> tuple:
    """Список баллов - сортировка по убыванию, только у кого баланс != 0
    (обнулённые до нуля и никогда не начислявшиеся не показываем - незачем
    засорять список)."""
    with Database() as db:
        totals = db.get_all_plus_totals(chat_id)

        rows = sorted(((uid, pts) for uid, pts in totals.items() if pts != 0), key=lambda x: -x[1])

        total_pages = max(1, (len(rows) + ACTIVITY_PAGE_SIZE - 1) // ACTIVITY_PAGE_SIZE)
        page = max(0, min(page, total_pages - 1))
        chunk = rows[page * ACTIVITY_PAGE_SIZE: page * ACTIVITY_PAGE_SIZE + ACTIVITY_PAGE_SIZE]

        lines = ["📋 *СПИСОК БАЛЛОВ*", "━━━━━━━━━━━━━━━━━━━━━━", "", f"Всего: {len(rows)}", ""]
        if not chunk:
            lines.append("_Пусто._")
        else:
            for i, (uid, pts) in enumerate(chunk, page * ACTIVITY_PAGE_SIZE + 1):
                label = resolve_plus_display_name(db, chat_id, uid)
                lines.append(f"{i}. {sanitize_text(label)} — *{pts}*")
    return "\n".join(lines), page, total_pages

async def show_plus_list_reply(message: Message, real_user_id: int, page: int):
    chat_id = get_welcome_chat_id()
    if not chat_id:
        sent = await message.answer("❌ Группа не привязана", reply_markup=Keyboards.admin_plus_system_reply())
        await clear_previous_tab_after(message, real_user_id, sent.message_id)
        return

    text, page, total_pages = build_plus_list_text(chat_id, page)
    temp_data.setdefault(real_user_id, {})['plus_list_page'] = page
    temp_data[real_user_id]['admin_back_target'] = 'plus_system_menu'
    keyboard = Keyboards.admin_activity_list_nav_reply(page, total_pages)
    sent = await message.answer(text, reply_markup=keyboard, parse_mode="Markdown")
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

@router.message(F.text == "📋 Список баллов")
async def handle_plus_list_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    await show_plus_list_reply(message, message.from_user.id, 0)

# ----- "УПРАВЛЕНИЕ УЧАС/ГОС": ПУНКТЫ -----

@router.message(F.text == "➕ Создать / Добавить участников бота")
async def handle_admin_create_add_users_menu_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    real_user_id = message.from_user.id
    temp_data.setdefault(real_user_id, {})['admin_back_target'] = 'manage_users'
    sent = await message.answer(
        "➕ *СОЗДАТЬ / ДОБАВИТЬ УЧАСТНИКОВ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "➕ Создать пользователя - добавить человека не из группы в «⏳ Ожидают выбора роли» (ник+тег).\n"
        "➕ Добавить в участники сбора - сразу назначить роль (дилер/спонсор/гость) и билеты/рубины.\n\n"
        "У обоих есть вариант «🚫 Без ID» - занять место без реального Telegram-аккаунта "
        "(например если оплатили лично/наличными в обход бота) - имя ставится «Без регистрации».\n\n"
        "🗑 Удалить с текущего сбора - список текущих донатеров/спонсоров/гостей с чекбоксами, "
        "чтобы убрать сразу нескольких (например если не отвечают или не из вашей группы) - "
        "место в сборе освобождается, сами они возвращаются в ожидание выбора роли.",
        reply_markup=Keyboards.admin_create_add_users_reply(),
        parse_mode="Markdown"
    )
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

@router.message(F.text == "👤 Управление пользователями")
async def handle_admin_manage_users_users_menu_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    real_user_id = message.from_user.id
    temp_data.setdefault(real_user_id, {})['admin_back_target'] = 'manage_users'
    await _render_back_manage_users_users(message, real_user_id)

@router.message(F.text == "➕ Создать пользователя")
async def handle_admin_create_user_btn(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, admin_create_user_start, state)

@router.message(F.text == "➕ Добавить в участники сбора")
async def handle_admin_add_collection_user_btn(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, admin_add_collection_user_start, state)

@router.message(F.text == "🗑 Удалить с текущего сбора")
async def handle_admin_remove_from_collection_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    # Чекбоксы/выбор хранятся per-admin в temp_data, обнуляем при каждом
    # новом заходе в экран, чтобы не тащить за собой выбор из прошлого раза.
    temp_data.setdefault(message.from_user.id, {})['rfc_selected'] = set()
    await _admin_open_via_message(message, render_remove_from_collection_page_entry)

async def render_remove_from_collection_page_entry(callback: CallbackQuery):
    await render_remove_from_collection_page(callback, 0)

async def render_remove_from_collection_page(callback: CallbackQuery, page: int):
    """Список текущих донатеров/спонсоров/гостей (то есть тех, кто реально
    занимает место в ТЕКУЩЕМ сборе - PENDING сюда не попадают, для них есть
    отдельный "👥 Пользователи бота") с чекбоксами - можно отметить сразу
    нескольких (например если не отвечают или не из вашей группы) и убрать
    одним действием. "Убрать" здесь = reset_participant_to_pending (тот же
    метод, что использует "⏸ Закрыть сбор") - участник освобождает место и
    возвращается в ожидание выбора роли, а не удаляется из базы насовсем
    (для полного необратимого удаления есть отдельный "🗑 Удаление
    участников" в "👤 Управление пользователями")."""
    admin_id = callback.from_user.id
    per_page = 15
    with Database() as db:
        donat = db.get_participants_by_role(ParticipantRole.DONAT)
        ruby = db.get_participants_by_role(ParticipantRole.RUBY)
        guest = db.get_participants_by_role(ParticipantRole.GUEST)
    roster = donat + ruby + guest

    selected = temp_data.setdefault(admin_id, {}).setdefault('rfc_selected', set())

    if not roster:
        await send_callback_with_background(
            callback,
            "🗑 *Удалить с текущего сбора*\n\n"
            "Сейчас никто не записан ни донатером, ни спонсором, ни гостем - убирать некого.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🔙 Назад", callback_data="admin_manage_users")]
            ]),
            parse_mode="Markdown"
        )
        await safe_callback_answer(callback)
        return

    total_pages = max(1, (len(roster) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    chunk = roster[page * per_page: page * per_page + per_page]

    text = (
        "🗑 *УДАЛИТЬ С ТЕКУЩЕГО СБОРА*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Отметьте галочкой тех, кого нужно убрать (не отвечают / не из вашей "
        "группы), затем нажмите «Убрать выбранных» внизу. Место освобождается, "
        "сами они возвращаются в «⏳ Ожидают выбора роли».\n\n"
    )
    for i, p in enumerate(chunk, page * per_page + 1):
        mark = "✅" if p.user_id in selected else "☐"
        role_emoji = "💰" if p.role == ParticipantRole.DONAT else "💎" if p.role == ParticipantRole.RUBY else "🎲"
        text += f"{mark} {i}. {role_emoji} {sanitize_text(p.name)}\n"

    text += f"\n📄 Страница {page + 1}/{total_pages} - выбрано: {len(selected)}"

    await send_callback_with_background(
        callback, text,
        reply_markup=Keyboards.admin_remove_from_collection_list(chunk, page, total_pages, selected),
        parse_mode="Markdown"
    )
    await safe_callback_answer(callback)

@router.callback_query(F.data.startswith("admin_rfc_toggle_"))
async def admin_rfc_toggle(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    payload = callback.data[len("admin_rfc_toggle_"):]
    uid_str, page_str = payload.split(":")
    user_id = int(uid_str)
    page = int(page_str)

    selected = temp_data.setdefault(callback.from_user.id, {}).setdefault('rfc_selected', set())
    if user_id in selected:
        selected.discard(user_id)
    else:
        selected.add(user_id)

    await render_remove_from_collection_page(callback, page)

@router.callback_query(F.data.startswith("admin_rfc_page_"))
async def admin_rfc_page(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    page = int(callback.data[len("admin_rfc_page_"):])
    await render_remove_from_collection_page(callback, page)

@router.callback_query(F.data == "admin_rfc_confirm")
async def admin_rfc_confirm(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    selected = temp_data.get(callback.from_user.id, {}).get('rfc_selected', set())
    if not selected:
        await callback.answer("Сначала отметьте хотя бы одного галочкой", show_alert=True)
        return

    with Database() as db:
        names = []
        for uid in selected:
            p = db.get_participant(uid)
            if p:
                names.append(sanitize_text(p.name))

    text = (
        "⚠️ *ПОДТВЕРДИТЕ УБОРКУ ИЗ СБОРА*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"Убрать из текущего сбора ({len(names)}):\n"
        + "\n".join(f"• {n}" for n in names) +
        "\n\nОни вернутся в «⏳ Ожидают выбора роли», их билеты/рубины за "
        "текущий сбор обнулятся. Сама регистрация (ник/тег) не удаляется - "
        "смогут выбрать роль заново."
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Да, убрать", callback_data="admin_rfc_execute")],
        [InlineKeyboardButton(text="🔙 Назад к списку", callback_data="admin_rfc_page_0")],
    ])
    await send_callback_with_background(callback, text, reply_markup=kb, parse_mode="Markdown")
    await safe_callback_answer(callback)

@router.callback_query(F.data == "admin_rfc_execute")
async def admin_rfc_execute(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    admin_id = callback.from_user.id
    selected = temp_data.get(admin_id, {}).get('rfc_selected', set())
    if not selected:
        await callback.answer("Список пуст", show_alert=True)
        return

    with Database() as db:
        removed = 0
        for uid in list(selected):
            if db.reset_participant_to_pending(uid):
                removed += 1

    temp_data.setdefault(admin_id, {})['rfc_selected'] = set()

    await send_callback_with_background(
        callback,
        f"✅ *Убрано с текущего сбора: {removed}*\n\n"
        "Освобождённые места снова доступны, сами участники вернулись в "
        "«⏳ Ожидают выбора роли».",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔙 Назад", callback_data="admin_manage_users")]
        ]),
        parse_mode="Markdown"
    )
    await safe_callback_answer(callback)
    await update_party_slots_message(callback.bot)

def build_pending_users_page_text(page: int) -> tuple:
    per_page = 15
    with Database() as db:
        pending = db.get_participants_by_role(ParticipantRole.PENDING)

    total_pages = max(1, (len(pending) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    chunk = pending[page * per_page: page * per_page + per_page]

    text = (
        "👥 *ПОЛЬЗОВАТЕЛИ БОТА*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
    )
    if not chunk:
        text += "Сейчас никто не ожидает выбора роли."
    else:
        for i, p in enumerate(chunk, page * per_page + 1):
            text += format_pending_user_block(i, p)
            text += "\n\n"
        text += f"━━━━━━━━━━━━━━━━━━━━━━\n🎯 *Всего: {len(pending)}*"
    return text, page, total_pages

async def show_pending_users_list_reply(message: Message, real_user_id: int, page: int):
    """Reply-driven показ "Пользователи бота" - без единой инлайн-кнопки:
    сверху только текст списка, листание и "Назад" - кнопками снизу (та же
    generic-клавиатура, что и у "Посмотреть активность" -
    Keyboards.admin_activity_list_nav_reply, она не завязана на конкретный
    модуль)."""
    text, page, total_pages = build_pending_users_page_text(page)
    temp_data.setdefault(real_user_id, {})['pending_users_page'] = page
    temp_data[real_user_id]['admin_back_target'] = 'pending_users_list'
    keyboard = Keyboards.admin_users_list_reply(page, total_pages)
    sent = await message.answer(text, reply_markup=keyboard, parse_mode="Markdown")
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

@router.message(F.text == "👥 Пользователи бота")
async def handle_admin_pending_users_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    await show_admin_bot_directory_reply(message, message.from_user.id, "telegram")


@router.message(F.text == "🗑 Удаление участников")
async def handle_admin_delete_participants_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, admin_delete_participants_warning)


# ===== ПОСТРАНИЧНЫЕ АДМИН-СПИСКИ: TELEGRAM / БЕЗ РЕГИСТРАЦИИ =====

def build_admin_bot_directory_page(section: str, page: int = 0,
                                   query: str = None, search_mode: bool = False):
    """Registered and admin-created SCM users: independent paginated search."""
    with Database() as db:
        users, current, total_pages, total = db.get_admin_user_directory_page(
            section, page, per_page=10, query=query
        )
    no_reg = section == "no_registration"
    heading = "🚫 СОЗДАННЫЕ АДМИНИСТРАТОРАМИ" if no_reg else "👥 ЗАРЕГИСТРИРОВАННЫЕ ПОЛЬЗОВАТЕЛИ"
    lines = [heading, "━━━━━━━━━━━━━━━━━━━━━━"]
    if query is not None:
        lines.append(f"🔎 Поиск: {query}")
    if not users:
        lines.append("По этому запросу ничего не найдено." if query else
                     "В этом разделе пока нет пользователей.")
    for index, p in enumerate(users, current * 10 + 1):
        if no_reg:
            source = ("🚫 Без Telegram ID" if is_synthetic_no_id(p.user_id)
                      else "🛠 Создан администратором с Telegram ID")
            account_id = str(p.user_id)
        elif p.user_id < 0:
            source = "② Второй профиль Telegram"
            account_id = str(abs(p.user_id))
        else:
            source = "👤 Зарегистрирован в Telegram"
            account_id = str(p.user_id)
        role = getattr(p.role, "value", "pending")
        role_label = {
            "pending": "Ожидает", "donat": "Дилер",
            "ruby": "Спонсор", "guest": "Гость",
        }.get(role, role)
        lines.extend((
            f"{index}. 🎮 Ник: {p.game_nickname or p.name or 'Без ника'}",
            f"   🏷 Тег: {p.game_tag or '—'}",
            f"   {source} | ID {account_id} | {role_label}",
        ))
    lines.append("━━━━━━━━━━━━━━━━━━━━━━")
    lines.append(f"📄 Страница {current + 1}/{total_pages} | Всего: {total}")
    lines.append("Нажмите игрока для карточки или подтверждения удаления.")
    rows = []
    for p in users:
        label = (p.game_nickname or p.game_tag or p.name or str(p.user_id))[:27]
        if is_synthetic_no_id(p.user_id):
            action = f"admin_directory_delete:{abs(p.user_id)}:{current}"
            title = f"🗑 {label}"
        else:
            action = f"admin_user_view_{abs(p.user_id)}"
            title = f"👤 {label}"
        rows.append([InlineKeyboardButton(text=title, callback_data=action)])
    nav = []
    if current > 0:
        nav.append(InlineKeyboardButton(
            text="◀️ Пред", callback_data=(
                f"admin_directory_results:{section}:{current-1}" if search_mode
                else f"admin_directory_page:{section}:{current-1}")))
    nav.append(InlineKeyboardButton(text=f"{current+1}/{total_pages}", callback_data="noop"))
    if current + 1 < total_pages:
        nav.append(InlineKeyboardButton(
            text="След ▶️", callback_data=(
                f"admin_directory_results:{section}:{current+1}" if search_mode
                else f"admin_directory_page:{section}:{current+1}")))
    rows.append(nav)
    rows.append([InlineKeyboardButton(
        text="🔎 Поиск по ID / нику / тегу",
        callback_data=f"admin_directory_search:{section}")])
    if search_mode:
        rows.append([InlineKeyboardButton(
            text="📋 Показать весь список",
            callback_data=f"admin_directory_page:{section}:0")])
    other = "telegram" if no_reg else "no_registration"
    rows.append([InlineKeyboardButton(
        text="👥 Зарегистрированные" if no_reg else "🚫 Созданные администраторами",
        callback_data=f"admin_directory_page:{other}:0")])
    rows.append([InlineKeyboardButton(
        text="🔙 Управление пользователями", callback_data="admin_manage_users")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)

async def show_admin_bot_directory_reply(message: Message, admin_id: int, section: str, page: int = 0):
    if not is_admin(admin_id):
        return
    text, keyboard = build_admin_bot_directory_page(section, page)
    with Database() as db:
        _, current, _, _ = db.get_admin_user_directory_page(section, page)
    target = "no_registration_directory" if section == "no_registration" else "telegram_directory"
    data = temp_data.setdefault(admin_id, {})
    data["admin_back_target"] = target
    data[target + "_page"] = current
    sent = await message.answer(text, reply_markup=keyboard, parse_mode=None)
    await clear_previous_tab_after(message, admin_id, sent.message_id)


@router.message(F.text == "🚫 Без регистрации")
async def admin_no_registration_users_button(message: Message):
    if not is_admin(message.from_user.id):
        return
    await show_admin_bot_directory_reply(message, message.from_user.id, "no_registration")


@router.callback_query(F.data.startswith("admin_directory_search:"))
async def admin_directory_search_button(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    section = callback.data.partition(":")[2]
    if section not in ("telegram", "no_registration"):
        await callback.answer("Некорректный раздел поиска", show_alert=True)
        return
    await state.set_state(AdminStates.waiting_admin_directory_search)
    await state.update_data(admin_directory_section=section)
    heading = ("созданных администраторами" if section == "no_registration"
               else "зарегистрированных пользователей")
    await callback.message.answer(
        f"🔎 Поиск среди {heading}.\n"
        "Введите ID (например 123456789 или -5), ник или тег.\n"
        "Поиск не смешивает оба списка. Для отмены нажмите «🔙 Назад».",
        reply_markup=Keyboards.admin_manage_users_users_reply(),
    )
    await callback.answer()


@router.message(AdminStates.waiting_admin_directory_search)
async def admin_directory_search_process(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    saved = await state.get_data()
    section = saved.get("admin_directory_section")
    if section not in ("telegram", "no_registration"):
        await state.clear()
        await message.answer("Поиск устарел. Откройте раздел повторно.")
        return
    if message.text == "🔙 Назад":
        await state.clear()
        await show_admin_bot_directory_reply(message, message.from_user.id, section)
        return
    if not message.text or message.text in KNOWN_MENU_BUTTON_TEXTS:
        await state.clear()
        await message.answer("Поиск отменён. Откройте его заново через список.")
        return
    query = message.text.strip()
    if not 1 <= len(query) <= 80:
        await message.answer("Введите ID, ник или тег длиной до 80 символов.")
        return
    try:
        text, keyboard = build_admin_bot_directory_page(
            section, 0, query=query, search_mode=True)
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await state.clear()
    admin_state = temp_data.setdefault(message.from_user.id, {})
    admin_state.setdefault("admin_directory_queries", {})[section] = query
    target = ("no_registration_directory" if section == "no_registration"
              else "telegram_directory")
    admin_state["admin_back_target"] = target
    admin_state[target + "_page"] = 0
    sent = await message.answer(text, reply_markup=keyboard, parse_mode=None)
    await clear_previous_tab_after(message, message.from_user.id, sent.message_id)


@router.callback_query(F.data.startswith("admin_directory_results:"))
async def admin_directory_results_page(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    try:
        _, section, raw_page = callback.data.split(":")
        page = int(raw_page)
        if section not in ("telegram", "no_registration") or not 0 <= page <= 1000000:
            raise ValueError()
        query = temp_data.get(callback.from_user.id, {}).get(
            "admin_directory_queries", {}).get(section)
        if not query:
            await callback.answer("Поиск устарел, запустите его заново.", show_alert=True)
            return
        text, keyboard = build_admin_bot_directory_page(
            section, page, query=query, search_mode=True)
        target = ("no_registration_directory" if section == "no_registration"
                  else "telegram_directory")
        data = temp_data.setdefault(callback.from_user.id, {})
        data["admin_back_target"] = target
        with Database() as db:
            _, current, _, _ = db.get_admin_user_directory_page(
                section, page, query=query)
        data[target + "_page"] = current
    except (ValueError, TypeError):
        await callback.answer("Некорректная страница результатов", show_alert=True)
        return
    await send_callback_with_background(
        callback, text, reply_markup=keyboard, parse_mode=None)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_directory_page:"))
async def admin_directory_page_callback(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    try:
        _, section, raw_page = callback.data.split(":")
        page = int(raw_page)
        if section not in ("telegram", "no_registration") or not 0 <= page <= 1000000:
            raise ValueError()
        text, keyboard = build_admin_bot_directory_page(section, page)
        with Database() as db:
            _, current, _, _ = db.get_admin_user_directory_page(section, page)
        target = "no_registration_directory" if section == "no_registration" else "telegram_directory"
        state = temp_data.setdefault(callback.from_user.id, {})
        state["admin_back_target"] = target
        state[target + "_page"] = current
    except (ValueError, TypeError):
        await callback.answer("Некорректная страница", show_alert=True)
        return
    await send_callback_with_background(callback, text, reply_markup=keyboard, parse_mode=None)
    await callback.answer()


async def show_synthetic_user_delete_warning(callback: CallbackQuery, abs_id: int, page: int = 0):
    """Negative no-ID player is NEVER interpreted as a Telegram user ID."""
    synthetic_id = -abs_id
    if not is_synthetic_no_id(synthetic_id):
        await callback.answer("Недопустимый ID игрока", show_alert=True)
        return
    with Database() as db:
        participant = db.get_participant(synthetic_id)
    if (participant is None or not participant.external_member
            or participant.name != "Без регистрации"):
        await callback.answer("Игрок без регистрации уже удалён или не найден", show_alert=True)
        return
    text = (
        "⚠️ ПОДТВЕРЖДЕНИЕ УДАЛЕНИЯ\n\n"
        f"Ник: {participant.game_nickname or '—'}\n"
        f"Тег: {participant.game_tag or '—'}\n"
        f"ID: {synthetic_id}\n\n"
        "Будет удалена только эта запись без регистрации и её текущие заявки. "
        "Реальные Telegram-аккаунты, второй игровой профиль другого человека, "
        "Е-баланс Clicker, резервные копии и финансовые архивы сохранятся."
    )
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="🗑 Подтвердить удаление",
            callback_data=f"admin_directory_confirm:{abs_id}:{page}")],
        [InlineKeyboardButton(
            text="❌ Отмена",
            callback_data=f"admin_directory_page:no_registration:{page}")],
    ])
    await send_callback_with_background(callback, text, reply_markup=keyboard, parse_mode=None)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_directory_delete:"))
async def admin_directory_delete_callback(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    try:
        _, raw_id, raw_page = callback.data.split(":")
        abs_id, page = int(raw_id), int(raw_page)
        if not 1 <= abs_id < 1000000 or not 0 <= page <= 1000000:
            raise ValueError()
    except (TypeError, ValueError):
        await callback.answer("Некорректный ID", show_alert=True)
        return
    await show_synthetic_user_delete_warning(callback, abs_id, page)


@router.callback_query(F.data.startswith("admin_directory_confirm:"))
async def admin_directory_confirm_callback(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    try:
        _, raw_id, raw_page = callback.data.split(":")
        abs_id, page = int(raw_id), int(raw_page)
        if not 1 <= abs_id < 1000000 or not 0 <= page <= 1000000:
            raise ValueError()
    except (ValueError, TypeError):
        await callback.answer("Некорректный ID", show_alert=True)
        return
    try:
        with Database() as db:
            deleted = db.delete_synthetic_bot_user(-abs_id)
    except ValueError as exc:
        await callback.answer(str(exc)[:175], show_alert=True)
        return
    except Exception:
        logger.exception("Failed deleting SCM synthetic user -%s", abs_id)
        await callback.answer("Не удалось удалить запись. Проверьте базу.", show_alert=True)
        return
    if deleted:
        for refresh in (update_party_slots_message, update_collection_two_slots_message):
            try:
                await refresh(callback.bot)
            except Exception:
                logger.exception("Cannot refresh SCM capacity after synthetic deletion")
    text, markup = build_admin_bot_directory_page("no_registration", page)
    result = "✅ Игрок без регистрации удалён.\n\n" if deleted else "Игрок уже отсутствует.\n\n"
    await send_callback_with_background(callback, result + text, reply_markup=markup, parse_mode=None)
    await callback.answer()


# ===== ПОИСК И МОДЕРАЦИЯ ПОЛЬЗОВАТЕЛЕЙ БОТА =====

@router.message(F.text == "🔎 Поиск по нику/тегу")
async def admin_bot_users_search_button(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    target = temp_data.get(message.from_user.id, {}).get("admin_back_target")
    if target in ("telegram_directory", "no_registration_directory"):
        section = ("no_registration" if target == "no_registration_directory"
                   else "telegram")
        await state.set_state(AdminStates.waiting_admin_directory_search)
        await state.update_data(admin_directory_section=section)
        await message.answer(
            "🔎 Введите ID, игровой ник или тег для поиска в текущем разделе:",
            reply_markup=Keyboards.admin_manage_users_users_reply(),
        )
        return
    temp_data.setdefault(message.from_user.id, {})['admin_back_target'] = 'manage_users_users'
    await state.set_state(AdminStates.waiting_bot_user_search)
    await message.answer(
        "🔎 *ПОИСК ПОЛЬЗОВАТЕЛЯ*\n\nВведите игровой ник, тег, @username или Telegram ID. "
        "Поиск работает среди всех ролей, включая второй игровой профиль.\n"
        "Для возврата нажмите «🔙 Назад».",
        parse_mode="Markdown",
        reply_markup=Keyboards.admin_manage_users_users_reply()
    )


@router.message(AdminStates.waiting_bot_user_search)
async def admin_bot_users_search_process(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    if message.text == "🔙 Назад":
        await state.clear()
        await _render_back_manage_users_users(message, message.from_user.id)
        return
    if not message.text or message.text in KNOWN_MENU_BUTTON_TEXTS:
        await state.clear()
        await message.answer("Поиск отменён. Откройте его заново через меню.")
        return
    query = message.text.strip()
    if not 2 <= len(query) <= 80:
        await message.answer("Введите от 2 до 80 символов ника, тега или ID.")
        return
    with Database() as db:
        results = db.search_bot_users(query, limit=20)
    await state.clear()
    temp_data.setdefault(message.from_user.id, {})['bot_user_last_query'] = query
    if not results:
        await message.answer(
            "❌ По запросу ничего не найдено.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🔎 Искать ещё", callback_data="admin_user_search_again")]
            ])
        )
        return
    rows = []
    description = []
    for idx, p in enumerate(results, 1):
        synthetic = is_synthetic_no_id(p.user_id)
        real_id = abs(p.user_id)
        profile_no = "🚫" if synthetic else "②" if p.user_id < 0 else "①"
        shown_id = p.user_id if synthetic else real_id
        description.append(
            f"{idx}. {profile_no} {sanitize_text(p.game_nickname or p.name)} "
            f"— тег {sanitize_text(p.game_tag or '—')} "
            f"(ID {shown_id})"
        )
        rows.append([InlineKeyboardButton(
            text=f"👤 {profile_no} {(p.game_nickname or p.name or str(shown_id))[:30]}",
            callback_data=(f"admin_directory_delete:{real_id}:0" if synthetic
                           else f"admin_user_view_{real_id}")
        )])
    rows.append([InlineKeyboardButton(text="🔎 Искать ещё", callback_data="admin_user_search_again")])
    await message.answer(
        "🔎 *НАЙДЕНО* (до 20 результатов)\n\n" + "\n".join(description),
        parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows)
    )


@router.callback_query(F.data == "admin_user_search_again")
async def admin_bot_users_search_again(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("Доступ запрещён", show_alert=True)
        return
    await state.set_state(AdminStates.waiting_bot_user_search)
    await callback.message.answer("🔎 Введите ник, тег, @username или Telegram ID:")
    await callback.answer()


@router.message(F.text == "⛔ Заблокированные")
async def admin_bot_users_blocked_list(message: Message):
    if not is_admin(message.from_user.id):
        return
    with Database() as db:
        bans = db.get_blocked_users(limit=40)
    if not bans:
        await message.answer("✅ Заблокированных пользователей нет.")
        return
    lines = ["⛔ *ЗАБЛОКИРОВАННЫЕ ПОЛЬЗОВАТЕЛИ*"]
    rows = []
    for record in bans:
        lines.append(f"• Telegram ID: `{record.user_id}`")
        rows.append([InlineKeyboardButton(
            text=f"🔓 Управление {record.user_id}",
            callback_data=f"admin_user_view_{record.user_id}"
        )])
    await message.answer(
        "\n".join(lines), parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows)
    )


@router.callback_query(F.data.startswith("admin_user_view_"))
async def admin_bot_user_view(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Доступ запрещён", show_alert=True)
        return
    try:
        user_id = int(callback.data.rsplit("_", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Некорректный ID", show_alert=True)
        return
    if user_id <= 0:
        await callback.answer("Некорректный ID", show_alert=True)
        return
    with Database() as db:
        main = db.get_participant(user_id)
        second = db.get_second_profile(user_id)
        blocked = db.is_user_blocked(user_id)
    if not (main or second or blocked):
        await callback.answer("Профиль удалён или не найден.", show_alert=True)
        return
    sections = [f"👤 *ПОЛЬЗОВАТЕЛЬ SCM*\n🆔 ID: `{user_id}`"]
    for number, p in ((1, main), (2, second)):
        if not p:
            continue
        sections.append(
            f"\n*Профиль №{number}*\n"
            f"Имя: {sanitize_text(p.name)}\n"
            f"Ник: {sanitize_text(p.game_nickname or '—')}\n"
            f"Тег: {sanitize_text(p.game_tag or '—')}\n"
            f"Роль: {p.role.value if p.role else 'pending'}"
        )
    sections.append("\n⛔ *ЗАБЛОКИРОВАН*" if blocked else "\n✅ *Доступ разрешён*")
    action = "unblock" if blocked else "block"
    rows = [
        [InlineKeyboardButton(
            text="🔓 Разблокировать" if blocked else "⛔ Заблокировать",
            callback_data=f"admin_user_action_{action}_{user_id}"
        )],
        [InlineKeyboardButton(text="🗑 Удалить из базы бота",
                              callback_data=f"admin_user_action_delete_{user_id}")],
        [InlineKeyboardButton(text="🔎 Поиск", callback_data="admin_user_search_again")],
    ]
    await send_callback_with_background(
        callback, "\n".join(sections),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="Markdown"
    )
    await callback.answer()


@router.callback_query(F.data.startswith("admin_user_action_"))
async def admin_bot_user_action_warning(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Доступ запрещён", show_alert=True)
        return
    try:
        action, id_text = callback.data[len("admin_user_action_"):].rsplit("_", 1)
        user_id = int(id_text)
    except (ValueError, IndexError):
        await callback.answer("Некорректный запрос", show_alert=True)
        return
    if action not in ("block", "unblock", "delete") or user_id <= 0:
        await callback.answer("Некорректный запрос", show_alert=True)
        return
    if user_id == callback.from_user.id or is_admin(user_id):
        await callback.answer("Нельзя изменять доступ администратора или себя.", show_alert=True)
        return
    labels = {
        "block": "заблокировать доступ к SCM боту и Clicker",
        "unblock": "разблокировать доступ к SCM боту и Clicker",
        "delete": "УДАЛИТЬ регистрацию, оба профиля, ник/тег и текущие заявки в двух сборах"
    }
    extra = (
        "\n\nУдаление необратимо. Исторические финансовые архивы, бэкапы, баллы группы "
        "и прогресс Clicker останутся. Заблокированный пользователь после удаления "
        "останется заблокированным."
        if action == "delete" else ""
    )
    await send_callback_with_background(
        callback,
        f"⚠️ *ПОДТВЕРЖДЕНИЕ*\n\nID `{user_id}`\nДействие: {labels[action]}{extra}",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Подтвердить", callback_data=f"admin_user_confirm_{action}_{user_id}")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data=f"admin_user_view_{user_id}")]
        ])
    )
    await callback.answer()


def _sync_clicker_ban(user_id: int, blocked: bool):
    """Synchronize SCM bot ban to the separate local Clicker DB."""
    from clicker_api import SessionLocal as ClickerSessionLocal, ClickerAccount
    session = ClickerSessionLocal()
    try:
        acc = session.query(ClickerAccount).filter_by(user_id=user_id).first()
        if not acc and blocked:
            acc = ClickerAccount(user_id=user_id)
            session.add(acc)
        if acc:
            acc.banned = blocked
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@router.callback_query(F.data.startswith("admin_user_confirm_"))
async def admin_bot_user_action_confirm(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("Доступ запрещён", show_alert=True)
        return
    try:
        action, id_text = callback.data[len("admin_user_confirm_"):].rsplit("_", 1)
        user_id = int(id_text)
    except (ValueError, IndexError):
        await callback.answer("Некорректный запрос", show_alert=True)
        return
    if action not in ("block", "unblock", "delete") or user_id <= 0:
        await callback.answer("Некорректный запрос", show_alert=True)
        return
    if user_id == callback.from_user.id or is_admin(user_id):
        await callback.answer("Нельзя изменять доступ администратора или себя.", show_alert=True)
        return
    try:
        with Database() as db:
            if action == "delete":
                cleanup_refs = _nickname_registration_cleanup_refs(db, user_id)
                success, old_post = db.delete_user_registration(user_id)
            else:
                cleanup_refs = []
                success = db.set_user_blocked(user_id, callback.from_user.id, action == "block")
                old_post = None
    except Exception as exc:
        logger.exception("Admin bot user action failed: %s", exc)
        await callback.answer("Ошибка базы SCM. Изменения не завершены.", show_alert=True)
        return
    clicker_warning = ""
    if action in ("block", "unblock"):
        try:
            _sync_clicker_ban(user_id, action == "block")
        except Exception:
            logger.exception("Clicker ban sync failed for %s", user_id)
            clicker_warning = "\n⚠️ Clicker не удалось синхронизировать. Проверьте Clicker отдельно."
    elif success:
        if old_post and get_nickname_chat_id():
            cleanup_refs.append((get_nickname_chat_id(), old_post))
        await _delete_nickname_message_refs(callback.bot, cleanup_refs)
        try:
            await update_party_slots_message(callback.bot)
        except Exception as exc:
            logger.warning("Не удалось обновить места после удаления: %s", exc)
    text = (
        ("✅ Регистрация пользователя удалена." if success else "Пользователь уже отсутствует в базе.")
        if action == "delete" else
        ("⛔ Пользователь заблокирован." if action == "block" else "✅ Пользователь разблокирован.")
    )
    await send_callback_with_background(
        callback, f"{text}\n🆔 `{user_id}`{clicker_warning}",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="👤 Карточка", callback_data=f"admin_user_view_{user_id}")],
            [InlineKeyboardButton(text="🔎 Новый поиск", callback_data="admin_user_search_again")]
        ])
    )
    await callback.answer()


def build_guests_menu_text() -> str:
    with Database() as db:
        guests = db.get_participants_by_role(ParticipantRole.GUEST)

        text = "🎲 *УПРАВЛЕНИЕ ГОСТЯМИ SCM PARTY* 🎲\n"
        text += "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        text += f"👥 *Текущие гости:* {len(guests)}\n\n"

        if guests:
            text += "🎲 *Список гостей SCM:*\n"
            for i, g in enumerate(guests, 1):
                text += f"{i}. {sanitize_text(g.name)}"
                if g.username:
                    text += f" (@{sanitize_text(g.username)})"
                text += "\n"
        else:
            text += "❌ Нет гостей SCM\n\n"

        text += "━━━━━━━━━━━━━━━━━━━━━━\n"
        text += "💡 Гости выбираются *только рандомайзером* (/guests)"
    return text

@router.message(F.text == "🎲 Гости SCM")
async def handle_admin_guests_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    real_user_id = message.from_user.id
    temp_data.setdefault(real_user_id, {})['admin_back_target'] = 'manage_users'
    sent = await message.answer(build_guests_menu_text(), reply_markup=Keyboards.admin_guests_reply(), parse_mode="Markdown")
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

@router.message(F.text == "🗑 Удалить гостя")
async def handle_admin_remove_guest_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, admin_remove_guest)

@router.message(F.text == "🎲 Запустить рандомайзер")
async def handle_admin_guest_run_randomizer_btn(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, admin_guest_run_randomizer, state)

@router.message(F.text == "📋 Предварительный список гостей")
async def handle_guest_preliminary_list_picker(message: Message):
    if not is_admin(message.from_user.id):
        return
    await prompt_collection_slot(message, "guests")


async def handle_guest_preliminary_list_btn(message: Message):
    """Для админов, которые запускают свой ВНЕШНИЙ рандомайзер (не встроенный
    в бота) - показывает кандидатов (нажавших "🎲 Хочу быть гостем") с ником и
    тегом, чтобы скопировать список, прогнать его снаружи, а победителей
    вставить обратно через "✍️ Вставить список гостей"."""
    if not is_admin(message.from_user.id):
        return
    real_user_id = message.from_user.id
    with Database() as db:
        candidates = [p for p in db.get_participants_by_role(ParticipantRole.PENDING) if p.is_guest]
        max_guest = get_max_guest()
        current_guest_count = len(db.get_participants_by_role(ParticipantRole.GUEST))

    if not candidates:
        await message.answer("Пока никто не нажал «🎲 Хочу быть гостем» - список пуст.")
        return

    lines = [
        "📋 *ПРЕДВАРИТЕЛЬНЫЙ СПИСОК ГОСТЕЙ*",
        "━━━━━━━━━━━━━━━━━━━━━━",
        "",
        f"Кандидатов: {len(candidates)}",
        f"Мест для гостей: {max_guest - current_guest_count} свободно из {max_guest}",
        "",
    ]
    for i, p in enumerate(candidates, 1):
        nick = sanitize_text(p.game_nickname) if p.game_nickname else "—"
        tag = sanitize_text(p.game_tag) if p.game_tag else "—"
        lines.append(f"{i}. {nick} | {tag}")
    lines.append("")
    lines.append(
        "Скопируйте список, прогоните в своём рандомайзере, а победителей "
        "пришлите через «✍️ Вставить список гостей» - по одному *тегу* на строку."
    )

    sent = await message.answer("\n".join(lines), parse_mode="Markdown")
    # Запоминаем id этого сообщения - удалим его, как только победители будут
    # успешно вставлены, чтобы устаревший черновик списка не висел в чате.
    with Database() as db:
        db.set_setting(f'guest_prelist_msg_{real_user_id}', str(sent.message_id))

@router.message(F.text == "✍️ Вставить список гостей")
async def handle_guest_winners_paste_btn(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await message.answer(
        "✍️ Пришлите теги победителей - *по одному тегу на строку* "
        "(ровно как во втором столбце предварительного списка):",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_guest_winners_paste)

@router.message(AdminStates.waiting_guest_winners_paste)
async def process_guest_winners_paste(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    if message.text in KNOWN_MENU_BUTTON_TEXTS:
        await state.clear()
        return

    tags = [line.strip() for line in (message.text or "").split("\n") if line.strip()]
    if not tags:
        await message.answer("❌ Пусто. Пришлите хотя бы один тег, по одному на строку:")
        return

    real_user_id = message.from_user.id
    with Database() as db:
        max_guest = get_max_guest()
        current_guest_count = len(db.get_participants_by_role(ParticipantRole.GUEST))
        free_slots = max_guest - current_guest_count

        matched, not_found, not_eligible = [], [], []
        seen_ids = set()
        for tag in tags:
            p = db.get_participant_by_tag(tag)
            if not p:
                not_found.append(tag)
            elif p.role != ParticipantRole.PENDING or not p.is_guest:
                not_eligible.append(tag)
            elif p.user_id in seen_ids:
                continue
            else:
                matched.append(p)
                seen_ids.add(p.user_id)

    if not matched:
        await message.answer(
            "❌ Ни один тег не совпал с кандидатом в PENDING+«хочу быть гостем». "
            "Проверьте список и пришлите заново (или «🔙 Назад», чтобы отменить):"
        )
        return

    if len(matched) > free_slots:
        await message.answer(
            f"❌ Свободных мест для гостей: {free_slots}, а в списке {len(matched)} "
            "совпавших - уберите лишних и пришлите список заново."
        )
        return

    confirmed = []
    with Database() as db:
        for p in matched:
            try:
                db.assign_primary_guest(p.user_id)
            except ValueError:
                continue
            confirmed.append(p)
        if confirmed:
            db.set_setting('randomizer_triggered', '1')
    matched = confirmed

    for p in matched:
        try:
            await message.bot.send_message(
                resolve_chat_id(p.user_id),
                "🎉 *ПОЗДРАВЛЯЕМ!*\n\n"
                "Вы стали гостем SCM Party! 🎲\n"
                f"📅 {get_party_date()}\n\n"
                "🔥 Ждём вас на вечеринке!",
                parse_mode="Markdown"
            )
        except Exception as e:
            logger.warning(f"Не удалось уведомить гостя {p.user_id} (ручной список): {e}")

    await state.clear()

    # Убираем черновик предварительного списка, раз победители уже вставлены -
    # он своё отслужил.
    with Database() as db:
        prelist_msg_id = db.get_setting(f'guest_prelist_msg_{real_user_id}', '')
        if prelist_msg_id:
            db.set_setting(f'guest_prelist_msg_{real_user_id}', '')
    if prelist_msg_id:
        try:
            await message.bot.delete_message(message.chat.id, int(prelist_msg_id))
        except Exception:
            pass

    summary = f"✅ *Назначено гостей: {len(matched)}*\n"
    for i, p in enumerate(matched, 1):
        summary += f"{i}. {sanitize_text(p.name)}\n"
    if not_found:
        summary += f"\n⚠️ Не найдено по тегу: {', '.join(sanitize_text(t) for t in not_found)}"
    if not_eligible:
        summary += f"\n⚠️ Найдено, но не подходят (уже не в ожидании / не нажимали «хочу быть гостем»): {', '.join(sanitize_text(t) for t in not_eligible)}"
    await message.answer(summary, parse_mode="Markdown")
    await update_party_slots_message(message.bot)

@router.message(F.text == "🧾 Неподтверждённые чеки")
async def handle_admin_pending_receipts_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, admin_pending_receipts)

async def clear_previous_tab_after(message: Message, user_id: int, sent_message_id):
    """Безопасная версия clear_previous_tab: удаляет ПРЕДЫДУЩЕЕ сообщение
    вкладки ПОСЛЕ отправки нового, а не до.

    БАГ, который это чинит: старый порядок был "удалить старое -> отправить
    новое" - на короткий момент между этими двумя шагами в чате не остаётся
    ни одного сообщения с reply-клавиатурой, и Telegram-клиент в этот момент
    сворачивает кастомную клавиатуру снизу обратно в обычную текстовую
    клавиатуру телефона - при частом листании страниц (как в "Посмотреть
    активность") это было хорошо заметно и раздражало. Здесь порядок
    обратный: старые id вычитываются из настроек ДО того как track_tab_messages
    перезапишет их новым id, новое сообщение уже отправлено (и уже видимо на
    экране с рабочей клавиатурой) - и только потом удаляется старое.

    sent_message_id принимает как один id, так и список id (например список
    участников, порезанный на несколько сообщений через send_long_text)."""
    new_ids = [int(i) for i in (sent_message_id if isinstance(sent_message_id, list) else [sent_message_id])]
    old_ids = _last_tab_messages.get(int(user_id), [])
    _last_tab_messages[int(user_id)] = new_ids
    if not old_ids:
        return
    for mid in old_ids:
        if mid not in new_ids:
            try:
                await message.bot.delete_message(message.chat.id, int(mid))
            except Exception:
                pass

@router.message(F.text == "👥 Активность пользователей")
async def handle_admin_activity_view_btn(message: Message):
    """Раньше открывался через адаптер (_admin_open_via_message) с исходной
    инлайн-клавиатурой экрана. Сам этот уровень - тоже статичный фиксированный
    список из 5 пунктов (не список с ID), поэтому переведён на reply-кнопки
    как и остальные такие разделы."""
    if not is_admin(message.from_user.id):
        return
    real_user_id = message.from_user.id
    temp_data.setdefault(real_user_id, {})['admin_back_target'] = 'manage_users'
    chat_id = get_welcome_chat_id()
    if not chat_id:
        sent = await message.answer(
            "👥 *АКТИВНОСТЬ ПОЛЬЗОВАТЕЛЕЙ ГРУППЫ*\n\n❌ Группа не привязана (Привязка к группе).",
            reply_markup=Keyboards.admin_manage_users_reply(),
            parse_mode="Markdown"
        )
        await clear_previous_tab_after(message, real_user_id, sent.message_id)
        return
    text, _ = get_activity_stats(chat_id)
    enabled = get_activity_module_enabled()
    sent = await message.answer(text, reply_markup=Keyboards.admin_activity_reply(enabled, is_checkin_gate_enabled()), parse_mode="Markdown")
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

@router.message(F.text == "♻️ Сбросить активность")
async def handle_activity_reset_btn(message: Message):
    """Полный сброс трекинга активности (обычные сообщения + чек-ины
    "Я здесь") - с подтверждением, т.к. действие необратимое. Сама привязка
    группы, лимиты и остальные настройки бота не трогаются - сбрасывается
    только накопленная статистика активности."""
    if not is_admin(message.from_user.id):
        return
    chat_id = get_welcome_chat_id()
    if not chat_id:
        await message.answer("❌ Группа не привязана - сбрасывать нечего.")
        return

    with Database() as db:
        tracked_count = len(db.get_all_chat_members_activity(chat_id))

    await message.answer(
        "⚠️ *СБРОС АКТИВНОСТИ*\n\n"
        f"Сейчас отслеживается: *{tracked_count}* участников.\n\n"
        "Будет удалена ВСЯ история активности - и обычные сообщения, и "
        "чек-ины «Я здесь». С завтрашнего дня счётчики «N/7 дней активен» "
        "начнут копиться заново с нуля.\n\n"
        "Это необратимо. Продолжить?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Да, сбросить", callback_data="activity_reset_confirm")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="activity_reset_cancel")],
        ]),
        parse_mode="Markdown"
    )

@router.callback_query(F.data == "activity_reset_confirm")
async def activity_reset_confirm(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    chat_id = get_welcome_chat_id()
    if not chat_id:
        await callback.answer("❌ Группа не привязана", show_alert=True)
        return

    with Database() as db:
        deleted = db.reset_group_activity(chat_id)
        # Дата последнего чек-ина тоже сбрасывается - иначе "сегодняшний пост
        # уже был" (last_checkin_post_date) помешал бы watchdog'у опубликовать
        # новую кнопку "Я здесь" сразу после сброса, до завтра.
        db.set_setting('last_checkin_post_date', '')
        db.set_setting('last_checkin_message_id', '')

    try:
        await safe_edit_text(
            callback.message,
            f"✅ *Активность сброшена.*\n\nУдалено из трекинга: {deleted} участников. "
            "Статистика начинает копиться заново.",
            parse_mode="Markdown"
        )
    except Exception:
        pass
    await callback.answer("✅ Сброшено")

@router.callback_query(F.data == "activity_reset_cancel")
async def activity_reset_cancel(callback: CallbackQuery):
    try:
        await safe_edit_text(callback.message, "❌ Отменено, активность не тронута.")
    except Exception:
        pass
    await callback.answer()

def build_activity_list_text(chat_id: int, page: int) -> tuple:
    """Текст страницы "Посмотреть активность" - общая логика для старого
    инлайн-пути (render_activity_list, всё ещё доступен через давние "Назад"
    с более глубоких экранов) и нового reply-driven показа ниже, чтобы не
    дублировать форматирование в двух местах. Показывает ФАКТ нажатия кнопки
    "☀️ Я здесь" - раньше рядом показывалось ещё и "активен X/Y дн." по
    любому сообщению вообще, что сбивало с толку (выглядело так, будто
    отметились все, кто хоть что-то написал в группе, даже без нажатия
    кнопки) - убрано."""
    _, all_members = get_activity_stats(chat_id)
    now = now_local()  # БАГ: раньше datetime.now() - серверное (UTC) время, не московское
    period_days = config.ACTIVITY_INACTIVITY_DAYS
    since_date_str = (now - timedelta(days=period_days - 1)).strftime('%Y-%m-%d')
    today_str = now.strftime('%Y-%m-%d')

    with Database() as db:
        checkin_days_map = db.get_checkin_days_by_user(chat_id, since_date_str)
        today_checkin_ids = db.get_today_checkin_user_ids(chat_id, today_str)

    total_pages = max(1, (len(all_members) + ACTIVITY_PAGE_SIZE - 1) // ACTIVITY_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    chunk = all_members[page * ACTIVITY_PAGE_SIZE: page * ACTIVITY_PAGE_SIZE + ACTIVITY_PAGE_SIZE]

    lines = ["☀️ *ОТМЕТКИ «Я ЗДЕСЬ» - ПРОСМОТР*", "━━━━━━━━━━━━━━━━━━━━━━", ""]
    if not chunk:
        lines.append("_Пока никто не отслеживается._")
    else:
        for i, m in enumerate(chunk, page * ACTIVITY_PAGE_SIZE + 1):
            label = f"@{m.username}" if m.username else m.full_name
            checkin_days = checkin_days_map.get(m.user_id, 0)
            today_mark = "✅ отметился сегодня" if m.user_id in today_checkin_ids else "❌ не отметился сегодня"
            lines.append(
                f"{i}. {sanitize_text(label)} — {today_mark}, "
                f"всего отметок: {checkin_days}/{period_days} дн."
            )
    return "\n".join(lines), page, total_pages

async def show_activity_list_reply(message: Message, real_user_id: int, page: int):
    """Reply-driven показ "Посмотреть активность" - БЕЗ единой инлайн-кнопки:
    сам список - чистый текст, листание и "Назад" - кнопками снизу. Текущая
    страница хранится в temp_data (reply-кнопки не умеют нести номер страницы
    в себе, в отличие от инлайн callback_data). Предыдущее сообщение экрана
    удаляется ПОСЛЕ показа следующего (clear_previous_tab_after) - иначе при
    частом листании чат бота забивался бы страницами И сворачивалась клавиатура
    (см. docstring clear_previous_tab_after)."""
    chat_id = get_welcome_chat_id()
    if not chat_id:
        sent = await message.answer("❌ Группа не привязана", reply_markup=Keyboards.admin_activity_reply(get_activity_module_enabled(), is_checkin_gate_enabled()))
        await clear_previous_tab_after(message, real_user_id, sent.message_id)
        return

    text, page, total_pages = build_activity_list_text(chat_id, page)
    temp_data.setdefault(real_user_id, {})['activity_list_page'] = page
    temp_data[real_user_id]['admin_back_target'] = 'activity_menu'
    keyboard = Keyboards.admin_activity_list_nav_reply(page, total_pages)
    sent = await message.answer(text, reply_markup=keyboard, parse_mode="Markdown")
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

def build_activity_split_list_text(chat_id: int, want_active: bool, page: int) -> tuple:
    """Разбивает отслеживаемых на "отметился хотя бы раз за период" и
    "вообще ни разу" - раздельными списками. Каждая запись - КЛИКАБЕЛЬНАЯ
    ссылка на профиль человека (тап открывает аккаунт, можно сразу
    написать) - НЕ то же самое, что копируемый `код` (Telegram не даёт
    совместить оба поведения на одном куске текста, а тут явно попросили
    именно переход в профиль, а не копирование). Для тех, у кого есть
    username - обычное авто-распознаваемое упоминание "@ник". Для тех, у
    кого username нет - ссылка по ID (tg://user?id=...) с именем как
    текстом - работает даже без username.

    БАГ, который это чинит: пробовали разбивку ПО КАЖДОМУ дню периода с
    конкретной датой (✅/❌ на каждое число) - оказалось лишним, слишком
    длинно на каждого человека. Вернули компактный вид - просто итоговый
    счётчик "N/7 дн." одной строкой на человека, без перечисления дат."""
    _, all_members = get_activity_stats(chat_id)
    now = now_local()
    period_days = config.ACTIVITY_INACTIVITY_DAYS
    since_date_str = (now - timedelta(days=period_days - 1)).strftime('%Y-%m-%d')

    with Database() as db:
        checkin_days_map = db.get_checkin_days_by_user(chat_id, since_date_str)

    if want_active:
        members = [m for m in all_members if checkin_days_map.get(m.user_id, 0) > 0]
        title = "✅ ОТМЕТИЛИСЬ ХОТЯ БЫ РАЗ"
    else:
        members = [m for m in all_members if checkin_days_map.get(m.user_id, 0) == 0]
        title = "❌ НЕ ОТМЕТИЛИСЬ НИ РАЗУ"

    total_pages = max(1, (len(members) + ACTIVITY_PAGE_SIZE - 1) // ACTIVITY_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    chunk = members[page * ACTIVITY_PAGE_SIZE: page * ACTIVITY_PAGE_SIZE + ACTIVITY_PAGE_SIZE]

    lines = [title, "━━━━━━━━━━━━━━━━━━━━━━", "", f"Всего: {len(members)}, период {period_days} дн.", ""]
    if not chunk:
        lines.append("_Пусто._")
    else:
        for i, m in enumerate(chunk, page * ACTIVITY_PAGE_SIZE + 1):
            if m.username:
                clickable = f"@{sanitize_text(m.username)}"
            else:
                # БАГ, который это чинит: если у человека пустое full_name
                # (бывает у некоторых старых/синтетических записей) -
                # получалась ссылка вида "[](tg://user?id=...)" с ПУСТЫМ
                # текстом - Telegram такое либо не рендерит кликабельным,
                # либо показывает как попало. Подстраховка - если имени нет,
                # текстом ссылки ставим сам ID, тогда кликабельно в любом случае.
                link_text = sanitize_text(m.full_name) if m.full_name else str(m.user_id)
                clickable = f"[{link_text}](tg://user?id={m.user_id})"
            days = checkin_days_map.get(m.user_id, 0)
            mark = "✅" if days > 0 else "❌"
            lines.append(f"{i}. {clickable} — {mark} {days}/{period_days} дн.")
    return "\n".join(lines), page, total_pages

async def show_activity_active_list_reply(message: Message, real_user_id: int, page: int):
    chat_id = get_welcome_chat_id()
    if not chat_id:
        sent = await message.answer("❌ Группа не привязана", reply_markup=Keyboards.admin_activity_reply(get_activity_module_enabled(), is_checkin_gate_enabled()))
        await clear_previous_tab_after(message, real_user_id, sent.message_id)
        return

    text, page, total_pages = build_activity_split_list_text(chat_id, True, page)
    temp_data.setdefault(real_user_id, {})['activity_active_list_page'] = page
    temp_data[real_user_id]['admin_back_target'] = 'activity_active_list'
    keyboard = Keyboards.admin_activity_list_nav_reply(page, total_pages)
    sent = await message.answer(text, reply_markup=keyboard, parse_mode="Markdown")
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

async def show_activity_inactive_list_reply(message: Message, real_user_id: int, page: int):
    chat_id = get_welcome_chat_id()
    if not chat_id:
        sent = await message.answer("❌ Группа не привязана", reply_markup=Keyboards.admin_activity_reply(get_activity_module_enabled(), is_checkin_gate_enabled()))
        await clear_previous_tab_after(message, real_user_id, sent.message_id)
        return

    text, page, total_pages = build_activity_split_list_text(chat_id, False, page)
    temp_data.setdefault(real_user_id, {})['activity_inactive_list_page'] = page
    temp_data[real_user_id]['admin_back_target'] = 'activity_inactive_list'
    keyboard = Keyboards.admin_activity_list_nav_reply(page, total_pages)
    sent = await message.answer(text, reply_markup=keyboard, parse_mode="Markdown")
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

@router.message(F.text == "✅ Список отметившихся")
async def handle_admin_activity_active_list_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    await show_activity_active_list_reply(message, message.from_user.id, 0)

@router.message(F.text == "❌ Список НЕ отметившихся")
async def handle_admin_activity_inactive_list_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    await show_activity_inactive_list_reply(message, message.from_user.id, 0)

async def _open_activity_delmenu_page0(callback: CallbackQuery):
    await render_activity_delmenu(callback, 0)

@router.message(F.text == "📊 Посмотреть активность")
async def handle_admin_activity_list_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    await show_activity_list_reply(message, message.from_user.id, 0)

# Реестр постранично листаемых reply-экранов: admin_back_target -> (функция
# показа страницы, ключ в temp_data с текущим номером страницы). Кнопки
# "◀️ Пред"/"След ▶️" - общий текст на нескольких экранах (нет своего
# callback_data, в отличие от инлайна) - единый хендлер ниже сам решает,
# какой именно экран сейчас листают, по temp_data['admin_back_target'].
#
# ВАЖНО: у каждого экрана - СВОЙ admin_back_target и свой ключ страницы, даже
# если они открываются из одного и того же подменю ("📊 Посмотреть
# активность"/"✅ Список отметившихся"/"❌ Список НЕ отметившихся" все живут в
# "Активность пользователей"). Если бы у двух РАЗНЫХ экранов оказался ОДИН
# admin_back_target - "◀️ Пред"/"След ▶️" начали бы листать не тот список,
# что открыт на самом деле.
PAGINATED_LIST_RENDERERS = {
    'activity_menu': (show_activity_list_reply, 'activity_list_page'),
    'activity_active_list': (show_activity_active_list_reply, 'activity_active_list_page'),
    'activity_inactive_list': (show_activity_inactive_list_reply, 'activity_inactive_list_page'),
    'pending_users_list': (show_pending_users_list_reply, 'pending_users_page'),
    'telegram_directory': (lambda message, uid, page: show_admin_bot_directory_reply(message, uid, "telegram", page), 'telegram_directory_page'),
    'no_registration_directory': (lambda message, uid, page: show_admin_bot_directory_reply(message, uid, "no_registration", page), 'no_registration_directory_page'),
    'plus_system_menu': (show_plus_list_reply, 'plus_list_page'),
}

@router.message(F.text.in_({"◀️ Пред", "След ▶️"}))
async def handle_admin_paginated_list_nav_btn(message: Message):
    real_user_id = message.from_user.id
    if not is_admin(real_user_id):
        return
    target = temp_data.get(real_user_id, {}).get('admin_back_target')
    entry = PAGINATED_LIST_RENDERERS.get(target)
    if not entry:
        # Кнопка "молчит", если сейчас не на одном из листаемых экранов -
        # а не открывает случайно чужой список.
        return
    render_fn, page_key = entry
    current_page = temp_data.get(real_user_id, {}).get(page_key, 0)
    new_page = current_page - 1 if message.text == "◀️ Пред" else current_page + 1
    await render_fn(message, real_user_id, new_page)

@router.message(F.text == "🗑 Удалить вручную")
async def handle_admin_activity_delmenu_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, _open_activity_delmenu_page0)

@router.message(F.text.in_({"🔴 Выключить модуль", "🟢 Включить модуль"}))
async def handle_admin_activity_toggle_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    real_user_id = message.from_user.id
    new_state = not get_activity_module_enabled()
    set_activity_module_enabled(new_state)
    temp_data.setdefault(real_user_id, {})['admin_back_target'] = 'manage_users'
    chat_id = get_welcome_chat_id()
    if not chat_id:
        sent = await message.answer(f"✅ Модуль {'включён' if new_state else 'выключен'}", reply_markup=Keyboards.admin_activity_reply(new_state, is_checkin_gate_enabled()))
        await clear_previous_tab_after(message, real_user_id, sent.message_id)
        return
    text, _ = get_activity_stats(chat_id)
    sent = await message.answer(text, reply_markup=Keyboards.admin_activity_reply(new_state, is_checkin_gate_enabled()), parse_mode="Markdown")
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

@router.message(F.text.in_({"🔒 Включить барьер до отметки", "🔓 Выключить барьер до отметки"}))
async def handle_checkin_gate_toggle_btn(message: Message):
    """Отдельный тумблер от самого модуля активности - можно вести отметки
    без жёсткого барьера (только статистика), а можно с ним."""
    if not is_admin(message.from_user.id):
        return
    real_user_id = message.from_user.id
    new_state = not is_checkin_gate_enabled()
    with Database() as db:
        db.set_setting('checkin_gate_enabled', '1' if new_state else '0')
    temp_data.setdefault(real_user_id, {})['admin_back_target'] = 'manage_users'
    chat_id = get_welcome_chat_id()
    if not chat_id:
        sent = await message.answer(
            f"{'🔒 Барьер включён' if new_state else '🔓 Барьер выключен'}",
            reply_markup=Keyboards.admin_activity_reply(get_activity_module_enabled(), new_state)
        )
        await clear_previous_tab_after(message, real_user_id, sent.message_id)
        return
    text, _ = get_activity_stats(chat_id)
    sent = await message.answer(text, reply_markup=Keyboards.admin_activity_reply(get_activity_module_enabled(), new_state), parse_mode="Markdown")
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

@router.message(F.text == "🔄 Проверить сейчас")
async def handle_admin_activity_refresh_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    real_user_id = message.from_user.id
    await message.answer("⏳ Проверяю...")
    await maybe_run_inactivity_check(message.bot)
    chat_id = get_welcome_chat_id()
    if not chat_id:
        return
    temp_data.setdefault(real_user_id, {})['admin_back_target'] = 'manage_users'
    text, _ = get_activity_stats(chat_id)
    enabled = get_activity_module_enabled()
    sent = await message.answer(text, reply_markup=Keyboards.admin_activity_reply(enabled, is_checkin_gate_enabled()), parse_mode="Markdown")
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

async def _render_back_activity_menu(message: Message, real_user_id: int):
    temp_data.setdefault(real_user_id, {})['admin_back_target'] = 'manage_users'
    chat_id = get_welcome_chat_id()
    if not chat_id:
        sent = await message.answer(
            "👥 *АКТИВНОСТЬ ПОЛЬЗОВАТЕЛЕЙ ГРУППЫ*\n\n❌ Группа не привязана (Привязка к группе).",
            reply_markup=Keyboards.admin_manage_users_reply(),
            parse_mode="Markdown"
        )
    else:
        text, _ = get_activity_stats(chat_id)
        enabled = get_activity_module_enabled()
        sent = await message.answer(text, reply_markup=Keyboards.admin_activity_reply(enabled, is_checkin_gate_enabled()), parse_mode="Markdown")
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

async def _render_back_manage_users(message: Message, real_user_id: int):
    sent = await message.answer(build_manage_users_menu_text(), reply_markup=Keyboards.admin_manage_users_reply(), parse_mode="Markdown")
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

async def _render_back_manage_users_users(message: Message, real_user_id: int):
    # БАГ, который это чинит: раньше эта функция не обновляла admin_back_target -
    # он оставался тем, что выставил дочерний экран ("pending_users_list"),
    # поэтому СЛЕДУЮЩЕЕ нажатие "Назад" здесь же просто перерисовывало этот
    # же самый экран заново вместо перехода на уровень выше ("manage_users").
    # Выглядело так, будто кнопка "Назад" вообще перестаёт работать после
    # первого нажатия.
    temp_data.setdefault(real_user_id, {})['admin_back_target'] = 'manage_users'
    sent = await message.answer(
        "👤 *УПРАВЛЕНИЕ ПОЛЬЗОВАТЕЛЯМИ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "👥 Пользователи бота - реальные Telegram ID, оба профиля, ник и тег, листание и удаление\n"
        "🚫 Без регистрации - созданные админами игроки без Telegram ID, ник/тег и отдельное удаление\n"
        "🔎 Поиск по нику/тегу - все роли, два игровых профиля, блокировка и удаление\n"
        "⛔ Заблокированные - список банов и разблокировка\n"
        "🗑 Удаление участников - список всех участников с возможностью удаления",
        reply_markup=Keyboards.admin_manage_users_users_reply(), parse_mode="Markdown"
    )
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

async def _render_back_manage_scm(message: Message, real_user_id: int):
    sent = await message.answer(build_manage_scm_menu_text(), reply_markup=Keyboards.admin_manage_scm_reply(), parse_mode="Markdown")
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

async def _render_back_scm_settings(message: Message, real_user_id: int):
    # См. тот же баг и комментарий у _render_back_manage_users_users выше -
    # без этого сброса именно этот экран (он реально имеет собственную кнопку
    # "🔙 Назад", в отличие от _render_back_manage_scm/_render_back_danger_zone
    # с "Назад к панели") зацикливался сам на себя после захода через
    # "📊 Настроить пороги" -> "Назад" -> "Назад" ещё раз.
    temp_data.setdefault(real_user_id, {})['admin_back_target'] = 'manage_scm'
    sent = await message.answer(build_scm_settings_text(), reply_markup=Keyboards.admin_scm_settings_reply(), parse_mode="Markdown")
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

async def _render_back_danger_zone(message: Message, real_user_id: int):
    sent = await message.answer(
        build_danger_zone_menu_text(),
        reply_markup=Keyboards.admin_danger_zone_reply(is_super_admin(real_user_id)),
        parse_mode="Markdown"
    )
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

async def _render_back_plus_system_menu(message: Message, real_user_id: int):
    temp_data.setdefault(real_user_id, {})['admin_back_target'] = 'manage_scm'
    chat_id = get_welcome_chat_id()
    if not chat_id:
        sent = await message.answer("❌ Группа не привязана.", reply_markup=Keyboards.admin_plus_system_reply())
        await clear_previous_tab_after(message, real_user_id, sent.message_id)
        return
    with Database() as db:
        totals = db.get_all_plus_totals(chat_id)
    positive = {uid: pts for uid, pts in totals.items() if pts > 0}
    text = (
        "➕ *СИСТЕМА +*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Участники отвечают на чьё-то сообщение буквой «Е»/«E» (кириллица "
        "или латиница, любой регистр) - получателю начисляется +1. Лимит "
        f"на выдачу - {PLUS_DAILY_LIMIT} в день с человека, и не больше "
        "одного раза в сутки одному и тому же получателю. Накопив "
        f"{get_plus_redeem_cost()} - можно обменять на место гостя без очереди "
        "(если в сборе есть гостевые места).\n\n"
        f"👥 С ненулевым балансом: {len(positive)}"
    )
    sent = await message.answer(text, reply_markup=Keyboards.admin_plus_system_reply(), parse_mode="Markdown")
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

async def _render_back_plus_control_menu(message: Message, real_user_id: int):
    temp_data.setdefault(real_user_id, {})['admin_back_target'] = 'danger_zone'
    sent = await message.answer(
        "➕ *УПРАВЛЕНИЕ СИСТЕМОЙ +*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "➕ *Начислить баллы* - выбрать получателей и добавить им баллы вручную.\n\n"
        "➖ *Удалить баллы* - выбрать и списать конкретную сумму (не больше, "
        "чем у человека есть).\n\n"
        "📩 *Заявки на обнуление* - заявки создают админы в «🎛 Управление SCM "
        "вечеринок» -> «➕ Система +» -> «🔄 Обнулить пользователю» - здесь "
        "они ждут вашего решения (принять/отказать). Присылаются и push-"
        "уведомлением сразу при создании - этот экран на случай, если "
        "пропустили.\n\n"
        f"✏️ *Редактор лимита для гостя* - сколько баллов нужно накопить для "
        f"обмена на место гостя без очереди (сейчас: {get_plus_redeem_cost()}).\n\n"
        "💼 *Зарплата админов группы* - назначить админам ежемесячную "
        "зарплату Е-баллами (они исключаются из рейтингов и топ-3).",
        reply_markup=Keyboards.admin_plus_control_reply(),
        parse_mode="Markdown"
    )
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

# Реестр целей кнопки "🔙 Назад" (в отличие от "🔙 Назад к панели", которая
# ВСЕГДА ведёт в корень - эта ведёт на ОДИН уровень вверх, а куда именно,
# зависит от того, с какого именно экрана нажали; см. temp_data['admin_back_target']).
# Добавление новой вложенной статичной страницы = просто новая запись здесь,
# без переписывания самого хендлера "🔙 Назад".
ADMIN_BACK_RENDERERS = {
    'manage_users': _render_back_manage_users,
    'manage_users_users': _render_back_manage_users_users,
    'activity_menu': _render_back_activity_menu,
    'activity_active_list': _render_back_activity_menu,
    'activity_inactive_list': _render_back_activity_menu,
    'manage_scm': _render_back_manage_scm,
    'scm_settings': _render_back_scm_settings,
    'threshold_picker': lambda message, user_id: render_thresholds_slot_picker(message, user_id),
    'payment_picker': lambda message, user_id: render_payment_slot_picker(message, user_id),
    'topup_picker': lambda message, user_id: render_topup_slot_picker(message, user_id),
    'danger_zone': _render_back_danger_zone,
    'pending_users_list': _render_back_manage_users_users,
    'telegram_directory': _render_back_manage_users_users,
    'no_registration_directory': _render_back_manage_users_users,
    'plus_system_menu': _render_back_plus_system_menu,
    'plus_control_menu': _render_back_plus_control_menu,
}

@router.message(F.text == "🔙 Назад")
async def handle_admin_nested_back_btn(message: Message):
    """Единая кнопка "Назад" для ЛЮБОГО уровня вложенности глубже корня -
    куда именно вернуться, решает temp_data['admin_back_target']
    (проставляется при входе на каждый из вложенных экранов). БАГ, который
    это чинит: раньше было несколько разных обработчиков на один и тот же
    текст "🔙 Назад" - при листании страниц "Посмотреть активность" нажатие
    "Назад" уводило не на предыдущий экран, а перепрыгивало выше, потому что
    регистрировался только первый попавшийся хендлер. Теперь один хендлер и
    один реестр целей (ADMIN_BACK_RENDERERS)."""
    real_user_id = message.from_user.id
    if not is_admin(real_user_id):
        return
    target = temp_data.get(real_user_id, {}).get('admin_back_target', 'manage_users')
    render_fn = ADMIN_BACK_RENDERERS.get(target, _render_back_manage_users)
    await render_fn(message, real_user_id)

# ----- "СУПЕР АДМИН ПАНЕЛЬ": 5 ПУНКТОВ -----

@router.message(F.text == "💾 Бэкапы")
async def handle_admin_backups_btn(message: Message):
    if not is_super_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, admin_backups)

@router.message(F.text == "📤 Экспорт SCM")
async def handle_admin_export_btn(message: Message):
    if not is_super_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, admin_export_data)

# The combined exporter is read-only. Import of these ZIP files will be
# available only after a separate maintenance-safe restore implementation.
_combined_backup_export_lock = asyncio.Lock()


@router.message(F.text == "📦 Экспорт SCM + Clicker ZIP")
async def handle_admin_combined_backup_export(message: Message):
    if not is_super_admin(message.from_user.id):
        return
    if message.chat.type != "private":
        await message.answer("⛔ ZIP-резервные копии доступны только в личном чате с ботом.")
        return
    if _combined_backup_export_lock.locked():
        await message.answer("⏳ Другой единый экспорт уже выполняется.")
        return

    async with _combined_backup_export_lock:
        await message.answer(
            "⏳ Создаю ZIP: все таблицы SCM Bot (включая оба сбора) "
            "и согласованный снимок SQLite Clicker. Не пересылайте архив посторонним."
        )
        try:
            from combined_backup import create_combined_backup
            from models import engine as scm_bot_engine
            clicker_url = os.getenv("CLICKER_DATABASE_URL", "sqlite:///data/clicker.db")
            with tempfile.TemporaryDirectory(prefix="scm_telegram_export_") as tmp:
                filename = f"SCM_Bot_Clicker_{datetime.now():%Y%m%d_%H%M%S}.zip"
                path = Path(tmp) / filename
                manifest = await asyncio.to_thread(
                    create_combined_backup, scm_bot_engine, clicker_url, path
                )
                await message.answer_document(
                    FSInputFile(path, filename=filename),
                    caption=(
                        "📦 Единый ZIP-экспорт SCM Bot + SCM Clicker. "
                        f"Таблиц SCM: {len(manifest['bot']['tables'])}. "
                        "Проверены хеши и целостность SQLite. "
                        "Это копии двух БД на близкие моменты времени, "
                        "но НЕ атомарный общий снимок. "
                        "Импорт ZIP пока недоступен; сохраните архив приватно."
                    ),
                    parse_mode=None,
                )
        except Exception:
            logger.exception("Combined SCM Bot + Clicker backup export failed")
            await message.answer(
                "❌ Единый экспорт не удалось завершить. "
                "Данные обоих сборов и Clicker не изменены. "
                "Проверьте доступность SQLite Clicker, место на диске и логи."
            )


def build_group_binding_text() -> str:
    room_chat_id = get_nickname_chat_id()
    room_topic_id = get_nickname_topic_id()
    room_display = f"{room_chat_id}/{room_topic_id}" if room_chat_id else "не привязана"

    welcome_chat_id = get_welcome_chat_id()
    welcome_topic_id = get_welcome_topic_id()
    welcome_display = f"{welcome_chat_id}/{welcome_topic_id}" if welcome_chat_id else "не привязана"

    broadcast_chat_id = get_broadcast_pin_chat_id()
    broadcast_topic_id = get_broadcast_pin_topic_id()
    broadcast_display = f"{broadcast_chat_id}/{broadcast_topic_id}" if broadcast_chat_id else "не привязана"

    giveaway_chat_id = get_giveaway_chat_id()
    giveaway_topic_id = get_giveaway_topic_id()
    giveaway_display = f"{giveaway_chat_id}/{giveaway_topic_id}" if giveaway_chat_id else "не привязана"

    plus_chat_id = get_plus_points_chat_id()
    plus_topic_id = get_plus_points_topic_id()
    plus_display = f"{plus_chat_id}/{plus_topic_id}" if plus_chat_id else "не ограничена (вся группа)"

    return (
        "👥 *НАСТРОЙКА ПРИВЯЗКИ К ГРУППЕ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📊 *Группа для обязательной подписки:*\n"
        f"📌 Название: {get_required_chat_name()}\n"
        f"🆔 ID: {get_required_chat_id() or 'Не указан'}\n"
        f"🔗 Ссылка: {get_required_chat_link() or 'Не указана'}\n"
        f"✅ Проверка: {'Включена' if config.CHECK_SUBSCRIPTION else 'Отключена'}\n"
        "(без подписки на эту группу бот не пустит в участие - меняется кнопкой ниже)\n\n"
        f"🏠 *Комната для ников/тегов:* `{room_display}`\n"
        "(откуда бот читает `+ник`/`*ник`)\n\n"
        f"📢 *Комната для приветствия/анонса/голосования:* `{welcome_display}`\n"
        "(куда бот отправляет видео-приветствие, анонс, голосование за время и финальный список)\n\n"
        f"📌 *Чат рассылок:* `{broadcast_display}`\n"
        "(сюда всегда дублируется 📣 Рассылка, с заменой предыдущего сообщения - "
        "🔄 Рассылка обновлений сюда больше не дублируется, у неё свой адресат: тема ников/тегов)\n\n"
        f"🎁 *Топик для розыгрыша:* `{giveaway_display}`\n"
        "(куда публикуется сам розыгрыш с кнопкой «Купить»)\n\n"
        f"⭐️ *Топик для Е-баллов:* `{plus_display}`\n"
        "(система «Е»/«E» работает только здесь, если привязана - иначе во всей группе)\n\n"
        "💬 *Чат SCM Clicker:* больше не привязывается к Telegram-топику - "
        "личные сообщения и общий чат работают внутри самого Clicker.\n\n"
        "💡 *Как получить ID группы и темы (надёжнее всего):*\n"
        "1. Откройте нужную тему в группе\n"
        "2. Зажмите любое сообщение → «Копировать ссылку»\n"
        "3. Получите ссылку вида `t.me/c/1234567890/45` - "
        "первое число после `c/` это ID группы, второе - номер темы\n\n"
        "⚙️ *Значения по умолчанию берутся из .env:*\n"
        "```\n"
        "REQUIRED_CHAT_ID=-1001234567890\n"
        "REQUIRED_CHAT_LINK=https://t.me/scm_party_group\n"
        "REQUIRED_CHAT_NAME=SCM Party Group\n"
        "CHECK_SUBSCRIPTION=True\n"
        "```"
    )

@router.message(F.text == "👥 Привязка к группе")
async def handle_admin_set_group_btn(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        return
    real_user_id = message.from_user.id
    temp_data.setdefault(real_user_id, {})['admin_back_target'] = 'danger_zone'
    sent = await message.answer(build_group_binding_text(), reply_markup=Keyboards.admin_group_binding_reply(), parse_mode="Markdown")
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

@router.message(F.text == "✏️ Изменить группу подписки")
async def handle_admin_edit_required_chat_btn(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, admin_edit_required_chat, state)

@router.message(F.text == "🏠 Привязка к комнате (ники)")
async def handle_admin_bind_room_btn(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, admin_bind_room, state)

@router.message(F.text == "📢 Привязка к комнате (приветствие/анонс)")
async def handle_admin_bind_welcome_room_btn(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, admin_bind_welcome_room, state)

@router.message(F.text == "📌 Привязка чата рассылок")
async def handle_admin_bind_broadcast_room_btn(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, admin_bind_broadcast_room, state)

@router.message(F.text == "🎁 Привязка топика (розыгрыш)")
async def handle_admin_bind_giveaway_room_btn(message: Message, state: FSMContext):
    # Перенесена сюда из "🎁 Розыгрыш" - вместе с остальными тремя привязками
    # (ники, приветствие, рассылки), а не отдельно в своём разделе. Заодно
    # выровнял права: у остальных трёх - is_super_admin, эта раньше проверяла
    # is_admin (обычный модератор мог перепривязать топик розыгрыша) - теперь
    # единообразно, раз кнопка живёт в том же экране, что и остальные.
    if not is_super_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, admin_bind_giveaway_room, state)

@router.message(F.text == "⭐️ Привязка топика (Е-баллы)")
async def handle_admin_bind_plus_points_room_btn(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, admin_bind_plus_points_room, state)

@router.message(F.text == "🔄 Проверить настройки")
async def handle_admin_test_group_btn(message: Message):
    if not is_super_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, admin_test_group)

@router.message(F.text == "🔄 Рассылка обновлений")
async def handle_admin_update_broadcast_btn(message: Message):
    if not is_super_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, admin_update_broadcast)

@router.message(F.text == "🔁 Повторить анонс сбора")
async def handle_admin_repost_announcement_btn(message: Message):
    """Если анонс сбора случайно удалили из группы (или просто хочется его
    ещё раз показать/поднять в чате) - публикует ТОТ ЖЕ текст анонса заново,
    с той же кнопкой "Перейти к боту для участия". Работает только пока сбор
    реально открыт - для закрытого сбора публиковать анонс бессмысленно."""
    if not is_super_admin(message.from_user.id):
        return

    with Database() as db:
        collection_open = db.get_setting('collection_open', '0') == '1'
        if not collection_open:
            await message.answer("❌ Сбор сейчас не открыт - публиковать анонс нечего.")
            return
        text = get_party_announce_text(db)

    welcome_chat_id = get_welcome_chat_id()
    if not welcome_chat_id:
        await message.answer("❌ Группа не привязана (Привязка к группе).")
        return

    bot_info = await message.bot.get_me()
    deep_link = f"https://t.me/{bot_info.username}?start=join"
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🎟 Перейти к боту для участия", url=deep_link)]]
    )

    try:
        sent = await message.bot.send_message(
            welcome_chat_id, text,
            message_thread_id=get_welcome_topic_id(),
            reply_markup=kb, parse_mode="Markdown"
        )
    except Exception as e:
        await message.answer(f"❌ Не удалось опубликовать: {e}")
        return

    with Database() as db:
        db.set_setting('announcement_message_id', str(sent.message_id))
        db.set_setting('announcement_chat_id', str(welcome_chat_id))

    await message.answer("✅ Анонс сбора опубликован заново.")

@router.message(F.text == "🔗 Пригласить по ID")
async def handle_invite_by_id_btn(message: Message, state: FSMContext):
    """Telegram НЕ позволяет боту напрямую добавить постороннего пользователя
    в группу по ID - это ограничение платформы, не обходится кодом. Реально
    доступный вариант - создать пригласительную ссылку и прислать её человеку
    в личку. Сработает, только если человек хотя бы раз писал этому боту
    раньше (Telegram запрещает ботам писать первыми тем, кто никогда не
    начинал с ним диалог) - для остальных ID придётся присылать ссылку самому,
    вручную, другим способом."""
    if not is_admin(message.from_user.id):
        return
    if not get_welcome_chat_id():
        await message.answer("❌ Группа не привязана (Привязка к группе) - приглашать некуда.")
        return
    await message.answer(
        "🔗 *Пригласить по ID*\n\n"
        "Введите Telegram ID пользователя, которому прислать пригласительную ссылку в группу:",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_invite_by_id)

@router.message(AdminStates.waiting_invite_by_id)
async def process_invite_by_id(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    if message.text in KNOWN_MENU_BUTTON_TEXTS:
        await state.clear()
        return

    raw = (message.text or "").strip()
    if not raw.lstrip("-").isdigit():
        await message.answer("❌ ID должен быть числом. Введите ещё раз (или «🔙 Назад к панели», чтобы отменить):")
        return
    target_id = int(raw)
    await state.clear()

    chat_id = get_welcome_chat_id()
    if not chat_id:
        await message.answer("❌ Группа не привязана.")
        return

    # Свежая ссылка на каждое приглашение - требует, чтобы бот был админом
    # группы с правом "Приглашать пользователей по ссылке". Без этого права
    # Telegram вернёт ошибку - ловим и объясняем прямо, а не молча падаем.
    try:
        invite_link = await message.bot.create_chat_invite_link(chat_id, member_limit=1)
        link_url = invite_link.invite_link
    except Exception as e:
        await message.answer(
            f"❌ Не удалось создать пригласительную ссылку: {e}\n\n"
            "Проверьте, что бот - администратор группы с правом "
            "«Приглашать пользователей по ссылке»."
        )
        return

    try:
        await message.bot.send_message(
            target_id,
            "🎉 *Вас пригласили в группу SCM Party!*\n\n"
            f"Присоединяйтесь по ссылке 👇\n{link_url}",
            parse_mode="Markdown"
        )
        await message.answer(f"✅ Ссылка отправлена пользователю `{target_id}`.", parse_mode="Markdown")
    except Exception as e:
        await message.answer(
            f"❌ Не удалось отправить сообщение пользователю `{target_id}`: {e}\n\n"
            "Скорее всего, этот человек никогда не писал боту первым - "
            "Telegram запрещает ботам писать в личку первыми. Ссылка на "
            f"случай, если захотите отправить её сами: {link_url}",
            parse_mode="Markdown"
        )

# ===== "👑 Супер админ панель" -> УПРАВЛЕНИЕ СИСТЕМОЙ + =====
# Три сценария на общем чекбокс-списке получателей (тот же паттерн, что и
# "🗑 Удалить с текущего сбора" - выбираешь галочками, жмёшь "Далее"):
# - "➕ Начислить баллы" / "➖ Удалить баллы" - прямое действие, применяется
#   сразу после ввода суммы, без дополнительного подтверждения от кого-то ещё.
# - "📩 Заявка на обнуление" - НЕ применяется сразу, даже если её создаёт
#   супер-админ: причина рассылается ВСЕМ супер-админам с кнопками "Принять"/
#   "Отказать" - обнуление происходит только после того, как кто-то нажмёт
#   "Принять". Это не про права доступа (сюда и так заходят только
#   супер-админы), а сознательная пауза перед необратимым действием.

@router.message(F.text == "➕ Управление системой +")
async def handle_admin_plus_control_btn(message: Message):
    if not is_super_admin(message.from_user.id):
        return
    await _render_back_plus_control_menu(message, message.from_user.id)

@router.message(F.text == "💼 Зарплата админов группы")
async def handle_admin_salary_menu_btn(message: Message):
    if not is_super_admin(message.from_user.id):
        return
    real_user_id = message.from_user.id
    chat_id = get_welcome_chat_id()
    temp_data.setdefault(real_user_id, {})['admin_back_target'] = 'plus_control_menu'
    count = 0
    if chat_id:
        with Database() as db:
            count = len(db.get_all_salaried_admins(chat_id))
    sent = await message.answer(
        "💼 *ЗАРПЛАТА АДМИНОВ ГРУППЫ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Раз в месяц админы на зарплате автоматически получают Е-баллы и "
        "уведомление «Вам зачислена зарплата». Они исключены из рейтинга "
        "по Е-баллам и еженедельного топ-3 - зарплата не должна выглядеть "
        "как выигрыш в конкурентной системе.\n\n"
        "У админов на зарплате в профиле появляется кнопка «📤 Отправить "
        "Е-баллы» - до 50 баллов в сутки любому по ID или тегу.\n\n"
        f"👥 Сейчас на зарплате: {count}",
        reply_markup=Keyboards.admin_salary_menu_reply(),
        parse_mode="Markdown"
    )
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

# ----- ДОБАВИТЬ АДМИНА ГРУППЫ -----

@router.message(F.text == "➕ Добавить админа группы")
async def handle_salary_add_start_btn(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, lambda cb: render_salary_add_pick_page(cb, 0))

async def render_salary_add_pick_page(callback: CallbackQuery, page: int):
    chat_id = get_welcome_chat_id()
    if not chat_id:
        await send_callback_with_background(
            callback, "❌ Группа не привязана (Привязка к группе).",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="plusadm_cancel")]])
        )
        await safe_callback_answer(callback)
        return

    per_page = 15
    with Database() as db:
        members = db.get_all_chat_members_activity(chat_id)
    members = sorted(members, key=lambda m: (m.username or m.full_name or "").lower())

    total_pages = max(1, (len(members) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    chunk = members[page * per_page: page * per_page + per_page]

    text = (
        "➕ *ДОБАВИТЬ АДМИНА ГРУППЫ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Выберите из списка или введите ID/тег/username вручную.\n\n"
        f"📄 Страница {page + 1}/{total_pages}"
    )
    await send_callback_with_background(
        callback, text,
        reply_markup=Keyboards.salary_add_pick_list(chunk, page, total_pages),
        parse_mode="Markdown"
    )
    await safe_callback_answer(callback)

@router.callback_query(F.data.startswith("salaryadd_page_"))
async def salaryadd_page(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    page = int(callback.data[len("salaryadd_page_"):])
    await render_salary_add_pick_page(callback, page)

@router.callback_query(F.data.startswith("salaryadd_pick_"))
async def salaryadd_pick(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    target_id = int(callback.data[len("salaryadd_pick_"):])
    await _confirm_salary_add(callback, target_id)

@router.callback_query(F.data == "salaryadd_manual")
async def salaryadd_manual(callback: CallbackQuery, state: FSMContext):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    await send_callback_with_background(
        callback, "✏️ Пришлите ID пользователя, тег или @username:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="plusadm_cancel")]])
    )
    await state.set_state(AdminStates.waiting_salary_add_target)
    await callback.answer()

@router.message(AdminStates.waiting_salary_add_target)
async def process_salary_add_target_manual(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        return
    if message.text in KNOWN_MENU_BUTTON_TEXTS:
        await state.clear()
        return

    raw = (message.text or "").strip().lstrip("@")
    chat_id = get_welcome_chat_id()
    if not chat_id:
        await message.answer("❌ Группа не привязана.")
        await state.clear()
        return

    with Database() as db:
        target_id = None
        if raw.isdigit():
            target_id = int(raw)
        else:
            p = db.get_participant_by_tag(raw)
            if p:
                target_id = p.user_id
            else:
                # БАГ, который это чинит: тут искали ТОЛЬКО по игровому тегу
                # и по ChatMember (модуль активности группы) - реальный
                # Telegram @username (не игровой тег) при выключенном/пустом
                # модуле активности не находился, хотя человек мог быть давно
                # зарегистрирован на SCM Party. Добавлена доп. проверка по
                # Participant.username - тот же источник, что уже
                # используется в resolve_plus_display_name.
                p2 = db.get_participant_by_username(raw)
                if p2:
                    target_id = p2.user_id
                else:
                    m = next((mem for mem in db.get_all_chat_members_activity(chat_id) if mem.username and mem.username.lower() == raw.lower()), None)
                    if m:
                        target_id = m.user_id
    if target_id is None:
        await message.answer("❌ Не нашёл такого пользователя. Пришлите ID, тег или @username ещё раз (или «🔙 Назад», чтобы отменить):")
        return

    await state.clear()
    await _confirm_salary_add(message, target_id)

async def _confirm_salary_add(event, target_id: int):
    """Добавляет на зарплату (с окладом 0 - выставляется отдельно через
    "💰 Настройка оплаты") - что через список (callback), что через ручной
    ввод ID (message), оба ведут сюда."""
    chat_id = get_welcome_chat_id()
    with Database() as db:
        already = db.is_salaried_admin(chat_id, target_id)
        if not already:
            db.add_salaried_admin(chat_id, target_id, monthly_salary=0)
        label = resolve_plus_display_name(db, chat_id, target_id)

    text = (
        f"✅ {sanitize_text(label)} уже был на зарплате." if already else
        f"✅ {sanitize_text(label)} добавлен(а) на зарплату (оклад пока 0 - "
        "задайте через «💰 Настроить зарплату»)."
    )
    if isinstance(event, CallbackQuery):
        await send_callback_with_background(event, text, reply_markup=None)
        await event.answer()
        await event.message.answer("Меню:", reply_markup=Keyboards.admin_salary_menu_reply())
    else:
        await event.answer(text, reply_markup=Keyboards.admin_salary_menu_reply())

# ----- УДАЛИТЬ АДМИНА ГРУППЫ -----

@router.message(F.text == "➖ Удалить админа группы")
async def handle_salary_remove_start_btn(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, lambda cb: render_salary_remove_pick_page(cb, 0))

async def render_salary_remove_pick_page(callback: CallbackQuery, page: int):
    chat_id = get_welcome_chat_id()
    if not chat_id:
        await send_callback_with_background(
            callback, "❌ Группа не привязана.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="plusadm_cancel")]])
        )
        await safe_callback_answer(callback)
        return

    per_page = 15
    with Database() as db:
        salaried = db.get_all_salaried_admins(chat_id)
        members = {m.user_id: m for m in db.get_all_chat_members_activity(chat_id)}
    rows = [(members.get(s.user_id), s.monthly_salary) for s in salaried]

    if not rows:
        await send_callback_with_background(
            callback, "Список пуст - никто ещё не добавлен на зарплату.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="plusadm_cancel")]])
        )
        await safe_callback_answer(callback)
        return

    total_pages = max(1, (len(rows) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    chunk = rows[page * per_page: page * per_page + per_page]

    text = (
        "➖ *УДАЛИТЬ АДМИНА ГРУППЫ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Выберите, кого убрать с зарплаты.\n\n"
        f"📄 Страница {page + 1}/{total_pages}"
    )
    await send_callback_with_background(
        callback, text,
        reply_markup=Keyboards.salary_remove_pick_list(chunk, page, total_pages),
        parse_mode="Markdown"
    )
    await safe_callback_answer(callback)

@router.callback_query(F.data.startswith("salaryrm_page_"))
async def salaryrm_page(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    page = int(callback.data[len("salaryrm_page_"):])
    await render_salary_remove_pick_page(callback, page)

@router.callback_query(F.data.startswith("salaryrm_pick_"))
async def salaryrm_pick(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    target_id = int(callback.data[len("salaryrm_pick_"):])
    chat_id = get_welcome_chat_id()
    with Database() as db:
        db.remove_salaried_admin(chat_id, target_id)
        label = resolve_plus_display_name(db, chat_id, target_id)
    await send_callback_with_background(callback, f"✅ {sanitize_text(label)} убран(а) с зарплаты.", reply_markup=None)
    await callback.answer()
    await callback.message.answer("Меню:", reply_markup=Keyboards.admin_salary_menu_reply())

# ----- СПИСОК АДМИНОВ -----

@router.message(F.text == "📋 Список админов")
async def handle_salary_list_btn(message: Message):
    if not is_super_admin(message.from_user.id):
        return
    chat_id = get_welcome_chat_id()
    if not chat_id:
        await message.answer("❌ Группа не привязана.")
        return
    with Database() as db:
        salaried = db.get_all_salaried_admins(chat_id)

        if not salaried:
            await message.answer("Список пуст - никто ещё не добавлен на зарплату.")
            return

        lines = ["📋 *СПИСОК АДМИНОВ НА ЗАРПЛАТЕ*", "━━━━━━━━━━━━━━━━━━━━━━", ""]
        for i, s in enumerate(salaried, 1):
            label = resolve_plus_display_name(db, chat_id, s.user_id)
            paid_note = f", последний раз: {s.last_paid_at.strftime('%d.%m.%Y')}" if s.last_paid_at else ", ещё не выплачивалась"
            lines.append(f"{i}. {sanitize_text(label)} — *{s.monthly_salary}* Е/мес{paid_note}")
    await message.answer("\n".join(lines), parse_mode="Markdown")

# ----- НАСТРОЙКА ОПЛАТЫ (ЗАРПЛАТЫ) -----

@router.message(F.text == "💰 Настроить зарплату")
async def handle_salary_config_start_btn(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        return
    temp_data.setdefault(message.from_user.id, {})['salary_config_selected'] = set()
    await _admin_open_via_message(message, lambda cb: render_salary_config_page(cb, 0))

async def render_salary_config_page(callback: CallbackQuery, page: int):
    admin_id = callback.from_user.id
    chat_id = get_welcome_chat_id()
    if not chat_id:
        await send_callback_with_background(
            callback, "❌ Группа не привязана.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="plusadm_cancel")]])
        )
        await safe_callback_answer(callback)
        return

    per_page = 15
    with Database() as db:
        salaried = db.get_all_salaried_admins(chat_id)

        if not salaried:
            await send_callback_with_background(
                callback, "Список пуст - сначала добавьте кого-то через «➕ Добавить админа группы».",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="plusadm_cancel")]])
            )
            await safe_callback_answer(callback)
            return

        selected = temp_data.setdefault(admin_id, {}).setdefault('salary_config_selected', set())

        total_pages = max(1, (len(salaried) + per_page - 1) // per_page)
        page = max(0, min(page, total_pages - 1))
        chunk = salaried[page * per_page: page * per_page + per_page]

        builder = InlineKeyboardBuilder()
        for s in chunk:
            label = resolve_plus_display_name(db, chat_id, s.user_id)
            mark = "✅" if s.user_id in selected else "☐"
            builder.button(text=f"{mark} {sanitize_text(label)} ({s.monthly_salary})", callback_data=f"salarycfg_toggle_{s.user_id}:{page}")
    builder.adjust(1)

    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton(text="◀️ Пред", callback_data=f"salarycfg_page_{page - 1}"))
    if total_pages > 1:
        nav_row.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
    if page + 1 < total_pages:
        nav_row.append(InlineKeyboardButton(text="След ▶️", callback_data=f"salarycfg_page_{page + 1}"))
    if nav_row:
        builder.row(*nav_row)
    builder.row(InlineKeyboardButton(text=f"➡️ Далее ({len(selected)})", callback_data="salarycfg_next"))
    builder.row(InlineKeyboardButton(text="🔙 Назад", callback_data="plusadm_cancel"))

    text = (
        "💰 *НАСТРОЙКА ОПЛАТЫ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Отметьте галочкой, кому меняем оклад, затем «➡️ Далее».\n\n"
        f"📄 Страница {page + 1}/{total_pages} - выбрано: {len(selected)}"
    )
    await send_callback_with_background(callback, text, reply_markup=builder.as_markup(), parse_mode="Markdown")
    await safe_callback_answer(callback)

@router.callback_query(F.data.startswith("salarycfg_toggle_"))
async def salarycfg_toggle(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    payload = callback.data[len("salarycfg_toggle_"):]
    uid_str, page_str = payload.split(":")
    user_id = int(uid_str)
    selected = temp_data.setdefault(callback.from_user.id, {}).setdefault('salary_config_selected', set())
    if user_id in selected:
        selected.discard(user_id)
    else:
        selected.add(user_id)
    await render_salary_config_page(callback, int(page_str))

@router.callback_query(F.data.startswith("salarycfg_page_"))
async def salarycfg_page(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    page = int(callback.data[len("salarycfg_page_"):])
    await render_salary_config_page(callback, page)

@router.callback_query(F.data == "salarycfg_next")
async def salarycfg_next(callback: CallbackQuery, state: FSMContext):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    selected = temp_data.get(callback.from_user.id, {}).get('salary_config_selected', set())
    if not selected:
        await callback.answer("Сначала отметьте хотя бы одного галочкой", show_alert=True)
        return
    await state.update_data(salary_config_targets=list(selected))
    await send_callback_with_background(
        callback,
        "✏️ Введите, сколько Е-баллов начислять каждому из выбранных ЕЖЕМЕСЯЧНО (целое число):",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="plusadm_cancel")]])
    )
    await state.set_state(AdminStates.waiting_salary_amount)
    await callback.answer()

@router.message(AdminStates.waiting_salary_amount)
async def process_salary_amount(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        return
    if message.text in KNOWN_MENU_BUTTON_TEXTS:
        await state.clear()
        return

    raw = (message.text or "").strip()
    try:
        amount = int(raw)
        if amount < 0:
            raise ValueError
    except ValueError:
        await message.answer("❌ Введите целое число (0 или больше). Попробуйте ещё раз:")
        return

    data = await state.get_data()
    targets = data.get('salary_config_targets') or []
    chat_id = get_welcome_chat_id()
    if not targets or not chat_id:
        await message.answer("❌ Данные потерялись, начните заново.")
        await state.clear()
        return

    with Database() as db:
        names = []
        for uid in targets:
            db.set_salaried_admin_salary(chat_id, uid, amount)
            names.append(resolve_plus_display_name(db, chat_id, uid))

    await state.clear()
    await message.answer(
        f"✅ *Оклад {amount} Е/мес установлен:*\n" + "\n".join(f"• {sanitize_text(n)}" for n in names),
        reply_markup=Keyboards.admin_salary_menu_reply(),
        parse_mode="Markdown"
    )

async def maybe_pay_salaries(bot):
    """Раз в ~30 дней (индивидуально по каждому админу, от даты его
    last_paid_at, а не единой датой на всех - у всех может быть разный
    момент добавления на зарплату) - начисляет оклад и уведомляет лично."""
    chat_id = get_welcome_chat_id()
    if not chat_id:
        return

    now = now_local()
    with Database() as db:
        salaried = db.get_all_salaried_admins(chat_id)
        to_pay = []
        for s in salaried:
            if s.monthly_salary <= 0:
                continue
            if s.last_paid_at is None or (now - s.last_paid_at) >= timedelta(days=30):
                to_pay.append(s)

        for s in to_pay:
            db.pay_salary(chat_id, s.user_id, s.monthly_salary)
            db.mark_salary_paid(chat_id, s.user_id, now)

    for s in to_pay:
        try:
            await bot.send_message(
                s.user_id,
                f"💼 *Вам зачислена зарплата Е-баллами!*\n\nНачислено: +{s.monthly_salary} 💎\n\nСпасибо за работу!",
                parse_mode="Markdown"
            )
        except Exception as e:
            logger.warning(f"Не удалось уведомить {s.user_id} о зарплате: {e}")

# ===== ЛИЧНАЯ ОТПРАВКА Е-БАЛЛОВ (только зарплатным админам) =====
# "📤 Отправить Е-баллы" в профиле - доступно ТОЛЬКО тем, кто на зарплате
# (см. show_send_plus в build_profile_view). Отдельный от обычного
# триггера "Е" механизм: выбор по ID/тегу + произвольная сумма, свой
# дневной лимит (50, не тот же ПЛЮС_DAILY_LIMIT=3, что у обычного триггера).

ADMIN_DIRECT_SEND_DAILY_LIMIT = 50

@router.message(F.text == "📤 Отправить Е-баллы")
async def handle_admin_send_plus_start_btn(message: Message, state: FSMContext):
    # Отключено по просьбе вместе с самой кнопкой (см. keyboards.py,
    # profile_menu_keyboard) - оставлено зарегистрированным на случай, если
    # кто-то наберёт текст кнопки вручную, но никакого действия не выполняет.
    return

@router.message(AdminStates.waiting_admin_send_target)
async def process_admin_send_target(message: Message, state: FSMContext):
    if message.text in KNOWN_MENU_BUTTON_TEXTS:
        await state.clear()
        return

    raw = (message.text or "").strip().lstrip("@")
    chat_id = get_welcome_chat_id()
    real_user_id = message.from_user.id
    if not chat_id:
        await message.answer("❌ Группа не привязана.")
        await state.clear()
        return

    with Database() as db:
        target_id = None
        if raw.isdigit():
            target_id = int(raw)
        else:
            p = db.get_participant_by_tag(raw)
            if p:
                target_id = p.user_id
            else:
                # БАГ, который это чинит: тут искали ТОЛЬКО по игровому тегу
                # и по ChatMember (модуль активности группы) - реальный
                # Telegram @username (не игровой тег) при выключенном/пустом
                # модуле активности не находился, хотя человек мог быть давно
                # зарегистрирован на SCM Party. Добавлена доп. проверка по
                # Participant.username - тот же источник, что уже
                # используется в resolve_plus_display_name.
                p2 = db.get_participant_by_username(raw)
                if p2:
                    target_id = p2.user_id
                else:
                    m = next((mem for mem in db.get_all_chat_members_activity(chat_id) if mem.username and mem.username.lower() == raw.lower()), None)
                    if m:
                        target_id = m.user_id
    if target_id is None:
        await message.answer("❌ Не нашёл такого пользователя. Пришлите ID, тег или @username ещё раз (или «🔙 Главное меню», чтобы отменить):")
        return
    if target_id == real_user_id:
        await message.answer("❌ Нельзя отправить самому себе. Пришлите ID, тег или @username другого человека:")
        return

    await state.update_data(admin_send_target=target_id)
    await message.answer("✏️ Введите сумму (целое число):")
    await state.set_state(AdminStates.waiting_admin_send_amount)

@router.message(AdminStates.waiting_admin_send_amount)
async def process_admin_send_amount(message: Message, state: FSMContext):
    if message.text in KNOWN_MENU_BUTTON_TEXTS:
        await state.clear()
        return

    raw = (message.text or "").strip()
    try:
        amount = int(raw)
        if amount <= 0:
            raise ValueError
    except ValueError:
        await message.answer("❌ Введите положительное целое число. Попробуйте ещё раз:")
        return

    data = await state.get_data()
    target_id = data.get('admin_send_target')
    real_user_id = message.from_user.id
    chat_id = get_welcome_chat_id()
    if not target_id or not chat_id:
        await message.answer("❌ Данные потерялись, начните заново.")
        await state.clear()
        return

    with Database() as db:
        if not db.is_salaried_admin(chat_id, real_user_id):
            await message.answer("❌ Доступ пропал.")
            await state.clear()
            return
        day_start = now_local().replace(hour=0, minute=0, second=0, microsecond=0)
        sent_today = db.get_admin_direct_send_total_today(chat_id, real_user_id, day_start)
        remaining = ADMIN_DIRECT_SEND_DAILY_LIMIT - sent_today
        if amount > remaining:
            await message.answer(
                f"❌ Превышен дневной лимит - осталось {remaining} из "
                f"{ADMIN_DIRECT_SEND_DAILY_LIMIT}. Введите сумму не больше {remaining}:"
            )
            return

        # Это настоящий перевод (списывается с собственного баланса
        # отправителя) - нельзя отправить больше, чем реально есть.
        my_balance = db.get_user_plus_total(chat_id, real_user_id)
        if amount > my_balance:
            await message.answer(
                f"❌ На вашем балансе {my_balance} баллов - нельзя отправить "
                f"больше, чем у вас есть. Введите сумму не больше {my_balance}:"
            )
            return

    await state.update_data(admin_send_amount=amount)
    await message.answer(
        "💬 Комментарий к подарку (например «Спасибо за помощь!») - или "
        "пришлите «-», если без комментария:"
    )
    await state.set_state(AdminStates.waiting_admin_send_comment)

@router.message(AdminStates.waiting_admin_send_comment)
async def process_admin_send_comment(message: Message, state: FSMContext):
    if message.text in KNOWN_MENU_BUTTON_TEXTS:
        await state.clear()
        return

    comment = (message.text or "").strip()
    if comment == "-":
        comment = ""

    data = await state.get_data()
    target_id = data.get('admin_send_target')
    amount = data.get('admin_send_amount')
    real_user_id = message.from_user.id
    chat_id = get_welcome_chat_id()
    if not target_id or not amount or not chat_id:
        await message.answer("❌ Данные потерялись, начните заново.")
        await state.clear()
        return

    with Database() as db:
        # Повторная проверка лимита прямо перед отправкой (не только на шаге
        # ввода суммы) - на случай гонки или если между вводом суммы и
        # комментария наступили новые сутки.
        if not db.is_salaried_admin(chat_id, real_user_id):
            await message.answer("❌ Доступ пропал.")
            await state.clear()
            return
        day_start = now_local().replace(hour=0, minute=0, second=0, microsecond=0)
        sent_today = db.get_admin_direct_send_total_today(chat_id, real_user_id, day_start)
        remaining = ADMIN_DIRECT_SEND_DAILY_LIMIT - sent_today
        if amount > remaining:
            await message.answer(
                f"❌ Превышен дневной лимит - осталось {remaining} из "
                f"{ADMIN_DIRECT_SEND_DAILY_LIMIT}. Начните заново с другой суммой."
            )
            await state.clear()
            return

        # То же самое - повторно, прямо перед списанием: баланс мог измениться
        # между вводом суммы и комментария (например уже что-то отправили в
        # другом окне).
        my_balance = db.get_user_plus_total(chat_id, real_user_id)
        if amount > my_balance:
            await message.answer(
                f"❌ На вашем балансе {my_balance} баллов - недостаточно для "
                "этой отправки. Начните заново с другой суммой."
            )
            await state.clear()
            return

        db.admin_direct_send_points(chat_id, real_user_id, target_id, amount)
        total = db.get_user_plus_total(chat_id, target_id)
        my_new_balance = db.get_user_plus_total(chat_id, real_user_id)
        label = resolve_plus_display_name(db, chat_id, target_id)
        giver_label = resolve_plus_display_name(db, chat_id, real_user_id)

    await state.clear()
    await message.answer(
        f"✅ Отправлено {amount} баллов пользователю {sanitize_text(label)}.\n"
        f"Ваш остаток: {my_new_balance}.",
        parse_mode="Markdown"
    )

    comment_line = f"\n\n💬 «{sanitize_text(comment)}»" if comment else ""
    try:
        await message.bot.send_message(
            target_id,
            f"🎁 Вам отправлено *{amount}* баллов «Е» от {sanitize_text(giver_label)}!{comment_line}\n\nВсего: {total} 💎",
            parse_mode="Markdown"
        )
    except Exception as e:
        logger.warning(f"Не удалось уведомить {target_id} о личной отправке баллов: {e}")


@router.message(F.text == "✏️ Редактор лимита для гостя")
async def handle_plus_redeem_cost_edit_btn(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        return
    await message.answer(
        f"✏️ Сейчас порог для «гостя без очереди»: *{get_plus_redeem_cost()}* баллов.\n\n"
        "Введите новое значение (целое число):",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_plus_redeem_cost)

@router.message(AdminStates.waiting_plus_redeem_cost)
async def process_plus_redeem_cost_edit(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        return
    if message.text in KNOWN_MENU_BUTTON_TEXTS:
        await state.clear()
        return

    raw = (message.text or "").strip()
    try:
        new_value = int(raw)
        if new_value <= 0:
            raise ValueError
    except ValueError:
        await message.answer("❌ Введите целое положительное число. Попробуйте ещё раз:")
        return

    with Database() as db:
        db.set_setting('plus_redeem_cost', str(new_value))

    await state.clear()
    await message.answer(f"✅ Новый порог для «гостя без очереди»: *{new_value}* баллов.", parse_mode="Markdown")
    await handle_admin_plus_control_btn(message)

@router.message(F.text == "🎯 Лимиты гостем")
async def handle_plus_guest_limits_btn(message: Message, state: FSMContext):
    """Лимит на то, СКОЛЬКО из гостевых мест сбора можно занять обменом
    Е-баллов (а не рандомайзером/вручную) - раньше был безлимит, теперь
    считается автоматически по проценту от max_guest текущего сбора
    (округление вниз), плюс разовая добавка на конкретный сбор."""
    if not is_super_admin(message.from_user.id):
        return
    max_guest = get_max_guest()
    limit = get_plus_guest_slot_limit()
    await message.answer(
        "🎯 *ЛИМИТЫ ГОСТЕМ ЗА Е-БАЛЛЫ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"Сейчас за баллы можно занять *{get_plus_guest_ratio_percent()}%* гостевых "
        "мест сбора (округление вниз). Например: 1 гость → 0 за баллы, "
        "2 гостя → 1 за баллы, 4 гостя → 2 за баллы.\n\n"
        f"Текущий сбор: гостевых мест всего {max_guest}, из них за баллы "
        f"доступно *{limit}*"
        + (f" (включая разовую добавку +{get_plus_guest_extra_slots()})" if get_plus_guest_extra_slots() else "")
        + ".\n\n"
        "Введите новый процент (целое число от 0 до 100):",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_plus_guest_ratio)

@router.message(AdminStates.waiting_plus_guest_ratio)
async def process_plus_guest_ratio_edit(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        return
    if message.text in KNOWN_MENU_BUTTON_TEXTS:
        await state.clear()
        return

    raw = (message.text or "").strip()
    try:
        new_value = int(raw)
        if not (0 <= new_value <= 100):
            raise ValueError
    except ValueError:
        await message.answer("❌ Введите целое число от 0 до 100. Попробуйте ещё раз:")
        return

    with Database() as db:
        db.set_setting('plus_guest_ratio_percent', str(new_value))

    await state.clear()
    await message.answer(f"✅ Новая доля гостевых мест за баллы: *{new_value}%*.", parse_mode="Markdown")
    await handle_admin_plus_control_btn(message)

async def render_plus_pick_users_page(callback: CallbackQuery, page: int, action: str):
    """Общий рендер чекбокс-списка получателей для всех трёх сценариев -
    action ('grant'/'deduct'/'reset') разводит их в callback_data и в
    temp_data (у каждого сценария свой набор выбранных, чтобы не путались,
    если админ переключится между экранами не закончив предыдущий)."""
    admin_id = callback.from_user.id
    chat_id = get_welcome_chat_id()
    if not chat_id:
        await send_callback_with_background(
            callback, "❌ Группа не привязана (Привязка к группе).",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="plusadm_cancel")]])
        )
        await safe_callback_answer(callback)
        return

    per_page = 15
    with Database() as db:
        members = db.get_all_chat_members_activity(chat_id)
    members = sorted(members, key=lambda m: (m.username or m.full_name or "").lower())

    selected_key = f'plus_selected_{action}'
    selected = temp_data.setdefault(admin_id, {}).setdefault(selected_key, set())

    if not members:
        await send_callback_with_background(
            callback, "Пока никто не отслеживается в группе - выбирать не из кого.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="plusadm_cancel")]])
        )
        await safe_callback_answer(callback)
        return

    total_pages = max(1, (len(members) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    chunk = members[page * per_page: page * per_page + per_page]

    action_titles = {
        'grant': "➕ НАЧИСЛИТЬ БАЛЛЫ",
        'deduct': "➖ УДАЛИТЬ БАЛЛЫ",
        'reset': "📩 ЗАЯВКА НА ОБНУЛЕНИЕ",
    }
    text = (
        f"{action_titles[action]}\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Отметьте галочкой нужных, затем «➡️ Далее».\n\n"
        f"📄 Страница {page + 1}/{total_pages} - выбрано: {len(selected)}"
    )
    await send_callback_with_background(
        callback, text,
        reply_markup=Keyboards.admin_plus_pick_users_list(chunk, page, total_pages, selected, action),
        parse_mode="Markdown"
    )
    await safe_callback_answer(callback)

# "➕ Начислить баллы" / "➖ Удалить баллы" убраны по просьбе - то же самое
# (начисление/списание Е-баллов вручную) уже есть в самом Кликере, дублировать
# в боте незачем. render_plus_pick_users_page() выше по-прежнему поддерживает
# action='grant'/'deduct' на случай, если понадобится вернуть - просто нет
# больше кнопки, которая туда ведёт.

@router.message(F.text == "➕ Добавить в текущий сбор")
async def handle_plus_guest_extra_start_btn(message: Message, state: FSMContext):
    """Разовая добавка мест за Е-баллы к ТЕКУЩЕМУ открытому сбору - поверх
    автоматической доли по проценту (get_plus_guest_ratio_percent). Доступно
    любому админу (не только супер-админу), в отличие от самого процента,
    который меняется только в "👑 Супер админ панель"."""
    if not is_admin(message.from_user.id):
        return
    if not get_welcome_chat_id():
        await message.answer("❌ Группа не привязана.")
        return
    max_guest = get_max_guest()
    current_limit = get_plus_guest_slot_limit()
    await message.answer(
        f"➕ *Добавить места за Е-баллы в текущий сбор*\n\n"
        f"Сейчас: гостевых мест всего {max_guest}, из них за баллы доступно "
        f"*{current_limit}* (текущая разовая добавка: {get_plus_guest_extra_slots()}).\n\n"
        "Введите, сколько ДОПОЛНИТЕЛЬНЫХ мест выделить за баллы (сверх "
        "текущей добавки, не заменяет её - вводите итоговую добавку целиком):",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_plus_guest_extra)

@router.message(AdminStates.waiting_plus_guest_extra)
async def process_plus_guest_extra_edit(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    if message.text in KNOWN_MENU_BUTTON_TEXTS:
        await state.clear()
        return

    raw = (message.text or "").strip()
    try:
        new_value = int(raw)
        if new_value < 0:
            raise ValueError
    except ValueError:
        await message.answer("❌ Введите целое число (0 или больше). Попробуйте ещё раз:")
        return

    with Database() as db:
        db.set_setting('plus_guest_extra_slots', str(new_value))

    await state.clear()
    new_limit = get_plus_guest_slot_limit()
    await message.answer(
        f"✅ Разовая добавка для текущего сбора: *{new_value}*.\n"
        f"Итого мест за баллы доступно: *{new_limit}*.",
        parse_mode="Markdown"
    )
    await handle_admin_plus_system_btn(message)

@router.message(F.text == "🔄 Обнулить пользователю")
async def handle_plus_reset_start_btn(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, lambda cb: render_plus_reset_pick_page(cb, 0))

async def render_plus_reset_pick_page(callback: CallbackQuery, page: int):
    """Список для выбора ОДНОГО человека - тап сразу выбирает (в отличие от
    начислить/списать, тут цель одна, чекбоксы не нужны). Плюс кнопка
    "Ввести вручную" - можно пропустить листание, если ID/тег уже знаете."""
    chat_id = get_welcome_chat_id()
    if not chat_id:
        await send_callback_with_background(
            callback, "❌ Группа не привязана (Привязка к группе).",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="plusadm_cancel")]])
        )
        await safe_callback_answer(callback)
        return

    per_page = 15
    with Database() as db:
        members = db.get_all_chat_members_activity(chat_id)
    members = sorted(members, key=lambda m: (m.username or m.full_name or "").lower())

    total_pages = max(1, (len(members) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    chunk = members[page * per_page: page * per_page + per_page]

    text = (
        "🔄 *ОБНУЛИТЬ ПОЛЬЗОВАТЕЛЮ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Выберите из списка или введите ID/тег/username вручную.\n\n"
        f"📄 Страница {page + 1}/{total_pages}"
    )
    await send_callback_with_background(
        callback, text,
        reply_markup=Keyboards.plus_reset_pick_list(chunk, page, total_pages),
        parse_mode="Markdown"
    )
    await safe_callback_answer(callback)

@router.callback_query(F.data.startswith("plusreset_page_"))
async def plusreset_page(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    page = int(callback.data[len("plusreset_page_"):])
    await render_plus_reset_pick_page(callback, page)

@router.callback_query(F.data.startswith("plusreset_pick_"))
async def plusreset_pick(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    target_id = int(callback.data[len("plusreset_pick_"):])
    await _ask_plus_reset_reason(callback, state, target_id)

@router.callback_query(F.data == "plusreset_manual")
async def plusreset_manual(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    await send_callback_with_background(
        callback,
        "✏️ Пришлите ID пользователя, тег или @username:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="plusadm_cancel")]])
    )
    await state.set_state(AdminStates.waiting_plus_reset_target)
    await callback.answer()

@router.message(AdminStates.waiting_plus_reset_target)
async def process_plus_reset_target_manual(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    if message.text in KNOWN_MENU_BUTTON_TEXTS:
        await state.clear()
        return

    raw = (message.text or "").strip().lstrip("@")
    chat_id = get_welcome_chat_id()
    if not chat_id:
        await message.answer("❌ Группа не привязана.")
        await state.clear()
        return

    with Database() as db:
        target_id = None
        if raw.isdigit():
            target_id = int(raw)
        else:
            p = db.get_participant_by_tag(raw)
            if p:
                target_id = p.user_id
            else:
                # БАГ, который это чинит: тут искали ТОЛЬКО по игровому тегу
                # и по ChatMember (модуль активности группы) - реальный
                # Telegram @username (не игровой тег) при выключенном/пустом
                # модуле активности не находился, хотя человек мог быть давно
                # зарегистрирован на SCM Party. Добавлена доп. проверка по
                # Participant.username - тот же источник, что уже
                # используется в resolve_plus_display_name.
                p2 = db.get_participant_by_username(raw)
                if p2:
                    target_id = p2.user_id
                else:
                    m = next((mem for mem in db.get_all_chat_members_activity(chat_id) if mem.username and mem.username.lower() == raw.lower()), None)
                    if m:
                        target_id = m.user_id
    if target_id is None:
        await message.answer("❌ Не нашёл такого пользователя. Пришлите ID, тег или @username ещё раз (или «🔙 Назад к панели», чтобы отменить):")
        return

    await _ask_plus_reset_reason(message, state, target_id)

async def _ask_plus_reset_reason(event, state: FSMContext, target_id: int):
    """Общий следующий шаг после выбора цели - что через список (callback),
    что через ручной ввод ID (message) - оба ведут сюда."""
    await state.update_data(plus_reset_target=target_id)
    prompt = "✏️ Введите причину нарушения - уйдёт всем супер-админам на подтверждение:"
    if isinstance(event, CallbackQuery):
        await send_callback_with_background(
            event, prompt,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="plusadm_cancel")]])
        )
        await event.answer()
    else:
        await event.answer(prompt)
    await state.set_state(AdminStates.waiting_plus_reset_reason)

@router.message(AdminStates.waiting_plus_reset_reason)
async def process_plus_reset_reason(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    if message.text in KNOWN_MENU_BUTTON_TEXTS:
        await state.clear()
        return

    reason = (message.text or "").strip()
    if not reason:
        await message.answer("❌ Пришлите текст причины. Попробуйте ещё раз:")
        return

    data = await state.get_data()
    target_id = data.get('plus_reset_target')
    chat_id = get_welcome_chat_id()
    if not target_id or not chat_id:
        await message.answer("❌ Данные потерялись, начните заново.")
        await state.clear()
        return

    with Database() as db:
        req = db.create_plus_reset_request(chat_id, message.from_user.id, [target_id], reason)
        target_label = resolve_plus_display_name(db, chat_id, target_id)

    await state.clear()
    requester_name = sanitize_text(message.from_user.full_name)
    review_text = (
        "📩 *ЗАЯВКА НА ОБНУЛЕНИЕ БАЛЛОВ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"От: {requester_name}\n"
        f"Кого обнулить: {sanitize_text(target_label)}\n\n"
        f"Причина: {sanitize_text(reason)}"
    )
    sent_ids = []
    for admin_id_str in get_all_admin_ids():
        admin_id = int(admin_id_str)
        try:
            sent = await message.bot.send_message(
                admin_id, review_text,
                reply_markup=Keyboards.plus_reset_request_review_keyboard(req.id),
                parse_mode="Markdown"
            )
            sent_ids.append(f"{admin_id}:{sent.message_id}")
        except Exception as e:
            logger.warning(f"Не удалось отправить заявку на обнуление админу {admin_id}: {e}")

    with Database() as db:
        db.update_plus_reset_request(req.id, {'admin_message_ids': ",".join(sent_ids)})

    await message.answer("✅ Заявка отправлена на подтверждение супер-админам.")

@router.callback_query(F.data.startswith("plusadm_toggle_"))
async def plusadm_toggle(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    payload = callback.data[len("plusadm_toggle_"):]
    action, rest = payload.split("_", 1)
    uid_str, page_str = rest.split(":")
    user_id = int(uid_str)
    page = int(page_str)

    selected = temp_data.setdefault(callback.from_user.id, {}).setdefault(f'plus_selected_{action}', set())
    if user_id in selected:
        selected.discard(user_id)
    else:
        selected.add(user_id)

    await render_plus_pick_users_page(callback, page, action)

@router.callback_query(F.data.startswith("plusadm_page_"))
async def plusadm_page(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    payload = callback.data[len("plusadm_page_"):]
    action, page_str = payload.rsplit("_", 1)
    await render_plus_pick_users_page(callback, int(page_str), action)

@router.callback_query(F.data == "plusadm_cancel")
async def plusadm_cancel(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    try:
        await callback.message.delete()
    except Exception:
        pass
    await callback.answer()

@router.callback_query(F.data.startswith("plusadm_next_"))
async def plusadm_next(callback: CallbackQuery, state: FSMContext):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    action = callback.data[len("plusadm_next_"):]
    selected = temp_data.get(callback.from_user.id, {}).get(f'plus_selected_{action}', set())
    if not selected:
        await callback.answer("Сначала отметьте хотя бы одного галочкой", show_alert=True)
        return

    await state.update_data(plus_action=action, plus_targets=list(selected))
    prompts = {
        'grant': "✏️ Введите, сколько баллов начислить каждому из выбранных (целое число):",
        'deduct': "✏️ Введите, сколько баллов списать у каждого из выбранных (целое число):",
        'reset': "✏️ Введите причину нарушения (для чего обнуляем) - уйдёт всем супер-админам на подтверждение:",
    }
    await send_callback_with_background(
        callback, prompts[action],
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="plusadm_cancel")]])
    )
    await state.set_state(AdminStates.waiting_plus_amount_or_reason)
    await callback.answer()

@router.message(AdminStates.waiting_plus_amount_or_reason)
async def process_plus_amount_or_reason(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        return
    if message.text in KNOWN_MENU_BUTTON_TEXTS:
        await state.clear()
        return

    data = await state.get_data()
    action = data.get('plus_action')
    targets = data.get('plus_targets') or []
    if not action or not targets:
        await message.answer("❌ Данные потерялись, начните заново.")
        await state.clear()
        return

    chat_id = get_welcome_chat_id()
    if not chat_id:
        await message.answer("❌ Группа не привязана.")
        await state.clear()
        return

    if action in ('grant', 'deduct'):
        raw = (message.text or "").strip()
        try:
            amount = int(raw)
            if amount <= 0:
                raise ValueError
        except ValueError:
            await message.answer("❌ Введите положительное целое число. Попробуйте ещё раз:")
            return

        with Database() as db:
            names = []
            for uid in targets:
                label = resolve_plus_display_name(db, chat_id, uid)
                if action == 'grant':
                    db.admin_grant_points(chat_id, message.from_user.id, uid, amount)
                    names.append(f"{label}")
                else:
                    actual = db.admin_deduct_points(chat_id, message.from_user.id, uid, amount)
                    names.append(f"{label} (списано {actual})" if actual < amount else label)

        await state.clear()
        verb = "Начислено" if action == 'grant' else "Списано"
        await message.answer(
            f"✅ *{verb} по {amount} баллов:*\n" + "\n".join(f"• {sanitize_text(n)}" for n in names),
            parse_mode="Markdown"
        )
        return

@router.callback_query(F.data.startswith("plusreq_accept_"))
async def plusreq_accept(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    request_id = int(callback.data[len("plusreq_accept_"):])
    await _resolve_plus_reset_request(callback, request_id, accept=True)

@router.callback_query(F.data.startswith("plusreq_decline_"))
async def plusreq_decline(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    request_id = int(callback.data[len("plusreq_decline_"):])
    await _resolve_plus_reset_request(callback, request_id, accept=False)

@router.message(F.text == "📩 Заявки на обнуление")
async def handle_plus_requests_list_btn(message: Message):
    """Инбокс на случай, если пропустили push-уведомление о заявке - каждая
    заявка на подтверждение приходит СРАЗУ при создании (см.
    process_plus_reset_reason), этот экран просто показывает то же самое
    ещё раз, для тех, кто не решил сразу."""
    if not is_super_admin(message.from_user.id):
        return
    chat_id = get_welcome_chat_id()
    if not chat_id:
        await message.answer("❌ Группа не привязана.")
        return

    with Database() as db:
        pending = db.get_pending_plus_reset_requests(chat_id)

        if not pending:
            await message.answer("✅ Нет заявок на рассмотрении.")
            return

        rows = []
        for req in pending:
            target_ids = [int(x) for x in req.target_user_ids.split(",") if x.strip()]
            labels = [resolve_plus_display_name(db, chat_id, tid) for tid in target_ids]
            preview = ", ".join(labels) if labels else "?"
            rows.append([InlineKeyboardButton(text=f"📩 {preview}", callback_data=f"plusreq_view_{req.id}")])

    await message.answer(
        "📩 *ЗАЯВКИ НА ОБНУЛЕНИЕ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Выберите заявку, чтобы посмотреть причину и решить:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="Markdown"
    )

@router.callback_query(F.data.startswith("plusreq_view_"))
async def plusreq_view(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    request_id = int(callback.data[len("plusreq_view_"):])
    with Database() as db:
        req = db.get_plus_reset_request(request_id)
        if not req or req.status != 'pending':
            await callback.answer("Заявка уже обработана или не найдена", show_alert=True)
            return
        target_ids = [int(x) for x in req.target_user_ids.split(",") if x.strip()]
        labels = [resolve_plus_display_name(db, req.chat_id, tid) for tid in target_ids]
        requester_label = resolve_plus_display_name(db, req.chat_id, req.requested_by)

    text = (
        "📩 *ЗАЯВКА НА ОБНУЛЕНИЕ БАЛЛОВ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"От: {sanitize_text(requester_label)}\n"
        f"Кого обнулить: {sanitize_text(', '.join(labels))}\n\n"
        f"Причина: {sanitize_text(req.reason)}"
    )
    await send_callback_with_background(
        callback, text,
        reply_markup=Keyboards.plus_reset_request_review_keyboard(req.id),
        parse_mode="Markdown"
    )
    await callback.answer()

async def _resolve_plus_reset_request(callback: CallbackQuery, request_id: int, accept: bool):
    with Database() as db:
        req = db.get_plus_reset_request(request_id)
        if not req:
            await callback.answer("❌ Заявка не найдена", show_alert=True)
            return
        if req.status != 'pending':
            await callback.answer("Заявка уже обработана кем-то другим", show_alert=True)
            return

        target_ids = [int(x) for x in req.target_user_ids.split(",") if x.strip()]
        if accept:
            for uid in target_ids:
                db.reset_user_plus_points(req.chat_id, uid, admin_id=callback.from_user.id)

        db.update_plus_reset_request(request_id, {
            'status': 'accepted' if accept else 'declined',
            'decided_at': datetime.now(),
            'decided_by': callback.from_user.id,
        })

    decision_label = "✅ ПРИНЯТО" if accept else "❌ ОТКАЗАНО"
    decider_name = sanitize_text(callback.from_user.full_name)
    result_line = f"\n\n{decision_label} - {decider_name}"

    # Убираем кнопки со ВСЕХ разосланных копий (не только с той, с которой
    # решение приняли) - иначе кто-то другой мог бы попытаться нажать на уже
    # решённую заявку ещё раз, на своей копии сообщения. У ТОЙ копии, с
    # которой реально нажали - дописываем ещё и текст с решением; у
    # остальных копий просто убираем кнопки (переписывать их текст не
    # обязательно, кнопки исчезнут - и так понятно, что решение уже принято).
    if req.admin_message_ids:
        for entry in req.admin_message_ids.split(","):
            try:
                admin_id_str, msg_id_str = entry.split(":")
                target_admin_id, target_msg_id = int(admin_id_str), int(msg_id_str)
            except ValueError:
                continue
            is_the_pressed_one = (target_admin_id == callback.from_user.id and target_msg_id == callback.message.message_id)
            try:
                if is_the_pressed_one:
                    await callback.bot.edit_message_text(
                        callback.message.text + result_line,
                        chat_id=target_admin_id, message_id=target_msg_id
                    )
                else:
                    await callback.bot.edit_message_reply_markup(
                        chat_id=target_admin_id, message_id=target_msg_id, reply_markup=None
                    )
            except Exception:
                pass

    try:
        requester_chat_id = resolve_chat_id(req.requested_by)
        await callback.bot.send_message(
            requester_chat_id,
            f"{decision_label}: ваша заявка на обнуление баллов от {decider_name}."
        )
    except Exception as e:
        logger.warning(f"Не удалось уведомить автора заявки {req.requested_by}: {e}")

    await callback.answer("Готово")

@router.message(F.text == "🔄 Сброс SCM")
async def handle_admin_reset_btn(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        return
    await _admin_open_via_message(message, admin_reset_party, state)

@router.message(F.text == "➕ Добавить администратора")
async def handle_add_admin_btn(message: Message, state: FSMContext):
    """Видна и работает ТОЛЬКО для супер-админов из .env (is_super_admin) -
    сама кнопка физически отсутствует в клавиатуре для остальных
    (Keyboards.admin_danger_zone_reply), эта проверка - вторая линия защиты
    на случай прямого ввода текста в обход клавиатуры."""
    real_user_id = message.from_user.id
    if not is_super_admin(real_user_id):
        return
    sent = await message.answer(
        "➕ *ДОБАВИТЬ АДМИНИСТРАТОРА*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Пришлите Telegram ID пользователя (число), которого нужно сделать "
        "администратором. Узнать свой ID человек может, например, у бота "
        "@userinfobot.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="admin_danger_zone")]]
        ),
        parse_mode="Markdown"
    )
    await state.update_data(add_admin_prompt_msg_id=sent.message_id)
    await state.set_state(AdminStates.waiting_add_admin_id)

async def announce_new_admin(bot, new_admin_id: int, appointed_by_name: str = ""):
    """Объявляет нового администратора в группе и всем участникам бота в
    личку (не только "ожидающим роли", как в обычных рассылках - тут
    буквально всем зарегистрированным, ролью не фильтруем)."""
    try:
        chat = await bot.get_chat(new_admin_id)
        display_name = chat.full_name if getattr(chat, 'full_name', None) else (chat.first_name or 'Новый администратор')
        if chat.username:
            display_name += f" (@{chat.username})"
    except Exception:
        display_name = f"ID {new_admin_id}"

    text = (
        "🎉 *НОВЫЙ АДМИНИСТРАТОР SCM PARTY* 🎉\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"Встречаем нового администратора бота - {sanitize_text(display_name)}!\n"
        "Прошу любить и жаловать 🤝"
    )
    if appointed_by_name:
        text += f"\n\n👤 Назначил: {sanitize_text(appointed_by_name)}"

    welcome_chat_id = get_welcome_chat_id()
    if welcome_chat_id:
        try:
            await bot.send_message(welcome_chat_id, text, parse_mode="Markdown", message_thread_id=get_welcome_topic_id())
        except Exception as e:
            logger.warning(f"Не удалось объявить нового админа в группе: {e}")

    with Database() as db:
        all_ids = [p.user_id for p in db.get_all_participants()]
    for uid in all_ids:
        await send_freeform_text_safe(bot, resolve_chat_id(uid), text)
        await asyncio.sleep(0.05)

@router.message(AdminStates.waiting_add_admin_id)
async def process_add_admin_id(message: Message, state: FSMContext):
    real_user_id = message.from_user.id
    if not is_super_admin(real_user_id):
        await state.clear()
        return

    raw = (message.text or '').strip()
    if not raw.lstrip('-').isdigit():
        await message.answer("❌ Это не похоже на Telegram ID (должно быть просто число). Попробуйте ещё раз:")
        return
    new_admin_id = int(raw)

    if new_admin_id in config.ADMIN_IDS:
        await message.answer("ℹ️ Этот пользователь и так администратор (задан в .env) - ничего делать не нужно.")
        return

    with Database() as db:
        current = db.get_setting('dynamic_admin_ids', '')
        ids = {x.strip() for x in current.split(',') if x.strip()}
        already_added = str(new_admin_id) in ids
        ids.add(str(new_admin_id))
        db.set_setting('dynamic_admin_ids', ','.join(sorted(ids, key=int)))
    invalidate_dynamic_admin_cache()

    if not already_added:
        await announce_new_admin(message.bot, new_admin_id, appointed_by_name=message.from_user.full_name)

    data = await state.get_data()
    prompt_msg_id = data.get('add_admin_prompt_msg_id')
    await state.clear()
    if prompt_msg_id:
        try:
            await message.bot.delete_message(message.chat.id, prompt_msg_id)
        except Exception:
            pass

    note = "ℹ️ Этот ID уже был администратором." if already_added else f"✅ Пользователь `{new_admin_id}` добавлен в администраторы."
    text = build_danger_zone_menu_text() + f"\n\n{note}"
    sent = await message.answer(text, reply_markup=Keyboards.admin_danger_zone_reply(True), parse_mode="Markdown")
    try:
        await message.bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

def _get_dynamic_admin_ids() -> list:
    with Database() as db:
        current = db.get_setting('dynamic_admin_ids', '')
    return sorted((x.strip() for x in current.split(',') if x.strip()), key=int)

def get_all_admin_ids() -> list:
    """Супер-админы из .env + динамические (модераторы) - полный список
    админов бота, одним списком строк-ID."""
    ids = {str(x) for x in config.ADMIN_IDS}
    ids |= set(_get_dynamic_admin_ids())
    return sorted(ids, key=int)

def build_remove_admin_screen() -> tuple:
    ids = _get_dynamic_admin_ids()
    if not ids:
        text = (
            "➖ *УДАЛИТЬ АДМИНИСТРАТОРА*\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "❌ Нет дополнительно добавленных администраторов - убирать "
            "нечего. Администраторов из .env отсюда убрать нельзя, это "
            "меняется только в самом .env на сервере."
        )
        rows = [[InlineKeyboardButton(text="🔙 Назад", callback_data="admin_danger_zone")]]
    else:
        text = (
            "➖ *УДАЛИТЬ АДМИНИСТРАТОРА*\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "Выберите, кого убрать из дополнительных администраторов "
            "(администраторов из .env тут нет - их отсюда не убрать):"
        )
        rows = [[InlineKeyboardButton(text=f"🗑 {uid}", callback_data=f"admin_remove_dynamic_{uid}")] for uid in ids]
        rows.append([InlineKeyboardButton(text="🔙 Назад", callback_data="admin_danger_zone")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)

@router.message(F.text == "➖ Удалить админа")
async def handle_remove_admin_btn(message: Message):
    if not is_super_admin(message.from_user.id):
        return
    text, keyboard = build_remove_admin_screen()
    await message.answer(text, reply_markup=keyboard, parse_mode="Markdown")

@router.callback_query(F.data.startswith("admin_remove_dynamic_"))
async def handle_remove_dynamic_admin_cb(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    target_id = callback.data[len("admin_remove_dynamic_"):]
    with Database() as db:
        current = db.get_setting('dynamic_admin_ids', '')
        ids = [x.strip() for x in current.split(',') if x.strip() and x.strip() != target_id]
        db.set_setting('dynamic_admin_ids', ','.join(ids))
    invalidate_dynamic_admin_cache()
    await callback.answer(f"✅ Убран из администраторов: {target_id}")
    text, keyboard = build_remove_admin_screen()
    await send_callback_with_background(callback, text, reply_markup=keyboard, parse_mode="Markdown")

# ===== АДМИН: ПОДСВЕТКА =====

async def _admin_display_label(bot, user_id: int) -> str:
    """Читаемое имя человека по Telegram ID для списков выбора - живьём через
    get_chat (не для всех админов/модераторов сохранено отображаемое имя)."""
    try:
        chat = await bot.get_chat(user_id)
        name = chat.full_name if getattr(chat, 'full_name', None) else (chat.first_name or f"ID {user_id}")
        if chat.username:
            name += f" (@{sanitize_text(chat.username)})"
        return name
    except Exception:
        return f"ID {user_id}"

async def can_use_giveaway(real_user_id: int) -> bool:
    """Доступность активного розыгрыша."""
    with Database() as db:
        return db.get_active_giveaway() is not None


async def main_keyboard_for(real_user_id: int, is_admin_user: bool = None) -> ReplyKeyboardMarkup:
    """Обычное меню SCM Party с учётом административных прав."""
    if is_admin_user is None:
        is_admin_user = is_admin(real_user_id)
    return Keyboards.main_keyboard(is_admin_user)


def is_synthetic_no_id(user_id: int) -> bool:
    """Отличает "Без регистрации" (синтетический ID из generate_synthetic_user_id,
    счётчик -1, -2, -3...) от вторых профилей (тоже отрицательные, но
    производные от РЕАЛЬНОГО Telegram ID - которые всегда десятизначные по
    модулю). Порог с большим запасом ниже любого реального Telegram ID."""
    return user_id < 0 and abs(user_id) < 1_000_000

async def render_topup_slot_picker(message: Message, real_user_id: int):
    """Select a collection; never silently route slot 2 into legacy Participant."""
    temp_data.setdefault(real_user_id, {})["topup_collection_slot"] = None
    temp_data[real_user_id]["admin_back_target"] = "scm_settings"
    sent = await message.answer(
        "📦 *ДОКУПИТЬ ПАКЕТЫ*\n\nВыберите сбор. "
        "Заявки и чеки первого и второго сбора нельзя объединять.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🟢 Сбор №1 — основной", callback_data="topup_slot:1")],
            [InlineKeyboardButton(text="🔵 Сбор №2 — дополнительный", callback_data="topup_slot:2")],
        ]),
        parse_mode="Markdown",
    )
    await clear_previous_tab_after(message, real_user_id, sent.message_id)


@router.callback_query(F.data.startswith("topup_slot:"))
async def handle_topup_slot_choice(callback: CallbackQuery, state: FSMContext):
    if callback.message.chat.type != "private":
        await callback.answer("Откройте личный чат с ботом.", show_alert=True)
        return
    raw = callback.data.partition(":")[2]
    if raw not in ("1", "2") or not _threshold_slot_allowed(callback.from_user.id, int(raw)):
        await callback.answer("⛔ Нет прав на выбранный сбор", show_alert=True)
        return
    slot = int(raw)
    await state.clear()
    temp_data.setdefault(callback.from_user.id, {})["topup_collection_slot"] = slot
    if slot == 1:
        await render_topup_start_reply(callback.message, callback.from_user.id)
    else:
        await render_collection_two_topup_participants(callback.message, callback.from_user.id)
    await callback.answer()


async def render_collection_two_topup_participants(message: Message, admin_id: int):
    """Choose approved second-round participants without using legacy slot 1."""
    if not _threshold_slot_allowed(admin_id, 2):
        return
    with Database() as db:
        entries = db.get_collection_entries(2)
    eligible = [
        e for e in entries
        if e.role in ("donat", "ruby") and e.receipt_status in ("approved", "not_required")
    ]
    rows = [
        [InlineKeyboardButton(
            text=f"{'🎟' if e.role == 'donat' else '💎'} {str(e.game_nickname or e.display_name or e.user_id)[:32]}",
            callback_data=f"topup_two_view:{e.user_id}",
        )]
        for e in eligible[:30]
    ]
    rows.append([InlineKeyboardButton(text="🧾 Чеки докупки на проверке", callback_data="topup_two_pending")])
    rows.append([InlineKeyboardButton(text="🔙 Выбрать другой сбор", callback_data="topup_choose_again")])
    await message.answer(
        "🔵 *ДОКУПКА — СБОР №2*\n\n"
        "Предложить подтверждённому участнику докупить билеты или алмазы. "
        "Чек проверяется отдельно от первоначальной оплаты.\n\n"
        + ("Выберите участника:" if eligible else "Подтверждённых участников пока нет."),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="Markdown",
    )


@router.callback_query(F.data.startswith("topup_two_view:"))
async def collection_two_topup_view(callback: CallbackQuery):
    if callback.message.chat.type != "private" or not _threshold_slot_allowed(callback.from_user.id, 2):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    try:
        user_id = int(callback.data.split(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Некорректный участник", show_alert=True)
        return
    with Database() as db:
        entry = db.get_collection_entry(2, user_id)
        pending_topups = (
            sum(t.quantity for t in db.get_collection_two_topups(
                status="pending_review", user_id=user_id
            ) if t.role == entry.role)
            if entry is not None and entry.role in ("donat", "ruby") else 0
        )
    if entry is None or entry.role not in ("donat", "ruby"):
        await callback.answer("Участник не найден", show_alert=True)
        return
    amount = entry.tickets if entry.role == "donat" else entry.ruby_amount
    status_text = format_collection_two_quantity_summary(
        entry.role, amount, pending=pending_topups, total_price=entry.total_price,
    )
    await callback.message.answer(
        f"🔵 Сбор №2\nУчастник: {entry.user_id}\n{status_text}\n\n"
        "Дополнительное количество начисляется только после проверки чека.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="➕ Предложить докупку", callback_data=f"topup_two_offer:{user_id}")],
            [InlineKeyboardButton(text="🔙 К участникам", callback_data="topup_two_list")]
        ]),
    )
    await callback.answer()


@router.callback_query(F.data == "topup_two_list")
async def collection_two_topup_list(callback: CallbackQuery):
    if callback.message.chat.type != "private" or not _threshold_slot_allowed(callback.from_user.id, 2):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    await render_collection_two_topup_participants(callback.message, callback.from_user.id)
    await callback.answer()



class SecondCollectionTopupAdminStates(StatesGroup):
    waiting_quantity = State()


class SecondCollectionTopupUserStates(StatesGroup):
    waiting_receipt = State()


def format_collection_two_quantity_summary(
    role: str, confirmed: int, *, pending: int = 0,
    total_price: int = 0
) -> str:
    """Show confirmed count separately from submitted but unapproved topups.

    The prospective total may be shown immediately after sending a receipt,
    but the ledger must not increase until an administrator approves it.
    """
    if role == "donat":
        noun = "билетов"
        icon = "🎟"
    elif role == "ruby":
        noun = "алмазов"
        icon = "💎"
    else:
        return "🎲 Участие гостя"
    confirmed = max(0, int(confirmed or 0))
    pending = max(0, int(pending or 0))
    lines = [f"{icon} Подтверждено: {confirmed} {noun}"]
    if pending:
        lines.append(f"🧾 Чек докупки на проверке: +{pending} {noun}")
        lines.append(f"📊 После подтверждения будет: {confirmed + pending} {noun}")
    if role == "donat":
        lines.append(f"💰 Подтверждённая сумма: {int(total_price or 0)} ₽")
    return "\n".join(lines)


def format_collection_two_topup_caption(topup, entry) -> str:
    role = "Дилер" if topup.role == "donat" else "Спонсор"
    unit = (f"🎟 Дополнительно билетов: {topup.quantity}"
            if topup.role == "donat" else f"💎 Дополнительно алмазов: {topup.quantity}")
    payment = (f"💰 Сумма: {topup.total_price} ₽" if topup.role == "donat"
               else "💎 Денежный перевод не требуется")
    current = (entry.tickets if topup.role == "donat" else entry.ruby_amount) or 0
    return (
        "🔵 Сбор №2 — чек ДОКУПКИ\n"
        f"👤 Ник: {str(entry.game_nickname or entry.display_name or 'не указан')[:100]}\n"
        f"🏷 Тег: {str(entry.game_tag or 'не указан')[:80]}\n"
        f"🆔 Telegram ID: {topup.user_id}\n"
        f"🎭 Роль: {role}\n{unit}\n{payment}\n"
        f"✅ Уже подтверждено: {current}\n"
        f"📊 После подтверждения этого чека: {current + topup.quantity}\n"
        f"🧾 Заявка докупки №{topup.id}"
    )


async def send_collection_two_topup_offer(bot, topup):
    """Deliver a persistent, request-bound upload button, never a slot-1 button."""
    with Database() as db:
        slot = db.get_collection_slot(2)
        entry = db.get_collection_entry(2, topup.user_id)
        settings = json.loads(slot.settings_json or "{}") if slot else {}
    if slot is None or slot.status != "open" or entry is None:
        raise ValueError("Докупка второго сбора сейчас недоступна")
    summary = (
        f"🎟 Дополнительно билетов: {topup.quantity}\n"
        f"💰 К оплате: {topup.total_price} ₽\n"
        f"📝 Реквизиты:\n{settings.get('payment_details') or 'Уточните реквизиты у администратора.'}"
        if topup.role == "donat" else
        f"💎 Дополнительно алмазов: {topup.quantity}\n"
        "Денежный перевод не нужен, потребуется скриншот алмазов."
    )
    await bot.send_message(
        topup.user_id,
        f"🔵 Сбор №2 — предложение докупки №{topup.id}\n\n"
        f"{summary}\n\n"
        "После оплаты или подготовки подтверждения нажмите кнопку для отправки чека.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🧾 Отправить чек докупки №2",
                                 callback_data=f"scm2_topup_receipt:{topup.id}")
        ]]),
        parse_mode=None,
    )


@router.callback_query(F.data.startswith("topup_two_offer:"))
async def collection_two_topup_offer(callback: CallbackQuery, state: FSMContext):
    if callback.message.chat.type != "private" or not _threshold_slot_allowed(callback.from_user.id, 2):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    try:
        user_id = int(callback.data.rsplit(":", 1)[1])
        with Database() as db:
            slot = db.get_collection_slot(2)
            entry = db.get_collection_entry(2, user_id)
        if (slot is None or slot.status != "open" or slot.mode == "test"
                or entry is None or entry.role not in ("donat", "ruby")
                or entry.receipt_status != "approved"):
            raise ValueError("Докупка доступна только подтверждённому участнику открытого реального сбора №2")
    except (ValueError, IndexError) as exc:
        await callback.answer(str(exc)[:180], show_alert=True)
        return
    await state.clear()
    await state.update_data(topup_two_target=user_id)
    await state.set_state(SecondCollectionTopupAdminStates.waiting_quantity)
    unit = "билетов" if entry.role == "donat" else "алмазов"
    await callback.message.answer(
        f"🔵 Сбор №2, {entry.game_nickname or user_id}.\n"
        f"Сколько дополнительных {unit} предложить?\n"
        "Введите число от 1 до 1000. Отмена: /cancel.",
        parse_mode=None,
    )
    await callback.answer()


@router.message(SecondCollectionTopupAdminStates.waiting_quantity)
async def collection_two_topup_quantity_save(message: Message, state: FSMContext):
    if message.chat.type != "private" or not _threshold_slot_allowed(message.from_user.id, 2):
        await state.clear()
        return
    raw = (message.text or "").strip()
    if raw.lower() == "/cancel":
        await state.clear()
        await message.answer("Докупка отменена.")
        return
    if not raw.isascii() or not raw.isdecimal() or not 1 <= int(raw) <= 1000:
        await message.answer("Введите целое количество от 1 до 1000.")
        return
    target = (await state.get_data()).get("topup_two_target")
    try:
        with Database() as db:
            topup = db.create_collection_two_topup(target, int(raw), secrets.token_hex(16))
            offer_id = topup.id
    except (ValueError, TypeError) as exc:
        await message.answer(f"❌ {exc}")
        await state.clear()
        return
    await state.clear()
    await update_collection_two_slots_message(message.bot)
    try:
        await send_collection_two_topup_offer(message.bot, topup)
        await message.answer(
            f"✅ Предложение докупки №{offer_id} отправлено пользователю {target}.\n"
            "Количество будет начислено только после подтверждения чека.")
    except Exception:
        logger.exception("Не удалось отправить докупку №2 %s пользователю %s", offer_id, target)
        await message.answer(
            f"⚠️ Предложение №{offer_id} сохранено, но не доставлено. "
            "Проверьте, что пользователь запустил бота, затем нажмите «Повторить».",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="🔁 Повторить отправку",
                                     callback_data=f"topup_two_resend:{offer_id}")
            ]]),
        )


@router.callback_query(F.data.startswith("topup_two_resend:"))
async def collection_two_topup_resend(callback: CallbackQuery):
    if callback.message.chat.type != "private" or not _threshold_slot_allowed(callback.from_user.id, 2):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    try:
        with Database() as db:
            topup = db.get_collection_two_topup(int(callback.data.rsplit(":", 1)[1]))
        if topup is None or topup.status not in ("awaiting_receipt", "rejected"):
            raise ValueError("Заявка докупки уже закрыта")
        await send_collection_two_topup_offer(callback.bot, topup)
    except (ValueError, IndexError) as exc:
        await callback.answer(str(exc)[:180], show_alert=True)
        return
    except Exception:
        logger.exception("Ошибка повторной отправки докупки №2")
        await callback.answer("Сообщение не доставлено; проверьте чат пользователя", show_alert=True)
        return
    await callback.answer("✅ Предложение отправлено")


@router.callback_query(F.data.startswith("scm2_topup_receipt:"))
async def collection_two_topup_receipt_start(callback: CallbackQuery, state: FSMContext):
    if callback.message.chat.type != "private":
        await callback.answer("Откройте личный чат с ботом.", show_alert=True)
        return
    try:
        topup_id = int(callback.data.rsplit(":", 1)[1])
        with Database() as db:
            slot = db.get_collection_slot(2)
            topup = db.get_collection_two_topup(topup_id)
        if (slot is None or slot.status != "open" or topup is None
                or topup.user_id != callback.from_user.id
                or topup.status not in ("awaiting_receipt", "rejected")):
            raise ValueError("Докупка уже обработана или недоступна")
    except (ValueError, IndexError) as exc:
        await callback.answer(str(exc)[:180], show_alert=True)
        return
    await state.clear()
    await state.update_data(topup_two_id=topup_id)
    await state.set_state(SecondCollectionTopupUserStates.waiting_receipt)
    label = ("фото чека об оплате" if topup.role == "donat"
             else "скриншот алмазов без денежного перевода")
    await callback.message.answer(
        f"🔵 Докупка №{topup_id}. Пришлите {label} одним сообщением (фото или документ). "
        "Отмена: /cancel.",
        parse_mode=None,
    )
    await callback.answer()


async def deliver_collection_two_topup_receipt(bot, topup, entry) -> int:
    caption = format_collection_two_topup_caption(topup, entry)
    token = Database.collection_two_topup_token(topup)
    keyboard = collection_two_topup_review_keyboard(topup)
    recipients = sorted(set(int(uid) for uid in get_all_admin_ids()
                            if int(uid) > 0 and is_admin(int(uid))))
    async def deliver(uid):
        try:
            async def _send():
                return await bot.send_photo(uid, topup.receipt_file_id,
                                            caption=caption, reply_markup=keyboard, parse_mode=None)
            try:
                await asyncio.wait_for(_send(), timeout=12)
            except Exception:
                await asyncio.wait_for(bot.send_document(
                    uid, topup.receipt_file_id, caption=caption,
                    reply_markup=keyboard, parse_mode=None), timeout=12)
            return True
        except Exception:
            logger.exception("Не удалось доставить чек докупки №2 администратору %s", uid)
            return False
    results = await asyncio.gather(*(deliver(uid) for uid in recipients))
    return sum(results)


@router.message(SecondCollectionTopupUserStates.waiting_receipt)
async def collection_two_topup_receipt_save(message: Message, state: FSMContext):
    if message.chat.type != "private":
        return
    if (message.text or "").strip().lower() == "/cancel":
        await state.clear()
        await message.answer("Отправка чека докупки отменена.")
        return
    file_id = (message.photo[-1].file_id if message.photo else
               message.document.file_id if message.document else None)
    if not file_id:
        await message.answer("Отправьте фото или файл с подтверждением докупки.")
        return
    topup_id = (await state.get_data()).get("topup_two_id")
    try:
        with Database() as db:
            topup = db.submit_collection_two_topup_receipt(
                topup_id, message.from_user.id, file_id
            )
            entry = db.get_collection_entry(2, message.from_user.id)
            if entry is None:
                raise ValueError("Участник сбора №2 не найден")
            confirmed = entry.tickets if topup.role == "donat" else entry.ruby_amount
            pending = sum(
                item.quantity for item in db.get_collection_two_topups(
                    status="pending_review", user_id=message.from_user.id
                ) if item.role == topup.role
            )
            progress = format_collection_two_quantity_summary(
                topup.role, confirmed, pending=pending,
                total_price=entry.total_price,
            )
        await state.clear()
    except (TypeError, ValueError) as exc:
        await state.clear()
        await message.answer(f"❌ {exc}")
        return
    sent = await deliver_collection_two_topup_receipt(message.bot, topup, entry)
    notice = (
        "✅ Чек докупки №2 отправлен администраторам на проверку."
        if sent else
        "⚠️ Чек докупки №2 сохранён, но администраторам не доставлен. "
        "Он доступен в разделе «🧾 Чеки докупки на проверке»."
    )
    await message.answer(
        f"{notice}\n\n{progress}\n\n"
        "Ожидаемое количество пока не начислено: баланс обновится "
        "только после подтверждения чека администратором. "
        "Текущие данные можно посмотреть через /scm2 или «👤 Профиль».",
        parse_mode=None,
    )


@router.callback_query(F.data == "topup_two_pending")
async def collection_two_topup_pending(callback: CallbackQuery):
    if callback.message.chat.type != "private" or not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    with Database() as db:
        pending = db.get_collection_two_topups(status="pending_review")
        details = [(t, db.get_collection_entry(2, t.user_id)) for t in pending[:20]]
    await callback.message.answer(
        f"🔵 Чеки докупки №2 на проверке: {len(pending)}"
        + (" (первые 20)" if len(pending) > 20 else ""),
        parse_mode=None,
    )
    for topup, entry in details:
        if entry is None:
            continue
        kb = collection_two_topup_review_keyboard(topup)
        caption = format_collection_two_topup_caption(topup, entry)
        try:
            await callback.message.answer_photo(topup.receipt_file_id, caption=caption, reply_markup=kb, parse_mode=None)
        except Exception:
            try:
                await callback.message.answer_document(topup.receipt_file_id, caption=caption,
                                                       reply_markup=kb, parse_mode=None)
            except Exception:
                logger.exception("Не удалось показать чек докупки %s", topup.id)
                await callback.message.answer(
                    caption + "\n⚠️ Файл недоступен. Не подтверждайте до просмотра чека.",
                    parse_mode=None,
                )
    await callback.answer()


@router.callback_query(F.data.startswith("scm2_topup_review:"))
async def collection_two_topup_review(callback: CallbackQuery):
    if callback.message.chat.type != "private" or not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    try:
        parts = callback.data.split(":")
        if len(parts) != 4 or parts[1] not in ("yes", "no") or not re.fullmatch(r"[0-9a-f]{16}", parts[3]):
            raise ValueError("Кнопка подтверждения недействительна")
        decision = parts[1]
        with Database() as db:
            topup = db.review_collection_two_topup(
                int(parts[2]), approve=decision == "yes",
                admin_id=callback.from_user.id, expected_receipt_token=parts[3])
            entry = db.get_collection_entry(2, topup.user_id)
            if entry is None:
                raise ValueError("Участник сбора №2 не найден")
            confirmed = entry.tickets if topup.role == "donat" else entry.ruby_amount
            pending = sum(
                item.quantity for item in db.get_collection_two_topups(
                    status="pending_review", user_id=topup.user_id
                ) if item.role == topup.role
            )
            progress = format_collection_two_quantity_summary(
                topup.role, confirmed, pending=pending,
                total_price=entry.total_price,
            )
    except (ValueError, TypeError) as exc:
        await callback.answer(str(exc)[:180], show_alert=True)
        return
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await callback.answer("✅ Решение сохранено")
    verdict = "подтверждён" if decision == "yes" else "отклонён"
    await callback.message.answer(
        f"🔵 Сбор №2: чек докупки №{topup.id} {verdict}. "
        + ("Количество зачислено." if decision == "yes" else "Начисления не было."),
        parse_mode=None,
    )
    try:
        await callback.bot.send_message(
            topup.user_id,
            (f"✅ Сбор №2 — докупка №{topup.id} подтверждена!\n"
             f"Добавлено: +{topup.quantity} "
             + ("билетов." if topup.role == "donat" else "алмазов.")
             + f"\n\n{progress}\n\n"
             "Данные обновлены. Посмотреть их можно через /scm2 или «👤 Профиль».")
            if decision == "yes" else
            (f"❌ Сбор №2 — чек докупки №{topup.id} отклонён.\n"
             f"Дополнительные {topup.quantity} "
             + ("билета" if topup.role == "donat" else "алмазов")
             + f" не начислены.\n\n{progress}\n\n"
             "Пришлите новый файл по кнопке."),
            reply_markup=None if decision == "yes" else InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="🧾 Повторить отправку",
                                     callback_data=f"scm2_topup_receipt:{topup.id}")
            ]]),
            parse_mode=None,
        )
    except Exception:
        logger.exception("Не удалось уведомить пользователя %s о докупке №2", topup.user_id)
    await update_collection_two_slots_message(callback.bot)


@router.callback_query(F.data == "topup_choose_again")
async def topup_choose_again(callback: CallbackQuery):
    if not is_admin(callback.from_user.id) or callback.message.chat.type != "private":
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    await render_topup_slot_picker(callback.message, callback.from_user.id)
    await callback.answer()


def build_topup_start_text() -> str:
    return (
        "📦 *ДОКУПИТЬ ПАКЕТЫ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Предложить уже зарегистрированному участнику докупить билеты/рубины. "
        "Ему придёт сообщение с реквизитами и кнопкой для отправки чека - "
        "как только он отправит чек и вы подтвердите, докупленное количество "
        "добавится к тому, что у него уже есть.\n\n"
        "«🚫 Без ID» - для участников без Telegram-аккаунта (оплатили лично) - "
        "количество добавляется сразу, без чека и подтверждения.\n\n"
        "Кому предложить докупку?"
    )

async def render_topup_start_reply(message: Message, real_user_id: int):
    temp_data.setdefault(real_user_id, {})['admin_back_target'] = 'topup_picker'
    temp_data[real_user_id]["topup_collection_slot"] = 1
    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="💰 Донатеру")],
            [KeyboardButton(text="💎 Спонсору")],
            [KeyboardButton(text="🚫 Без ID")],
            [KeyboardButton(text="🔙 Назад")],
        ],
        resize_keyboard=True,
        input_field_placeholder="Докупить пакеты..."
    )
    sent = await message.answer(build_topup_start_text(), reply_markup=keyboard, parse_mode="Markdown")
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

@router.callback_query(F.data == "admin_topup_start")
async def admin_topup_start(callback: CallbackQuery):
    """Целевая точка "Назад" - как и остальные экраны этого раздела, убирает
    инлайн-клавиатуру у старого сообщения и открывает reply-версию снизу."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await render_topup_start_reply(callback.message, callback.from_user.id)
    await callback.answer()

@router.message(F.text.in_({"💰 Донатеру", "💎 Спонсору"}))
async def handle_topup_role_reply_btn(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    if temp_data.get(message.from_user.id, {}).get("topup_collection_slot") != 1:
        await message.answer("Сначала выберите сбор №1 в разделе «📦 Докупить пакеты».")
        return
    role_key = "donat" if message.text == "💰 Донатеру" else "ruby"
    placeholder = await send_message_with_background(message, "⏳", parse_mode=None)
    fake_callback = _FakeCallbackFromMessage(message, placeholder)
    await admin_topup_role(fake_callback, state, role_key=role_key)

@router.message(F.text == "🚫 Без ID")
async def handle_topup_noreg_reply_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    if temp_data.get(message.from_user.id, {}).get("topup_collection_slot") != 1:
        await message.answer("Сначала выберите сбор №1 в разделе «📦 Докупить пакеты».")
        return
    await _admin_open_via_message(message, admin_topup_noreg_start)

@router.callback_query(F.data == "admin_topup_noreg_start")
async def admin_topup_noreg_start(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    with Database() as db:
        candidates = [
            p for p in db.get_all_participants()
            if is_synthetic_no_id(p.user_id) and p.role in (ParticipantRole.DONAT, ParticipantRole.RUBY)
        ]

    if not candidates:
        await send_callback_with_background(
            callback,
            "❌ *Нет участников «Без ID»*\n\nСейчас никто не добавлен как «Без регистрации» "
            "в роли дилера или спонсора.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="admin_manage_scm")]]),
            parse_mode="Markdown"
        )
        await callback.answer()
        return

    rows = []
    for p in candidates:
        role_emoji = "💰" if p.role == ParticipantRole.DONAT else "💎"
        nick = sanitize_text(p.game_nickname) if p.game_nickname else "?"
        tag = sanitize_text(p.game_tag) if p.game_tag else "?"
        rows.append([InlineKeyboardButton(text=f"{role_emoji} {nick} | {tag}", callback_data=f"admin_topup_noreg_pick_{p.user_id}")])
    rows.append([InlineKeyboardButton(text="🔙 Назад", callback_data="admin_manage_scm")])

    await send_callback_with_background(
        callback,
        "🚫 *ДОКУПИТЬ БЕЗ ID*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Выберите участника (ник | тег):",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="Markdown"
    )
    await callback.answer()

@router.callback_query(F.data.startswith("admin_topup_noreg_pick_"))
async def admin_topup_noreg_pick(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    target_id = int(callback.data[len("admin_topup_noreg_pick_"):])
    with Database() as db:
        p = db.get_participant(target_id)
    if not p or not is_synthetic_no_id(p.user_id):
        await callback.answer("❌ Не найден", show_alert=True)
        return

    unit_label = "билетов" if p.role == ParticipantRole.DONAT else "рубинов"
    await state.update_data(topup_noreg_id=target_id, topup_noreg_unit=unit_label)
    await safe_edit_text(
        callback.message,
        f"🚫 *{sanitize_text(p.game_nickname)} | {sanitize_text(p.game_tag)}*\n\n"
        f"Сколько {unit_label} добавить? Добавится сразу, без чека:",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_topup_noreg_amount)
    await callback.answer()

@router.message(AdminStates.waiting_topup_noreg_amount)
async def process_topup_noreg_amount(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    # См. подробный комментарий у process_numeric_setting - тот же класс
    # бага: инлайн-заглушка не трогает reply-клавиатуру, "Назад" тихо
    # проглатывался бы как число.
    if message.text in KNOWN_MENU_BUTTON_TEXTS:
        await state.clear()
        await handle_admin_settings_full_btn(message)
        return

    amount = validate_input(message.text.strip() if message.text else "", 1, 1000000)
    if amount is None:
        await message.answer("❌ Введите целое положительное число")
        return

    data = await state.get_data()
    target_id = data.get('topup_noreg_id')
    await state.clear()

    try:
        with Database() as db:
            p = db.get_participant(target_id)
            if not p or not is_synthetic_no_id(p.user_id):
                await message.answer("❌ Участник не найден, начните заново.")
                return
            updated = db.add_primary_no_id_quantity(target_id, amount)
            new_total = (updated.tickets if updated.role == ParticipantRole.DONAT
                         else updated.ruby_amount)
    except ValueError as exc:
        await message.answer(f"❌ {exc}", parse_mode=None)
        return

    unit_label = data.get('topup_noreg_unit', 'шт.')
    await message.answer(
        f"✅ Добавлено {amount} {unit_label}. Теперь всего: {new_total} {unit_label}.",
        parse_mode="Markdown"
    )

@router.callback_query(F.data.startswith("admin_topup_role_"))
async def admin_topup_role(callback: CallbackQuery, state: FSMContext, role_key: str = None):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    if role_key is None:
        role_key = callback.data[len("admin_topup_role_"):]
    role = ParticipantRole.DONAT if role_key == 'donat' else ParticipantRole.RUBY
    role_label = "💰 Донатер" if role_key == 'donat' else "💎 Спонсор"

    await state.update_data(topup_role=role.value, topup_role_label=role_label)
    await send_callback_with_background(
        callback,
        f"📦 *ДОКУПКА: {role_label}*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Введите игровой тег участника или его Telegram ID:",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="admin_manage_scm")]]
        ),
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_topup_target)
    await callback.answer()

@router.message(AdminStates.waiting_topup_target)
async def process_topup_target(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещён")
        return

    if message.text in KNOWN_MENU_BUTTON_TEXTS:
        await state.clear()
        await handle_admin_settings_full_btn(message)
        return

    raw = message.text.strip()
    data = await state.get_data()
    role = ParticipantRole(data.get('topup_role'))
    role_label = data.get('topup_role_label', get_role_name(role))

    with Database() as db:
        if raw.lstrip('-').isdigit():
            participant = db.get_participant(int(raw))
        else:
            participant = db.get_participant_by_username(raw) or \
                          db.db.query(Participant).filter(Participant.game_tag.ilike(raw)).first()

    if not participant:
        await message.answer(
            "❌ Участник не найден. Введите его игровой тег или Telegram ID ещё раз:"
        )
        return

    if participant.role != role:
        await message.answer(
            f"❌ У этого участника роль «{get_role_name(participant.role)}», а не «{role_label}». "
            "Введите другого участника или отмените."
        )
        return

    if participant.receipt_status == 'pending':
        await message.answer(
            "⚠️ У этого участника уже есть чек на проверке - дождитесь решения "
            "по нему, прежде чем предлагать новую докупку."
        )
        return

    await state.update_data(
        topup_user_id=participant.user_id,
        topup_name=participant.name
    )

    current_line = (
        f"Сейчас у него: {participant.tickets} билетов" if role == ParticipantRole.DONAT
        else f"Сейчас у него: {participant.ruby_amount} 💎"
    )
    unit_label = "билетов" if role == ParticipantRole.DONAT else "рубинов"
    await message.answer(
        f"✅ Найден: *{sanitize_text(participant.name)}*\n{current_line}\n\n"
        f"Сколько {unit_label} предложить докупить? Введите число:",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_topup_target_amount)

@router.message(AdminStates.waiting_topup_target_amount)
async def process_topup_target_amount(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещён")
        return

    if message.text in KNOWN_MENU_BUTTON_TEXTS:
        await state.clear()
        await handle_admin_settings_full_btn(message)
        return

    amount = validate_input(message.text.strip() if message.text else "", 1, 100000)
    if amount is None:
        await message.answer("❌ Введите целое число от 1 и больше")
        return

    data = await state.get_data()
    role = ParticipantRole(data.get('topup_role'))
    target_name = data.get('topup_name', '')

    total_price = amount * get_price_per_ticket() if role == ParticipantRole.DONAT else 0
    unit_label = "билетов" if role == ParticipantRole.DONAT else "рубинов"
    price_line = f"\n💵 Сумма: {total_price}₽" if role == ParticipantRole.DONAT else ""

    await state.update_data(topup_amount=amount, topup_total_price=total_price)

    text = (
        "🔎 *ПРОВЕРЬТЕ ПРЕДЛОЖЕНИЕ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"👤 Кому: {sanitize_text(target_name)}\n"
        f"📦 Докупка: {amount} {unit_label}{price_line}\n\n"
        "Отправить это предложение участнику?"
    )
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Да, отправить", callback_data="admin_topup_confirm")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_manage_scm")]
    ])
    await message.answer(text, reply_markup=keyboard, parse_mode="Markdown")
    await state.set_state(None)

@router.callback_query(F.data == "admin_topup_confirm")
async def admin_topup_confirm(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    data = await state.get_data()
    role = ParticipantRole(data.get('topup_role'))
    target_user_id = data.get('topup_user_id')
    amount = data.get('topup_amount')
    total_price = data.get('topup_total_price', 0)

    if not target_user_id or not amount:
        await callback.answer("❌ Данные потерялись, начните заново", show_alert=True)
        await state.clear()
        return

    with Database() as db:
        db.update_participant(target_user_id, {
            'pending_role': role,
            'pending_tickets': amount if role == ParticipantRole.DONAT else 0,
            'pending_ruby_amount': amount if role == ParticipantRole.RUBY else 0,
            'pending_total_price': total_price,
        })

    await state.clear()

    unit_label = "билетов" if role == ParticipantRole.DONAT else "рубинов"
    pay_info = get_active_payment_info()

    if role == ParticipantRole.DONAT:
        target_text = (
            f"📦 *Вам предложено докупить {amount} билетов!*\n\n"
            f"💵 Сумма: {total_price}₽\n"
            f"💳 Способ: {pay_info['method_name']}\n"
            f"📝 Реквизиты: {pay_info['details']}\n\n"
            "Когда оплатите - нажмите кнопку ниже и отправьте скрин оплаты."
        )
    else:
        target_text = (
            f"📦 *Вам предложено докупить {amount} 💎!*\n\n"
            f"💳 Способ: {pay_info['method_name']}\n"
            f"📝 Реквизиты: {pay_info['details']}\n\n"
            "Когда пополните - нажмите кнопку ниже и отправьте скрин рубинов."
        )

    try:
        await callback.bot.send_message(
            resolve_chat_id(target_user_id),
            target_text,
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="✅ Я оплатил, отправить чек", callback_data="topup_send_receipt")]]
            ),
            parse_mode="Markdown"
        )
        await safe_edit_text(
            callback.message,
            f"✅ *Предложение отправлено!*\n\nУчастник получил сообщение с реквизитами на {amount} {unit_label}.",
            parse_mode="Markdown"
        )
    except Exception as e:
        logger.warning(f"Не удалось отправить предложение докупки {target_user_id}: {e}")
        await safe_edit_text(
            callback.message,
            "⚠️ *Не удалось отправить сообщение участнику*\n\n"
            "Скорее всего он ни разу не писал боту (`/start`) - бот не может "
            "написать ему первым. Данные докупки сохранены, попросите его "
            "запустить бота и повторите отправку.",
            parse_mode="Markdown"
        )
    await callback.answer()

@router.callback_query(F.data == "topup_send_receipt")
async def topup_send_receipt(callback: CallbackQuery, state: FSMContext):
    with Database() as db:
        user_id = db.get_effective_user_id(callback.from_user.id)
        participant = db.get_participant(user_id)

    if not participant or participant.pending_role not in (ParticipantRole.DONAT, ParticipantRole.RUBY):
        await callback.answer("❌ Предложение не найдено или уже обработано", show_alert=True)
        return

    unit_text = (
        f"{participant.pending_tickets} билетов"
        if participant.pending_role == ParticipantRole.DONAT
        else f"{participant.pending_ruby_amount} 💎"
    )
    await safe_edit_text(
        callback.message,
        f"🧾 *Пришлите скрин оплаты* ({unit_text}) - администратор проверит и добавит их к вашему аккаунту.",
        parse_mode="Markdown"
    )
    await state.set_state(RegistrationStates.waiting_receipt)
    await callback.answer()

@router.callback_query(F.data == "admin_exit")
async def admin_exit(callback: CallbackQuery):
    await send_callback_with_background(callback, 
        "👋 *Вы вышли из панели администратора*",
        parse_mode="Markdown"
    )
    is_admin_user = is_admin(callback.from_user.id)
    await callback.message.answer(
        "🔙 Главное меню:",
        reply_markup=await main_keyboard_for(callback.from_user.id, is_admin_user)
    )
    await callback.answer()

# ===== АВТОРЕЖИМ (мастер настройки + открытие сбора одним прогоном) =====

@router.callback_query(F.data == "admin_auto_mode_start")
async def admin_auto_mode_start(callback: CallbackQuery, state: FSMContext, *, collection_slot: int = 1):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    if collection_slot not in (1, 2):
        await callback.answer("Некорректный номер сбора", show_alert=True)
        return
    await state.clear()
    await state.update_data(collection_slot=collection_slot)
    await send_callback_with_background(
        callback,
        "🤖 *АВТОРЕЖИМ - КАК ЭТО РАБОТАЕТ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "*1. Запуск.* Мастер из 15 шагов (анонс, время, оплата, реквизиты, "
        "номер вечеринки, лимиты и билеты донатеров, лимиты спонсоров, "
        "гости, рандомайзер) - в конце публикует анонс в группу "
        "и сразу открывает сбор.\n\n"
        "*2. Пока сбор идёт.* Участники пишут `+ник` в теме «Ники и теги», "
        "жмут «Участвовать», выбирают роль, шлют чек - вы подтверждаете. "
        "В группе висит обновляемое «Свободные места».\n\n"
        "*3. За час до начала.* Если места ещё не все заняты - вам придёт "
        "предложение продлить сбор (можно согласиться и указать новое время, "
        "можно отказаться - тогда всё идёт по расписанию).\n\n"
        "*4. За 30 минут до начала.* Участникам и в группу уходит напоминание "
        "с кнопкой «Войти в игру».\n\n"
        "*5. Завершение.* Либо вы сами жмёте «🎯 Завершить сбор» (обычно когда "
        "игра уже прошла), либо бот сам через час после начала времени "
        "закрывает всё автоматически - в обоих случаях: прощальное сообщение "
        "участникам, полный сброс всех в ожидание, статистика обнуляется, "
        "делается бэкап.\n\n"
        "Все автоматические шаги переживают перезапуск бота и срабатывают "
        "ровно один раз на каждое установленное время.\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "Готовы настроить? Погнали 👇",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="▶️ Начать настройку", callback_data="admin_auto_mode_begin")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_main")]
        ]),
        parse_mode="Markdown"
    )
    await callback.answer()

@router.callback_query(F.data == "admin_auto_mode_begin")
async def admin_auto_mode_begin(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    await send_callback_with_background(
        callback,
        "🤖 *АВТОРЕЖИМ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "*Шаг 1 из 15.* Введите текст анонса (то, что увидят в группе):",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="admin_main")]]
        ),
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_auto_announce)
    await callback.answer()

@router.message(AdminStates.waiting_auto_announce)
async def process_auto_announce(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    text = message.text.strip() if message.text else ""
    if not text:
        await message.answer("❌ Текст не может быть пустым. Введите текст анонса:")
        return

    await state.update_data(auto_announce=text)
    await message.answer(
        "*Шаг 2 из 15.* Введите время начала (например `14:00`):",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_auto_time)

@router.message(AdminStates.waiting_auto_time)
async def process_auto_time(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    time_str = message.text.strip() if message.text else ""
    if not re.match(r'^\d{1,2}:\d{2}$', time_str):
        await message.answer("❌ Формат времени: ЧЧ:ММ, например `14:00`. Введите ещё раз:", parse_mode="Markdown")
        return

    await state.update_data(auto_time=time_str)
    await message.answer(
        "*Шаг 3 из 15.* Выберите способ оплаты:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="💳 СБП", callback_data="auto_payment_sbp")],
            [InlineKeyboardButton(text="🏢 Самозанятый", callback_data="auto_payment_self_employed")],
            [InlineKeyboardButton(text="🏛 ИП", callback_data="auto_payment_ip")],
        ]),
        parse_mode="Markdown"
    )

@router.callback_query(F.data.startswith("auto_payment_"))
async def process_auto_payment_method(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    method = callback.data[len("auto_payment_"):]
    method_name = config.PAYMENT_METHODS.get(method, method)
    await state.update_data(auto_payment_method=method, auto_payment_method_name=method_name)

    await safe_edit_text(
        callback.message,
        f"✅ Способ: {method_name}\n\n"
        "*Шаг 4 из 15.* Введите номер телефона для оплаты:",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_auto_payment_phone)
    await callback.answer()

@router.message(AdminStates.waiting_auto_payment_phone)
async def process_auto_payment_phone(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    phone = message.text.strip() if message.text else ""
    if not phone:
        await message.answer("❌ Введите номер телефона:")
        return

    await state.update_data(auto_payment_phone=phone)
    await message.answer(
        "*Шаг 5 из 15.* Следующим сообщением введите банк:",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_auto_payment_bank)

@router.message(AdminStates.waiting_auto_payment_bank)
async def process_auto_payment_bank(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    bank = message.text.strip() if message.text else ""
    if not bank:
        await message.answer("❌ Введите банк:")
        return

    await state.update_data(auto_payment_bank=bank)
    await message.answer(
        "*Шаг 6 из 15.* Комментарий к оплате (например «На поддержку игры») - "
        "участники увидят его рядом с реквизитами. Если не нужен - отправьте `-`:",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_auto_payment_comment)

@router.message(AdminStates.waiting_auto_payment_comment)
async def process_auto_payment_comment(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    comment = message.text.strip() if message.text else ""
    if comment == "-":
        comment = ""

    await state.update_data(auto_payment_comment=comment)
    await message.answer(
        f"*Шаг 7 из 15.* Сколько всего будет вечеринок (сейчас стоит {get_party_count()})?",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_auto_party_count)

@router.message(AdminStates.waiting_auto_party_count)
async def process_auto_party_count(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    count = validate_input(message.text.strip() if message.text else "", 1, 1000000)
    if count is None:
        await message.answer("❌ Введите целое число")
        return

    await state.update_data(auto_party_count=count)
    await message.answer(
        "*Шаг 8 из 15.* Сколько мест (билетов) для донатеров?",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_auto_max_donat)

@router.message(AdminStates.waiting_auto_max_donat)
async def process_auto_max_donat(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    count = validate_input(message.text.strip() if message.text else "", 0, 10000)
    if count is None:
        await message.answer("❌ Введите целое число")
        return

    await state.update_data(auto_max_donat=count)
    await message.answer(
        "*Шаг 9 из 15.* Сколько билетов всего для донатеров (общий пул, "
        "не путать с местами - один донатер может взять больше одного билета)?",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_auto_max_tickets)

@router.message(AdminStates.waiting_auto_max_tickets)
async def process_auto_max_tickets(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    count = validate_input(message.text.strip() if message.text else "", 0, 1000000)
    if count is None:
        await message.answer("❌ Введите целое число")
        return

    await state.update_data(auto_max_tickets=count)
    await message.answer(
        "*Шаг 10 из 15.* Сколько билетов минимально для донатеров?",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_auto_min_tickets)

@router.message(AdminStates.waiting_auto_min_tickets)
async def process_auto_min_tickets(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    count = validate_input(message.text.strip() if message.text else "", 1, 10000)
    if count is None:
        await message.answer("❌ Введите целое число")
        return

    await state.update_data(auto_min_tickets=count)
    await message.answer(
        "*Шаг 11 из 15.* Сколько стоит 1 билет (в рублях)?",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_auto_price_per_ticket)

@router.message(AdminStates.waiting_auto_price_per_ticket)
async def process_auto_price_per_ticket(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    count = validate_input(message.text.strip() if message.text else "", 1, 1000000)
    if count is None:
        await message.answer("❌ Введите целое число")
        return

    await state.update_data(auto_price_per_ticket=count)
    await message.answer(
        "*Шаг 12 из 15.* Сколько мест для спонсоров?",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_auto_max_ruby)

@router.message(AdminStates.waiting_auto_max_ruby)
async def process_auto_max_ruby(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    count = validate_input(message.text.strip() if message.text else "", 0, 10000)
    if count is None:
        await message.answer("❌ Введите целое число")
        return

    await state.update_data(auto_max_ruby=count)
    await message.answer(
        "*Шаг 13 из 15.* Сколько минимальное количество рубинов для спонсоров?",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_auto_min_ruby)

@router.message(AdminStates.waiting_auto_min_ruby)
async def process_auto_min_ruby(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    count = validate_input(message.text.strip() if message.text else "", 1, 1000000)
    if count is None:
        await message.answer("❌ Введите целое число")
        return

    await state.update_data(auto_min_ruby=count)
    await message.answer(
        "*Шаг 14 из 15.* Сколько мест для гостей?",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_auto_max_guest)

@router.message(AdminStates.waiting_auto_max_guest)
async def process_auto_max_guest(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    count = validate_input(message.text.strip() if message.text else "", 0, 10000)
    if count is None:
        await message.answer("❌ Введите целое число")
        return

    await state.update_data(auto_max_guest=count)
    await message.answer(
        "*Шаг 15 из 15.* Подключить рандомайзер гостей?\n\n"
        "Если включить - как только заполнятся ВСЕ места донатеров и спонсоров, "
        "бот сам разыграет гостевые места случайно среди тех, кто уже написал "
        "боту и ждёт роли (⏳ «Ожидают выбора роли»), и пришлёт вам финальный "
        "список с кнопкой «🎮 Пригласить в игру».\n\n"
        "Если выключить - можно будет запустить рандомайзер вручную в любой "
        "момент через «🎲 Гости SCM».",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Да, подключить", callback_data="auto_randomizer_yes")],
            [InlineKeyboardButton(text="❌ Нет, вручную", callback_data="auto_randomizer_no")],
        ]),
        parse_mode="Markdown"
    )
    await state.set_state(None)

@router.callback_query(F.data.in_({"auto_randomizer_yes", "auto_randomizer_no"}))
async def process_auto_randomizer_choice(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    enabled = callback.data == "auto_randomizer_yes"
    await state.update_data(auto_randomizer_enabled=enabled)
    data = await state.get_data()
    selected_slot = data.get("collection_slot", 1)

    details_preview = f"📱 {sanitize_text(data['auto_payment_phone'])}\n🏦 {sanitize_text(data['auto_payment_bank'])}"
    if data.get('auto_payment_comment'):
        details_preview += f"\n💬 {sanitize_text(data['auto_payment_comment'])}"
    randomizer_line = "✅ Включён" if enabled else "❌ Выключен (вручную)"
    test_mode_line = "\n🧪 *Это ТЕСТОВЫЙ сбор* - участники запишутся без чека, реквизиты уйдут только после «Перевести в реальный сбор»\n" if data.get('test_mode') else ""
    text = (
        f"🔎 *СБОР №{selected_slot} — ПРОВЕРЬТЕ ПЕРЕД ПУБЛИКАЦИЕЙ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        f"{test_mode_line}\n"
        f"📝 *Анонс:*\n{sanitize_text(data['auto_announce'])}\n\n"
        f"🕐 *Время:* {data['auto_time']}\n"
        f"💳 *Оплата:* {data['auto_payment_method_name']}\n{details_preview}\n\n"
        f"🕺 *Вечеринок:* {data['auto_party_count']}\n\n"
        f"💰 *Мест донатерам:* {data['auto_max_donat']}\n"
        f"🎫 *Билетов всего:* {data['auto_max_tickets']}\n"
        f"🎫 *Мин. билетов:* {data['auto_min_tickets']}\n"
        f"💵 *Цена билета:* {data['auto_price_per_ticket']}₽\n\n"
        f"💎 *Мест спонсорам:* {data['auto_max_ruby']}\n"
        f"💎 *Мин. рубинов:* {data['auto_min_ruby']}\n\n"
        f"🎲 *Мест гостям:* {data['auto_max_guest']}\n"
        f"🎰 *Рандомайзер гостей:* {randomizer_line}\n\n"
        "Опубликовать анонс и открыть сбор с этими настройками?"
    )
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Опубликовать и открыть сбор", callback_data="admin_auto_mode_confirm")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_main")]
    ])
    await safe_edit_text(callback.message, text, reply_markup=keyboard, parse_mode="Markdown")
    await callback.answer()


def build_collection_two_wizard_settings(data: dict, mode: str, existing: dict) -> dict:
    """Translate the existing №1 wizard answers into №2-local settings.

    Never read or write global party_* settings. Old standalone second-collection
    tariffs are retained where present; no monetary tariff is invented for
    sponsors who are showing in-game rubies rather than paying cash.
    """
    if mode not in ("auto", "manual", "test"):
        raise ValueError("Недопустимый режим")
    prefix = "manual" if mode == "manual" else "auto"
    is_manual = mode == "manual"
    donat_enabled = (bool(data.get("manual_include_donat")) if is_manual
                     else bool(data.get("auto_max_donat", 0)))
    ruby_enabled = (bool(data.get("manual_include_ruby")) if is_manual
                    else bool(data.get("auto_max_ruby", 0)))

    def whole(name, minimum=0, maximum=1000000, default=None):
        value = data.get(f"{prefix}_{name}", default)
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(f"Укажите корректное число: {name} ({minimum}–{maximum})")
        return value

    raw_time = data.get(f"{prefix}_time", "")
    if not isinstance(raw_time, str) or not re.fullmatch(r"\d{1,2}:\d{2}", raw_time):
        raise ValueError("Введите время начала в формате ЧЧ:ММ")
    hour, minute = map(int, raw_time.split(":"))
    if hour > 23 or minute > 59:
        raise ValueError("Время начала должно быть от 00:00 до 23:59")
    start_time = f"{hour:02d}:{minute:02d}"

    announce = data.get(f"{prefix}_announce", "")
    if not isinstance(announce, str) or not announce.strip():
        raise ValueError("Введите анонс второго сбора")

    max_donat = whole("max_donat", 0, 1000) if donat_enabled else 0
    max_ruby = whole("max_ruby", 0, 1000) if ruby_enabled else 0
    max_guest = whole("max_guest", 0, 1000, 0)
    min_tickets = whole("min_tickets", 0, 1000) if donat_enabled else 0
    max_tickets = whole("max_tickets", 0, 1000000) if donat_enabled else 0
    min_ruby = whole("min_ruby", 0, 1000) if ruby_enabled else 0
    if donat_enabled and (max_donat < 1 or max_tickets < 1 or
                          min_tickets < 1 or min_tickets > max_tickets):
        raise ValueError("Проверьте лимиты и минимальное количество билетов")
    if ruby_enabled and (max_ruby < 1 or min_ruby < 1):
        raise ValueError("Проверьте лимит спонсоров и минимум рубинов")

    # The manual sponsors-only wizard has no ticket price; no dealer can
    # register in that mode, so retain the previous rate or a non-used sentinel.
    previous_ticket = existing.get("ticket_price")
    ticket_price = (
        whole("price_per_ticket", 1, 1000000) if donat_enabled else
        previous_ticket if type(previous_ticket) is int and previous_ticket > 0 else 1
    )
    old_ruby_rate = existing.get("ruby_price")
    ruby_price = (old_ruby_rate if type(old_ruby_rate) is int and
                  1 <= old_ruby_rate <= 1000000 else 1)
    payment_method = data.get(f"{prefix}_payment_method", "") if donat_enabled else ""
    payment_phone = data.get(f"{prefix}_payment_phone", "") if donat_enabled else ""
    payment_bank = data.get(f"{prefix}_payment_bank", "") if donat_enabled else ""
    payment_comment = data.get(f"{prefix}_payment_comment", "") if donat_enabled else ""
    if donat_enabled and (not payment_method or not payment_phone or not payment_bank):
        raise ValueError("Заполните реквизиты оплаты второго сбора")
    payment_details = (
        f"📱 {str(payment_phone)}\n"
        f"🏦 {str(payment_bank)}"
    ) if donat_enabled else ""
    if donat_enabled and payment_comment:
        payment_details += f"\n💬 {str(payment_comment)}"

    # SCM Party sponsor registrations use in-game rubies: confirmation is a
    # screenshot, not a cash transfer. Keep legacy ruby_price for schema
    # compatibility, but do not invent a new monetary charge in this wizard.
    sponsor_payment_required = False
    return {
        "start_time": start_time,
        "announcement_text": announce.strip(),
        "ticket_price": ticket_price,
        "ruby_price": ruby_price,
        "max_donat": max_donat, "max_ruby": max_ruby, "max_guest": max_guest,
        "max_tickets": max_tickets, "min_tickets": min_tickets, "min_ruby": min_ruby,
        "party_count": whole("party_count", 1, 1000000) if donat_enabled else 0,
        "payment_method": payment_method or "",
        "payment_details": payment_details,
        "auto_randomizer_enabled": bool(data.get(f"{prefix}_randomizer_enabled", False)),
        "sponsor_payment_required": bool(sponsor_payment_required),
        "auto_open_enabled": False,
        "test_mode": mode == "test",
        "allow_donat": donat_enabled,
        "allow_ruby": ruby_enabled,
    }


async def publish_collection_two_from_wizard(callback: CallbackQuery, state: FSMContext,
                                              data: dict, *, mode: str):
    """Publish the selected second round without touching SCM Party №1."""
    if not is_super_admin(callback.from_user.id) or callback.message.chat.type != "private":
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    try:
        with Database() as db:
            slot = db.get_collection_slot(2)
            if slot is None or not slot.chat_id or not slot.topic_id:
                raise ValueError("Сначала привяжите топик сбора №2")
            if slot.status != "draft":
                raise ValueError("Сбор №2 уже активен или не подготовлен; создайте новый раунд")
            settings = build_collection_two_wizard_settings(
                data, mode, json.loads(slot.settings_json or "{}")
            )
            chat_id, topic_id = slot.chat_id, slot.topic_id
        if (chat_id == get_welcome_chat_id() and topic_id == get_welcome_topic_id()):
            raise ValueError("Для сбора №2 привяжите отдельный топик, не топик №1")
    except (ValueError, TypeError, AttributeError) as exc:
        await callback.answer(str(exc)[:180], show_alert=True)
        return

    announcement = settings["announcement_text"]
    if settings["max_donat"]:
        announcement += f"\n🎫 Минимум билетов для дилера: {settings['min_tickets']}"
    if settings["max_ruby"]:
        announcement += f"\n💎 Минимум алмазов для участия: {settings['min_ruby']}"
    await callback.answer("⏳ Публикую второй сбор...")
    try:
        await safe_edit_text(callback.message, "⏳ Публикация анонса сбора №2...",
                             parse_mode=None)
    except Exception:
        pass
    try:
        bot_info = await callback.bot.get_me()
        markup = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(
                text="🎟 Перейти к боту для участия",
                url=f"https://t.me/{bot_info.username}?start=join",
            ),
        ]])
        sent = await callback.bot.send_message(
            chat_id, announcement, message_thread_id=topic_id,
            reply_markup=markup, parse_mode=None,
        )
    except Exception as exc:
        logger.exception("Не удалось опубликовать второй сбор")
        await callback.message.answer(f"❌ Анонс сбора №2 не опубликован: {str(exc)[:180]}")
        return
    try:
        with Database() as db:
            db.launch_collection_two_from_wizard(
                mode=mode, settings=settings, announcement_message_id=sent.message_id,
            )
    except Exception as exc:
        logger.exception("Не удалось сохранить запуск второго сбора")
        try:
            await callback.bot.delete_message(chat_id, sent.message_id)
        except Exception:
            logger.exception("Не удалось удалить неподтверждённый анонс сбора №2")
        await callback.message.answer(
            "❌ Сбор №2 не открыт: " + str(exc)[:180] +
            ". Данные сбора №1 не изменены. Проверьте привязку топика и попробуйте снова."
        )
        return
    await state.clear()
    await update_collection_two_slots_message(callback.bot)
    # Notify only after both the topic post and the DB launch succeed.
    # The slot-two button must not enter the slot-one participant flow.
    try:
        await notify_pending_users_collection_started(
            callback.bot,
            f"🎉 Начался сбор SCM Party №2!\n\nВремя: {settings['start_time']}\n"
            "Нажмите кнопку и выберите второй сбор:",
            deep_link=f"https://t.me/{bot_info.username}?start=join",
            collection_slot=2,
        )
    except Exception:
        logger.exception("Сбор №2 открыт, но рассылка уведомлений не завершена")
    await callback.message.answer(
        f"✅ 🔵 Сбор №2 ({'Тестовый' if mode == 'test' else 'Ручной' if mode == 'manual' else 'Авторежим'}) "
        f"открыт на {settings['start_time']}. Анонс опубликован в топике №2. "
        "Первый сбор не затронут."
    )


@router.callback_query(F.data == "admin_auto_mode_confirm")
async def admin_auto_mode_confirm(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    data = await state.get_data()
    required = ('auto_announce', 'auto_time', 'auto_payment_method', 'auto_payment_phone',
                'auto_payment_bank', 'auto_party_count', 'auto_max_donat', 'auto_max_tickets',
                'auto_min_tickets', 'auto_price_per_ticket', 'auto_max_ruby', 'auto_min_ruby',
                'auto_max_guest', 'auto_randomizer_enabled')
    if not all(k in data for k in required):
        await callback.answer("❌ Данные потерялись, начните заново", show_alert=True)
        await state.clear()
        return

    # Never execute the legacy slot-1 publisher for slot 2.
    if data.get("collection_slot") == 2:
        await publish_collection_two_from_wizard(
            callback, state, data, mode="test" if data.get("test_mode") else "auto"
        )
        return

    chat_id = get_welcome_chat_id()
    if not chat_id:
        await callback.answer("❌ Группа не привязана (Привязка к группе)", show_alert=True)
        return

    # БАГ, который это чинит: раньше callback.answer() вызывался только в
    # самом конце - ПОСЛЕ рассылки всем "ожидающим роли" (десятки-сотни
    # человек, с задержкой между каждым - легко больше 10-15 секунд). Telegram
    # даёт на ответ на callback query гораздо меньше времени - запрос успевал
    # "протухнуть", и await callback.answer() падал с "query is too old and
    # response timeout expired", ронял весь хендлер с необработанным
    # исключением (даже несмотря на то что публикация и рассылка к этому
    # моменту уже реально прошли) - админ видел "Произошла ошибка", хотя по
    # факту всё сработало. Хуже того: кнопка "▶️ Опубликовать" оставалась
    # активной все эти секунды - при повторном нетерпеливом тапе запускалась
    # ВТОРАЯ параллельная публикация+рассылка (дубли анонса и уведомлений).
    # Теперь: отвечаем на callback СРАЗУ, и сразу же убираем клавиатуру с
    # кнопкой "Опубликовать" (заменяем на "⏳ Публикую..."), чтобы повторный
    # тап был физически невозможен, пока рассылка идёт.
    await callback.answer("⏳ Публикую и рассылаю...")
    try:
        await safe_edit_text(callback.message, "⏳ *Публикую анонс и рассылаю уведомления...*", parse_mode="Markdown")
    except Exception:
        pass

    comment = data.get('auto_payment_comment', '')
    # БАГ, который это чинит: details сохраняется в payment_details_{method} и
    # потом показывается КАЖДОМУ участнику с parse_mode="Markdown" - если
    # телефон/банк/комментарий содержат неэкранированные _/*/`/[ (например
    # "на_карту"), у ВСЕХ участников вместо реквизитов вылезала "❌ Произошла
    # ошибка" при попытке оплаты, пока админ не замечал и не переисправлял.
    details = f"📱 {sanitize_text(data['auto_payment_phone'])}\n🏦 {sanitize_text(data['auto_payment_bank'])}"
    if comment:
        details += f"\n💬 {sanitize_text(comment)}"

    with Database() as db:
        db.set_setting('party_announce_text', data['auto_announce'])
        set_party_time(db, data['auto_time'])
        db.set_setting('payment_method', data['auto_payment_method'])
        db.set_setting(f"payment_details_{data['auto_payment_method']}", details)
        db.set_setting('party_count', str(data['auto_party_count']))
        db.set_setting('max_donat', str(data['auto_max_donat']))
        db.set_setting('max_tickets', str(data['auto_max_tickets']))
        db.set_setting('min_tickets_override', str(data['auto_min_tickets']))
        db.set_setting('price_per_ticket', str(data['auto_price_per_ticket']))
        db.set_setting('max_ruby', str(data['auto_max_ruby']))
        db.set_setting('min_ruby_override', str(data['auto_min_ruby']))
        db.set_setting('max_guest', str(data['auto_max_guest']))
        db.set_setting('auto_randomizer_enabled', '1' if data['auto_randomizer_enabled'] else '0')
        db.set_setting('randomizer_triggered', '')  # новый сбор - рандомайзер сможет сработать снова

    # БАГ (фича), который это чинит: в анонсе, который видит группа ДО того,
    # как жать "🎟 Перейти к боту", не было видно минимальных порогов -
    # человек узнавал, что от него требуется минимум N билетов/рубинов, уже
    # ПОСЛЕ того, как начал регистрацию в личке. Дописываем эту информацию
    # прямо в публикуемый текст анонса, под тем, что ввёл админ.
    threshold_lines = []
    if data['auto_max_donat'] > 0:
        threshold_lines.append(f"🎫 Минимум билетов для дилера: {data['auto_min_tickets']}")
    if data['auto_max_ruby'] > 0:
        threshold_lines.append(f"💎 Минимум рубинов для участия: {data['auto_min_ruby']}")
    announce_with_thresholds = data['auto_announce']
    if threshold_lines:
        announce_with_thresholds += "\n\n" + "\n".join(threshold_lines)

    bot_info = await callback.bot.get_me()
    deep_link = f"https://t.me/{bot_info.username}?start=join"
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🎟 Перейти к боту для участия", url=deep_link)]]
    )

    try:
        sent = await callback.bot.send_message(
            chat_id,
            announce_with_thresholds,
            message_thread_id=get_welcome_topic_id(),
            reply_markup=kb,
            parse_mode="Markdown"
        )
    except Exception as e:
        # callback.answer() уже вызван выше (до этого места) - повторный вызов
        # сам по себе упал бы ошибкой ("callback query already answered"),
        # поэтому об ошибке сообщаем через редактирование сообщения, а не
        # через callback.answer().
        try:
            await safe_edit_text(callback.message, f"❌ *Не удалось опубликовать анонс:*\n{e}", parse_mode="Markdown")
        except Exception:
            pass
        return

    with Database() as db:
        db.set_setting('announcement_message_id', str(sent.message_id))
        db.set_setting('announcement_chat_id', str(chat_id))
        mark_collection_opened(db)
        # БАГ, который это чинит: "Собрано SCM" (total_revenue) - накопительный
        # счётчик, который раньше обнулялся ТОЛЬКО при явном закрытии/
        # завершении предыдущего сбора. Если предыдущий сбор не закрывали
        # явной кнопкой (или новый сбор с другим набором ролей открыли поверх
        # него), сумма от старого донатерского сбора "протекала" в новый -
        # даже если в новом донатеров вообще нет. Обнуляем прямо здесь, в
        # момент открытия, а не полагаемся только на закрытие предыдущего.
        db.reset_stats()
        # БАГ (фича), который это чинит: "🔍 Сбор проверка" ведёт через ЭТОТ
        # ЖЕ мастер (см. admin_test_mode_start), просто с флагом test_mode в
        # данных состояния - реквизиты оплаты и все лимиты заполняются один
        # раз, как в обычном Авторежиме. Разница только в этом флаге: пока
        # collection_test_mode='1', регистрация роли не требует чека (см.
        # is_collection_test_mode() в process_ticket_count/process_ruby_custom).
        # "Перевести в реальный сбор" использует УЖЕ заполненные здесь
        # реквизиты - второй раз их вводить не нужно.
        db.set_setting('collection_test_mode', '1' if data.get('test_mode') else '0')
        db.set_setting('collection_created_by', str(callback.from_user.id))
        db.set_setting('collection_created_by_name', callback.from_user.full_name)

    await maybe_trigger_auto_randomizer(callback.bot)
    await notify_pending_users_collection_started(
        callback.bot,
        f"🎉 *Начался сбор SCM Party!*\n\nВремя: {data['auto_time']}\nМожете участвовать - жмите кнопку ниже:",
        deep_link=deep_link
    )

    await state.clear()
    randomizer_line = "✅ Включён" if data['auto_randomizer_enabled'] else "❌ Выключен"
    test_mode_note = (
        "\n🧪 *Это тестовый сбор* - участники записываются без чека. Когда "
        "наберёте нужное количество - «🧪 Тестовый сбор» → «✅ Перевести в "
        "реальный сбор» разошлёт всем уже готовые реквизиты.\n"
        if data.get('test_mode') else ""
    )
    await safe_edit_text(
        callback.message,
        "✅ *Готово! Анонс опубликован, сбор открыт.*\n"
        f"{test_mode_note}\n"
        f"🕐 Время: {data['auto_time']}\n"
        f"🕺 Номер вечеринки: {data['auto_party_count']}\n\n"
        f"💰 Мест донатерам: {data['auto_max_donat']} (билетов всего {data['auto_max_tickets']}, "
        f"мин. {data['auto_min_tickets']} на человека, {data['auto_price_per_ticket']}₽/билет)\n"
        f"💎 Мест спонсорам: {data['auto_max_ruby']} (мин. {data['auto_min_ruby']} рубинов)\n"
        f"🎲 Мест гостям: {data['auto_max_guest']}\n"
        f"🎰 Рандомайзер гостей: {randomizer_line}",
        parse_mode="Markdown"
    )
    await update_party_slots_message(callback.bot)

# ===== РОЗЫГРЫШ (пока только привязка топика - логика розыгрыша следующим шагом) =====

@router.message(F.text == "🎁 Розыгрыш")
async def handle_admin_giveaway_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    real_user_id = message.from_user.id
    sent = await message.answer(
        "🎁 *РОЗЫГРЫШ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "➕ Создать розыгрыш - мастер из 12 шагов (фото/видео, описание, дата, "
        "время, оплата, лимиты) - публикует пост в привязанный топик с кнопкой "
        "«Купить» и живым списком участников\n\n"
        "📋 Список розыгрыша - текущий список участников (тем же текстом, что и "
        "в топике) + файлом на скачивание\n\n"
        "🧾 Все чеки - все присланные чеки этого розыгрыша (ждут решения/приняты/"
        "отклонены), можно посмотреть и обработать любой в любой момент\n\n"
        "➕ Добавить вручную - добавить человека в список без чека (например "
        "оплатил лично)\n\n"
        "❌ Удалить из списка - убрать кого-то из уже подтверждённых\n\n"
        "🏁 Завершить розыгрыш - закрыть текущий розыгрыш насовсем (с подтверждением)\n\n"
        "📌 Привязка топика теперь настраивается в «👑 Супер админ панель» → "
        "«👥 Привязка к группе», вместе с остальными привязками",
        reply_markup=Keyboards.admin_giveaway_reply(),
        parse_mode="Markdown"
    )
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

# ----- Мастер создания розыгрыша -----

@router.message(F.text == "➕ Создать розыгрыш")
async def handle_giveaway_create_start(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    if not get_giveaway_chat_id() or not get_giveaway_topic_id():
        await message.answer(
            "❌ Сначала привяжите тему розыгрышей: «👑 Супер админ панель» "
            "→ «👥 Привязка к группе» → «🎁 Привязка топика (розыгрыш)»."
        )
        return
    await state.clear()
    await message.answer(
        "🎁 *СОЗДАНИЕ РОЗЫГРЫША*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "*Шаг 1 из 12.* Пришлите фото или видео для розыгрыша:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="admin_main")]]),
        parse_mode="Markdown"
    )
    await state.set_state(GiveawayStates.waiting_media)

@router.message(GiveawayStates.waiting_media, F.photo | F.video)
async def process_giveaway_media(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    if message.photo:
        await state.update_data(gw_media_type='photo', gw_media_file_id=message.photo[-1].file_id)
    else:
        await state.update_data(gw_media_type='video', gw_media_file_id=message.video.file_id)

    await message.answer("*Шаг 2 из 12.* Введите описание розыгрыша:", parse_mode="Markdown")
    await state.set_state(GiveawayStates.waiting_description)

@router.message(GiveawayStates.waiting_media)
async def process_giveaway_media_wrong_type(message: Message):
    await message.answer("❌ Пришлите именно фото или видео.")

@router.message(GiveawayStates.waiting_description)
async def process_giveaway_description(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    text = message.text.strip() if message.text else ""
    if not text:
        await message.answer("❌ Введите описание:")
        return
    await state.update_data(gw_description=text)
    await message.answer("*Шаг 3 из 12.* Введите день мероприятия (число, например `16`):", parse_mode="Markdown")
    await state.set_state(GiveawayStates.waiting_day)

@router.message(GiveawayStates.waiting_day)
async def process_giveaway_day(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    day = validate_input(message.text.strip() if message.text else "", 1, 31)
    if day is None:
        await message.answer("❌ Введите число от 1 до 31")
        return
    await state.update_data(gw_day=day)
    await message.answer("*Шаг 4 из 12.* Введите месяц (число, например `8` для августа):", parse_mode="Markdown")
    await state.set_state(GiveawayStates.waiting_month)

@router.message(GiveawayStates.waiting_month)
async def process_giveaway_month(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    month = validate_input(message.text.strip() if message.text else "", 1, 12)
    if month is None:
        await message.answer("❌ Введите число от 1 до 12")
        return
    await state.update_data(gw_month=month)
    current_year = datetime.now().year
    await message.answer(f"*Шаг 5 из 12.* Введите год (например `{current_year}`):", parse_mode="Markdown")
    await state.set_state(GiveawayStates.waiting_year)

@router.message(GiveawayStates.waiting_year)
async def process_giveaway_year(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    year = validate_input(message.text.strip() if message.text else "", 2020, 2100)
    if year is None:
        await message.answer("❌ Введите год (4 цифры)")
        return
    await state.update_data(gw_year=year)
    await message.answer("*Шаг 6 из 12.* Введите время начала (например `12:00`):", parse_mode="Markdown")
    await state.set_state(GiveawayStates.waiting_time)

@router.message(GiveawayStates.waiting_time)
async def process_giveaway_time(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    time_str = message.text.strip() if message.text else ""
    if not re.match(r'^\d{1,2}:\d{2}$', time_str):
        await message.answer("❌ Формат времени: ЧЧ:ММ, например `12:00`. Введите ещё раз:", parse_mode="Markdown")
        return
    await state.update_data(gw_time=time_str, gw_payment_type='money')
    await message.answer(
        "*Шаг 7 из 12.* Выберите способ оплаты:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="💳 СБП", callback_data="gw_payment_sbp")],
            [InlineKeyboardButton(text="🏢 Самозанятый", callback_data="gw_payment_self_employed")],
            [InlineKeyboardButton(text="🏛 ИП", callback_data="gw_payment_ip")],
        ]),
        parse_mode="Markdown"
    )

@router.callback_query(F.data.startswith("gw_payment_"))
async def process_giveaway_payment_method(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    method = callback.data[len("gw_payment_"):]
    method_name = config.PAYMENT_METHODS.get(method, method)
    await state.update_data(gw_payment_method=method, gw_payment_method_name=method_name)
    await safe_edit_text(callback.message, f"✅ Способ: {method_name}\n\n*Шаг 8 из 12.* Введите номер телефона для оплаты:", parse_mode="Markdown")
    await state.set_state(GiveawayStates.waiting_payment_phone)
    await callback.answer()

@router.message(GiveawayStates.waiting_payment_phone)
async def process_giveaway_payment_phone(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    phone = message.text.strip() if message.text else ""
    if not phone:
        await message.answer("❌ Введите номер телефона:")
        return
    await state.update_data(gw_payment_phone=phone)
    await message.answer("*Шаг 9 из 12.* Введите банк:", parse_mode="Markdown")
    await state.set_state(GiveawayStates.waiting_payment_bank)

@router.message(GiveawayStates.waiting_payment_bank)
async def process_giveaway_payment_bank(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    bank = message.text.strip() if message.text else ""
    if not bank:
        await message.answer("❌ Введите банк:")
        return
    await state.update_data(gw_payment_bank=bank)
    await message.answer(
        "*Шаг 10 из 12.* Комментарий к оплате (например «На поддержку игры») - "
        "или отправьте `-`, если без комментария:",
        parse_mode="Markdown"
    )
    await state.set_state(GiveawayStates.waiting_payment_comment)

@router.message(GiveawayStates.waiting_payment_comment)
async def process_giveaway_payment_comment(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    comment = message.text.strip() if message.text else ""
    if comment == "-":
        comment = ""
    await state.update_data(gw_payment_comment=comment)
    await message.answer("*Шаг 11 из 12.* Сколько всего вечеринок доступно?", parse_mode="Markdown")
    await state.set_state(GiveawayStates.waiting_total_tickets)

@router.message(GiveawayStates.waiting_total_tickets)
async def process_giveaway_total_tickets(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    total = validate_input(message.text.strip() if message.text else "", 1, 1000000)
    if total is None:
        await message.answer("❌ Введите целое число")
        return
    await state.update_data(gw_total_tickets=total)
    await message.answer("*Шаг 11.5 из 12.* Сколько минимум для покупки (за один раз)?", parse_mode="Markdown")
    await state.set_state(GiveawayStates.waiting_min_tickets)

@router.message(GiveawayStates.waiting_min_tickets)
async def process_giveaway_min_tickets(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    min_t = validate_input(message.text.strip() if message.text else "", 1, 1000000)
    if min_t is None:
        await message.answer("❌ Введите целое число")
        return
    await state.update_data(gw_min_tickets=min_t)
    await message.answer(
        "*Шаг 12 из 12.* От скольки вечеринок участник попадает в сам розыгрыш "
        "приза (отмечается ⭐ в списке)?",
        parse_mode="Markdown"
    )
    await state.set_state(GiveawayStates.waiting_raffle_threshold)

@router.message(GiveawayStates.waiting_raffle_threshold)
async def process_giveaway_raffle_threshold(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    threshold = validate_input(message.text.strip() if message.text else "", 1, 1000000)
    if threshold is None:
        await message.answer("❌ Введите целое число")
        return
    await state.update_data(gw_raffle_threshold=threshold)
    await show_giveaway_confirm(message, state)

async def show_giveaway_confirm(message: Message, state: FSMContext):
    data = await state.get_data()
    months_ru = ['', 'января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля',
                 'августа', 'сентября', 'октября', 'ноября', 'декабря']
    date_label = f"{data['gw_day']} {months_ru[data['gw_month']]} {data['gw_year']}"
    text = (
        "🔎 *ПРОВЕРЬТЕ ПЕРЕД ПУБЛИКАЦИЕЙ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📝 *Описание:*\n{sanitize_text(data['gw_description'])}\n\n"
        f"📅 *Дата:* {date_label}\n"
        f"🕐 *Время:* {data['gw_time']}\n\n"
    )
    text += (
        f"💳 *Оплата:* {data['gw_payment_method_name']}\n"
        f"📱 {sanitize_text(data['gw_payment_phone'])}\n🏦 {sanitize_text(data['gw_payment_bank'])}"
    )
    if data.get('gw_payment_comment'):
        text += f"\n💬 {sanitize_text(data['gw_payment_comment'])}"
    text += (
        f"\n\n🎫 *Всего вечеринок:* {data['gw_total_tickets']}\n"
        f"🎫 *Мин. для покупки:* {data['gw_min_tickets']}\n"
        f"⭐ *Порог для розыгрыша:* {data['gw_raffle_threshold']}\n\n"
        "Опубликовать?"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Опубликовать", callback_data="gw_publish_confirm")],
        [InlineKeyboardButton(text="✏️ Ввести заново", callback_data="gw_restart")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_main")]
    ])

    # Та же причина, что и при самой публикации (см. ниже, gw_publish_confirm) -
    # длинное описание+метаданные легко превышают лимит подписи к фото/видео
    # (1024 символа), и предпросмотр у админа просто не отправлялся бы вообще.
    # Фото/видео отдельно, весь текст - отдельным сообщением следом.
    if data['gw_media_type'] == 'photo':
        await message.answer_photo(data['gw_media_file_id'])
    else:
        await message.answer_video(data['gw_media_file_id'])
    await message.answer(text, reply_markup=kb, parse_mode="Markdown")

@router.callback_query(F.data == "gw_restart")
async def gw_restart(callback: CallbackQuery, state: FSMContext):
    """Полный перезапуск мастера розыгрыша с шага 1 - тот же принцип, что и
    "✏️ Ввести заново" в предпросмотре рассылки. Точечное редактирование
    одного поля не сделано намеренно - мастер короткий (12 шагов), быстрее
    пройти заново, чем городить отдельный экран выбора поля для каждого из
    12 значений."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    await state.clear()
    await callback.message.answer(
        "🎁 *СОЗДАНИЕ РОЗЫГРЫША*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "*Шаг 1 из 12.* Пришлите фото или видео для розыгрыша:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="admin_main")]]),
        parse_mode="Markdown"
    )
    await state.set_state(GiveawayStates.waiting_media)
    await callback.answer()

def _giveaway_topic_closed(error: Exception) -> bool:
    return "TOPIC_CLOSED" in str(error).upper() or "TOPIC IS CLOSED" in str(error).upper()


def _giveaway_publish_error(error: Exception) -> str:
    """Понятное администратору объяснение ошибок привязанного топика."""
    msg = str(error).upper()
    if _giveaway_topic_closed(error) or "НЕТ ПРАВ ОТКРЫТЬ" in msg:
        return (
            "Топик розыгрышей закрыт. Откройте его в Telegram или выдайте "
            "боту право «Управление темами». Затем повторите публикацию."
        )
    if "TOPIC_ID_INVALID" in msg or "THREAD NOT FOUND" in msg or "MESSAGE THREAD NOT FOUND" in msg:
        return (
            "Привязанный топик розыгрышей не найден. Откройте «👑 Супер админ "
            "панель» → «👥 Привязка к группе» → «🎁 Привязка топика "
            "(розыгрыш)» и задайте актуальные ID группы и темы."
        )
    return str(error)


async def _send_to_giveaway_topic(bot, chat_id: int, topic_id: int, send):
    """При TOPIC_CLOSED однократно открывает топик и повторяет отправку.

    Другие ошибки не скрываем и не отправляем пост в общий чат вместо топика.
    """
    try:
        return await send()
    except TelegramBadRequest as error:
        if not _giveaway_topic_closed(error):
            raise
        try:
            await bot.reopen_forum_topic(chat_id=chat_id, message_thread_id=topic_id)
            logger.info("Открыт закрытый топик розыгрыша: %s/%s", chat_id, topic_id)
        except TelegramBadRequest as reopen_error:
            if "TOPIC_NOT_MODIFIED" not in str(reopen_error).upper():
                raise RuntimeError(
                    "Топик закрыт, и у бота нет прав открыть тему автоматически"
                ) from reopen_error
        return await send()


@router.callback_query(F.data == "gw_publish_confirm")
async def gw_publish_confirm(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    data = await state.get_data()
    chat_id = get_giveaway_chat_id()
    topic_id = get_giveaway_topic_id()
    if not chat_id or not topic_id:
        await callback.answer(
            "❌ Тема не привязана. Проверьте её в «Привязка к группе».",
            show_alert=True
        )
        return
    if not data.get('gw_media_file_id'):
        await callback.answer("❌ Данные розыгрыша потеряны, начните создание заново.", show_alert=True)
        return

    await callback.answer("⏳ Публикую...")

    # Предварительная проверка: Telegram проверяет привязку и закрытый топик.
    # Если тема закрыта, пробуем открыть её только при наличии прав у бота.
    try:
        await _send_to_giveaway_topic(
            callback.bot, chat_id, topic_id,
            lambda: callback.bot.send_chat_action(
                chat_id=chat_id, action="typing", message_thread_id=topic_id
            )
        )
        bot_info = await callback.bot.get_me()
    except Exception as error:
        logger.warning("Невозможно публиковать розыгрыш в %s/%s: %s", chat_id, topic_id, error)
        await callback.message.answer(
            f"❌ *Розыгрыш не опубликован.*\\n\\n{sanitize_text(_giveaway_publish_error(error))}\\n\\n"
            "Ваши ответы сохранены — после исправления темы снова нажмите «✅ Опубликовать».",
            parse_mode="Markdown"
        )
        return

    with Database() as db:
        # Сначала создаём запись, чтобы получить id для диплинка кнопки
        # "🎫 Купить" - message_id медиа/списка допишем следующим шагом,
        # как только реально отправим сообщения.
        giveaway = db.create_giveaway(
            media_file_id=data['gw_media_file_id'],
            media_type=data['gw_media_type'],
            description=data['gw_description'],
            event_day=data['gw_day'], event_month=data['gw_month'], event_year=data['gw_year'],
            event_time=data['gw_time'],
            payment_method=data['gw_payment_method'],
            # Сохраняем УЖЕ очищенными - эти поля потом попадают в анонс
            # розыгрыша и в детали для каждого покупателя с parse_mode=
            # "Markdown", неэкранированные _/*/`/[ ломали публикацию анонса.
            payment_phone=sanitize_text(data['gw_payment_phone']),
            payment_bank=sanitize_text(data['gw_payment_bank']),
            payment_comment=sanitize_text(data.get('gw_payment_comment', '')),
            total_tickets=data['gw_total_tickets'],
            min_tickets=data['gw_min_tickets'],
            raffle_threshold=data['gw_raffle_threshold'],
            media_chat_id=chat_id, media_message_id=0,
            list_chat_id=chat_id, list_message_id=0,
        )

    months_ru = ['', 'января', 'февраля', 'марта', 'апреля', 'мая', 'июня', 'июля',
                 'августа', 'сентября', 'октября', 'ноября', 'декабря']
    date_label = f"{data['gw_day']} {months_ru[data['gw_month']]} {data['gw_year']}"
    caption = (
        f"{sanitize_text(data['gw_description'])}\n\n"
        f"📅 {date_label} в {data['gw_time']}\n\n"
    )
    caption += f"💳 Оплата: {data['gw_payment_method_name']}\n📱 {sanitize_text(data['gw_payment_phone'])}\n🏦 {sanitize_text(data['gw_payment_bank'])}"
    if data.get('gw_payment_comment'):
        caption += f"\n💬 {sanitize_text(data['gw_payment_comment'])}"
    caption += (
        f"\n\n🎫 Мин. для покупки: {data['gw_min_tickets']}\n"
        f"⭐ От {data['gw_raffle_threshold']} вечеринок - участие в розыгрыше приза!"
    )

    buy_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎫 Купить", url=f"https://t.me/{bot_info.username}?start=giveaway{giveaway.id}")]
    ])

    # Черновик в базе неактивен: прежний розыгрыш остаётся доступным,
    # пока Telegram не подтвердил публикацию всех трёх сообщений.
    sent_media = None
    sent_text = None
    sent_list = None
    try:
        if data['gw_media_type'] == 'photo':
            sent_media = await _send_to_giveaway_topic(
                callback.bot, chat_id, topic_id,
                lambda: callback.bot.send_photo(
                    chat_id, data['gw_media_file_id'], message_thread_id=topic_id
                )
            )
        else:
            sent_media = await _send_to_giveaway_topic(
                callback.bot, chat_id, topic_id,
                lambda: callback.bot.send_video(
                    chat_id, data['gw_media_file_id'], message_thread_id=topic_id
                )
            )
        # Медиа без подписи (у подписи лимит 1024 символа), текст отдельно.
        sent_text = await _send_to_giveaway_topic(
            callback.bot, chat_id, topic_id,
            lambda: callback.bot.send_message(
                chat_id, caption, message_thread_id=topic_id,
                reply_markup=buy_kb, parse_mode="Markdown"
            )
        )
        sent_list = await _send_to_giveaway_topic(
            callback.bot, chat_id, topic_id,
            lambda: callback.bot.send_message(
                chat_id, build_giveaway_list_text([]),
                message_thread_id=topic_id, parse_mode="Markdown"
            )
        )
        with Database() as db:
            db.activate_published_giveaway(
                giveaway.id, sent_media.message_id, sent_list.message_id
            )
    except Exception as error:
        logger.exception(
            "Ошибка публикации розыгрыша id=%s, chat=%s, topic=%s",
            giveaway.id, chat_id, topic_id
        )
        # Не оставлять в топике половину объявления после ошибки.
        # Если чат не позволяет удалять сообщения, это попадёт в лог.
        for published in (sent_list, sent_text, sent_media):
            if published is not None:
                try:
                    await callback.bot.delete_message(
                        chat_id=chat_id, message_id=published.message_id
                    )
                except Exception as cleanup_error:
                    logger.warning(
                        "Не удалось удалить частично опубликованное сообщение розыгрыша %s: %s",
                        published.message_id, cleanup_error
                    )
        try:
            with Database() as db:
                db.delete_giveaway_draft(giveaway.id)
        except Exception:
            logger.exception("Не удалось очистить черновик розыгрыша %s", giveaway.id)
        await callback.message.answer(
            f"❌ *Розыгрыш не опубликован.*\\n\\n{sanitize_text(_giveaway_publish_error(error))}\\n\\n"
            "Проверьте тему и повторите публикацию кнопкой «✅ Опубликовать». "
            "Данные мастера сохранены.",
            parse_mode="Markdown"
        )
        return

    await state.clear()
    await callback.message.answer(
        f"✅ *Розыгрыш опубликован!* (ID: {giveaway.id})", parse_mode="Markdown"
    )

def build_giveaway_list_text(participants: list) -> str:
    """participants - список GiveawayParticipant (status='paid'), уже
    отсортированных по времени добавления. Если один человек покупал
    несколько раз - строки группируются в одну (билеты суммируются, время
    первой покупки определяет позицию в списке). Каждая строка: номер, имя,
    тег, количество - со звездой у тех, кто прошёл порог для розыгрыша."""
    if not participants:
        return "📋 *Список участников:*\n\nПока никого нет - будьте первым!"

    threshold = 1
    with Database() as db:
        g = db.get_giveaway(participants[0].giveaway_id)
        threshold = g.raffle_threshold if g else 1

    grouped = {}
    order = []
    for p in participants:
        if p.user_id not in grouped:
            grouped[p.user_id] = {'nick': p.game_nickname or p.name, 'tag': p.game_tag, 'tickets': 0}
            order.append(p.user_id)
        grouped[p.user_id]['tickets'] += p.tickets

    lines = ["📋 *Список участников:*", ""]
    for i, uid in enumerate(order, 1):
        e = grouped[uid]
        star = "⭐" if e['tickets'] >= threshold else ""
        nick = sanitize_text(e['nick'])
        tag_part = f" тег {sanitize_text(e['tag'])}" if e['tag'] else ""
        lines.append(f"{i}.{star}{nick}{tag_part} {e['tickets']}шт")
    return "\n".join(lines)

async def update_giveaway_list_message(bot, giveaway_id: int):
    with Database() as db:
        giveaway = db.get_giveaway(giveaway_id)
        if not giveaway or not giveaway.list_message_id:
            return
        participants = db.get_giveaway_participants(giveaway_id, status='paid')
    text = build_giveaway_list_text(participants)
    try:
        await bot.edit_message_text(
            text, chat_id=giveaway.list_chat_id, message_id=giveaway.list_message_id, parse_mode="Markdown"
        )
    except Exception as e:
        logger.warning(f"Не удалось обновить список розыгрыша {giveaway_id}: {e}")

# ----- Покупка билетов розыгрыша (обычный участник) -----

@router.message(F.text == "🎁 Розыгрыши")
async def handle_giveaway_buy_start(message: Message, state: FSMContext):
    if not await can_use_giveaway(message.from_user.id):
        await message.answer("🎁 Сейчас нет активных розыгрышей. Загляните позже!")
        return

    with Database() as db:
        giveaway = db.get_active_giveaway()

    await state.update_data(gw_buy_giveaway_id=giveaway.id)
    await message.answer(
        f"🎁 *РОЗЫГРЫШ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"{sanitize_text(giveaway.description)}\n\n"
        f"🎫 Минимум для покупки: *{giveaway.min_tickets}*\n"
        f"⭐ От {giveaway.raffle_threshold} вечеринок - участие в розыгрыше приза!\n\n"
        "Сколько вечеринок хотите купить?",
        parse_mode="Markdown"
    )
    await state.set_state(GiveawayStates.waiting_buy_tickets_amount)

@router.message(GiveawayStates.waiting_buy_tickets_amount)
async def process_giveaway_buy_amount(message: Message, state: FSMContext):
    data = await state.get_data()
    giveaway_id = data.get('gw_buy_giveaway_id')
    with Database() as db:
        giveaway = db.get_giveaway(giveaway_id)
    if not giveaway or not giveaway.is_active:
        await message.answer("❌ Розыгрыш уже не активен.")
        await state.clear()
        return

    amount = validate_input(message.text.strip() if message.text else "", giveaway.min_tickets, 1000000)
    if amount is None:
        await message.answer(f"❌ Введите целое число, не меньше {giveaway.min_tickets}")
        return

    await state.update_data(gw_buy_amount=amount)
    # sanitize_text тут повторно (для розыгрышей, созданных ДО этого фикса,
    # значения в БД ещё могут быть неэкранированы) - двойное применение
    # безопасно/идемпотентно.
    details = f"📱 {sanitize_text(giveaway.payment_phone)}\n🏦 {sanitize_text(giveaway.payment_bank)}"
    if giveaway.payment_comment:
        details += f"\n💬 {sanitize_text(giveaway.payment_comment)}"

    await message.answer(
        f"💳 *Оплата: {config.PAYMENT_METHODS.get(giveaway.payment_method, giveaway.payment_method)}*\n"
        f"{details}\n\n"
        f"Переведите за *{amount}* вечеринок, затем пришлите сюда *фото чека*:",
        parse_mode="Markdown"
    )
    await state.set_state(GiveawayStates.waiting_buy_receipt_photo)

@router.message(GiveawayStates.waiting_buy_receipt_photo, F.photo)
async def process_giveaway_buy_receipt(message: Message, state: FSMContext):
    data = await state.get_data()
    giveaway_id = data.get('gw_buy_giveaway_id')
    amount = data.get('gw_buy_amount')

    with Database() as db:
        giveaway = db.get_giveaway(giveaway_id)
        if not giveaway or not giveaway.is_active:
            await message.answer("❌ Розыгрыш уже не активен.")
            await state.clear()
            return

        real_user_id = message.from_user.id
        user_id = db.get_effective_user_id(real_user_id)
        p = db.get_participant(user_id)
        nickname = p.game_nickname if p else ""
        tag = p.game_tag if p else ""

        photo_id = message.photo[-1].file_id
        gp = db.create_giveaway_participant(
            giveaway_id=giveaway_id, user_id=user_id,
            name=sanitize_text(message.from_user.full_name),
            username=message.from_user.username or "",
            game_nickname=nickname, game_tag=tag,
            tickets=amount, status='pending', receipt_file_id=photo_id,
        )

    await state.clear()
    await message.answer("✅ Чек отправлен админам, ждём подтверждения.")

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Принять", callback_data=f"gw_receipt_accept_{gp.id}")],
        [InlineKeyboardButton(text="❌ Отклонить", callback_data=f"gw_receipt_reject_{gp.id}")]
    ])
    caption = (
        "🎁 *ЧЕК ПО РОЗЫГРЫШУ* 🎁\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"👤 {sanitize_text(message.from_user.full_name)}\n"
        f"🎮 {sanitize_text(nickname) or '?'}\n"
        f"🏷 {sanitize_text(tag) or '?'}\n\n"
        f"🎫 *Вечеринок: {amount}*"
    )
    for admin_id_str in get_all_admin_ids():
        admin_id = int(admin_id_str)
        try:
            await message.bot.send_photo(admin_id, photo_id, caption=caption, reply_markup=kb, parse_mode="Markdown")
        except Exception as e:
            logger.warning(f"Не удалось отправить чек по розыгрышу админу {admin_id}: {e}")

@router.message(GiveawayStates.waiting_buy_receipt_photo)
async def process_giveaway_buy_receipt_wrong_type(message: Message):
    await message.answer("❌ Пришлите именно фото чека об оплате.")

@router.callback_query(F.data.startswith("gw_receipt_accept_"))
async def gw_receipt_accept(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    gp_id = int(callback.data[len("gw_receipt_accept_"):])
    with Database() as db:
        gp = db.get_giveaway_participant(gp_id)
        if not gp or gp.status != 'pending':
            await callback.answer("❌ Уже обработано", show_alert=True)
            return
        db.update_giveaway_participant(gp_id, {'status': 'paid'})
        giveaway_id = gp.giveaway_id
        user_id = gp.user_id
        tickets = gp.tickets

    try:
        await callback.message.edit_caption(caption=(callback.message.caption or "") + "\n\n✅ *ПРИНЯТО*", parse_mode="Markdown")
    except Exception:
        pass
    await callback.answer("✅ Принято")

    await update_giveaway_list_message(callback.bot, giveaway_id)
    try:
        await callback.bot.send_message(
            resolve_chat_id(user_id),
            f"✅ *Оплата подтверждена!*\n\nВы участвуете в розыгрыше с {tickets} вечеринками. Удачи! 🎉",
            parse_mode="Markdown"
        )
    except Exception:
        pass

@router.callback_query(F.data.startswith("gw_receipt_reject_"))
async def gw_receipt_reject(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    gp_id = int(callback.data[len("gw_receipt_reject_"):])
    with Database() as db:
        gp = db.get_giveaway_participant(gp_id)
        if not gp or gp.status != 'pending':
            await callback.answer("❌ Уже обработано", show_alert=True)
            return
        db.update_giveaway_participant(gp_id, {'status': 'rejected'})
        user_id = gp.user_id

    try:
        await callback.message.edit_caption(caption=(callback.message.caption or "") + "\n\n❌ *ОТКЛОНЕНО*", parse_mode="Markdown")
    except Exception:
        pass
    await callback.answer("❌ Отклонено")

    try:
        await callback.bot.send_message(
            resolve_chat_id(user_id),
            "❌ *Чек по розыгрышу отклонён.* Если это ошибка - обратитесь к администратору.",
            parse_mode="Markdown"
        )
    except Exception:
        pass

# ----- Управление списком розыгрыша (админ) -----

@router.message(F.text == "📋 Список розыгрыша")
async def handle_giveaway_compact_list_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    with Database() as db:
        giveaway = db.get_active_giveaway()
        if not giveaway:
            await message.answer("❌ Сейчас нет активного розыгрыша.")
            return
        participants = db.get_giveaway_participants(giveaway.id, status='paid')

    text = build_giveaway_list_text(participants)
    await message.answer(text, parse_mode="Markdown")

    if participants:
        buffer = BytesIO(text.replace("*", "").encode('utf-8'))
        filename = f"Giveaway_{giveaway.id}_list.txt"
        await message.answer_document(
            types.BufferedInputFile(buffer.getvalue(), filename=filename),
            caption="📋 Список файлом - можно скачать/переслать"
        )

@router.message(F.text == "❌ Удалить из списка")
async def handle_giveaway_remove_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    with Database() as db:
        giveaway = db.get_active_giveaway()
        if not giveaway:
            await message.answer("❌ Сейчас нет активного розыгрыша.")
            return
        participants = db.get_giveaway_participants(giveaway.id, status='paid')

    if not participants:
        await message.answer("❌ Список пока пуст.")
        return

    rows = []
    for p in participants:
        nick = sanitize_text(p.game_nickname) if p.game_nickname else sanitize_text(p.name)
        tag = f" {sanitize_text(p.game_tag)}" if p.game_tag else ""
        rows.append([InlineKeyboardButton(text=f"❌ {nick}{tag} ({p.tickets}шт)", callback_data=f"gw_remove_pick_{p.id}")])

    await message.answer(
        "❌ *УДАЛИТЬ ИЗ СПИСКА*\n━━━━━━━━━━━━━━━━━━━━━━\n\nВыберите, кого убрать:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="Markdown"
    )

@router.callback_query(F.data.startswith("gw_remove_pick_"))
async def gw_remove_pick(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    gp_id = int(callback.data[len("gw_remove_pick_"):])
    with Database() as db:
        gp = db.get_giveaway_participant(gp_id)
        if not gp:
            await callback.answer("❌ Не найден", show_alert=True)
            return
        giveaway_id = gp.giveaway_id
        db.delete_giveaway_participant(gp_id)

    await callback.answer("✅ Удалён из списка")
    try:
        await callback.message.delete()
    except Exception:
        pass
    await update_giveaway_list_message(callback.bot, giveaway_id)

@router.message(F.text == "🧾 Все чеки")
async def handle_giveaway_all_receipts_btn(message: Message):
    """Все чеки текущего розыгрыша (любой статус - pending/paid/rejected) -
    хранятся и доступны для просмотра, пока розыгрыш не завершён (сама запись
    GiveawayParticipant не удаляется при обработке чека, только меняется
    статус - см. gw_receipt_accept/reject)."""
    if not is_admin(message.from_user.id):
        return
    with Database() as db:
        giveaway = db.get_active_giveaway()
        if not giveaway:
            await message.answer("❌ Сейчас нет активного розыгрыша.")
            return
        all_participants = (
            db.get_giveaway_participants(giveaway.id, status='pending')
            + db.get_giveaway_participants(giveaway.id, status='paid')
            + db.get_giveaway_participants(giveaway.id, status='rejected')
        )

    if not all_participants:
        await message.answer("❌ Пока никто не присылал чеки.")
        return

    status_emoji = {'pending': '⏳', 'paid': '✅', 'rejected': '❌'}
    rows = []
    for p in all_participants:
        nick = sanitize_text(p.game_nickname) if p.game_nickname else sanitize_text(p.name)
        emoji = status_emoji.get(p.status, '❔')
        rows.append([InlineKeyboardButton(
            text=f"{emoji} {nick} — {p.tickets}шт",
            callback_data=f"gw_view_receipt_{p.id}"
        )])

    await message.answer(
        "🧾 *ВСЕ ЧЕКИ ПО РОЗЫГРЫШУ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "⏳ ждёт решения · ✅ принят · ❌ отклонён\n\n"
        "Выберите, чтобы посмотреть чек:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="Markdown"
    )

@router.callback_query(F.data.startswith("gw_view_receipt_"))
async def gw_view_receipt(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    gp_id = int(callback.data[len("gw_view_receipt_"):])
    with Database() as db:
        gp = db.get_giveaway_participant(gp_id)
    if not gp:
        await callback.answer("❌ Не найден", show_alert=True)
        return

    status_label = {'pending': '⏳ Ждёт решения', 'paid': '✅ Принят', 'rejected': '❌ Отклонён'}.get(gp.status, gp.status)
    nick = sanitize_text(gp.game_nickname) if gp.game_nickname else sanitize_text(gp.name)
    tag = sanitize_text(gp.game_tag) if gp.game_tag else "?"
    caption = (
        "🎁 *ЧЕК ПО РОЗЫГРЫШУ* 🎁\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"👤 {sanitize_text(gp.name)}\n🎮 {nick}\n🏷 {tag}\n\n"
        f"🎫 *Вечеринок: {gp.tickets}*\n"
        f"📌 Статус: *{status_label}*"
    )

    kb_rows = []
    if gp.status == 'pending':
        kb_rows.append([InlineKeyboardButton(text="✅ Принять", callback_data=f"gw_receipt_accept_{gp.id}")])
        kb_rows.append([InlineKeyboardButton(text="❌ Отклонить", callback_data=f"gw_receipt_reject_{gp.id}")])
    kb = InlineKeyboardMarkup(inline_keyboard=kb_rows) if kb_rows else None

    if gp.receipt_file_id:
        try:
            await callback.bot.send_photo(callback.from_user.id, gp.receipt_file_id, caption=caption, reply_markup=kb, parse_mode="Markdown")
        except Exception:
            await callback.message.answer(caption + "\n\n_(фото чека не удалось загрузить)_", reply_markup=kb, parse_mode="Markdown")
    else:
        await callback.message.answer(caption + "\n\n_(добавлен вручную, чека нет)_", reply_markup=kb, parse_mode="Markdown")
    await callback.answer()

@router.message(F.text == "➕ Добавить вручную")
async def handle_giveaway_manual_add_btn(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    with Database() as db:
        giveaway = db.get_active_giveaway()
    if not giveaway:
        await message.answer("❌ Сейчас нет активного розыгрыша.")
        return
    await state.update_data(gw_manual_giveaway_id=giveaway.id)
    await message.answer(
        "➕ *ДОБАВИТЬ ВРУЧНУЮ*\n━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Не проходит через чек - сразу попадёт в публичный список.\n\n"
        "Введите игровой никнейм:",
        parse_mode="Markdown"
    )
    await state.set_state(GiveawayStates.waiting_manual_add_nick)

@router.message(GiveawayStates.waiting_manual_add_nick)
async def process_giveaway_manual_nick(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    nick = message.text.strip() if message.text else ""
    if not nick:
        await message.answer("❌ Введите никнейм:")
        return
    await state.update_data(gw_manual_nick=nick)
    await message.answer("Введите игровой тег:")
    await state.set_state(GiveawayStates.waiting_manual_add_tag)

@router.message(GiveawayStates.waiting_manual_add_tag)
async def process_giveaway_manual_tag(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    tag = message.text.strip() if message.text else ""
    if not tag:
        await message.answer("❌ Введите тег:")
        return
    await state.update_data(gw_manual_tag=tag)
    await message.answer("Сколько вечеринок засчитать?")
    await state.set_state(GiveawayStates.waiting_manual_add_tickets)

@router.message(GiveawayStates.waiting_manual_add_tickets)
async def process_giveaway_manual_tickets(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    tickets = validate_input(message.text.strip() if message.text else "", 1, 1000000)
    if tickets is None:
        await message.answer("❌ Введите целое число")
        return

    data = await state.get_data()
    giveaway_id = data.get('gw_manual_giveaway_id')
    nick = data.get('gw_manual_nick', '')
    tag = data.get('gw_manual_tag', '')
    await state.clear()

    synthetic_id = generate_synthetic_user_id()
    with Database() as db:
        db.create_giveaway_participant(
            giveaway_id=giveaway_id, user_id=synthetic_id,
            name=sanitize_text(nick), username="",
            game_nickname=sanitize_text(nick), game_tag=sanitize_text(tag),
            tickets=tickets, status='paid', receipt_file_id="",
        )

    await message.answer(f"✅ Добавлен(а) {sanitize_text(nick)} — {tickets}шт")
    await update_giveaway_list_message(message.bot, giveaway_id)

@router.message(F.text == "🏁 Завершить розыгрыш")
async def handle_giveaway_finish_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    with Database() as db:
        giveaway = db.get_active_giveaway()
        if not giveaway:
            await message.answer("❌ Сейчас нет активного розыгрыша.")
            return
        pending_count = len(db.get_giveaway_participants(giveaway.id, status='pending'))

    warning = ""
    if pending_count:
        warning = f"\n\n⚠️ Есть {pending_count} чек(ов), которые ещё не обработаны - после завершения их уже нельзя будет принять."

    await message.answer(
        "🏁 *ЗАВЕРШИТЬ РОЗЫГРЫШ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "После завершения:\n"
        "• Кнопка «🎫 Купить» в группе перестанет работать\n"
        "• «🎁 Розыгрыши» в меню участников покажет «нет активных»\n"
        f"• Список участников останется как есть{warning}\n\n"
        "Точно завершить?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Да, завершить", callback_data=f"gw_finish_confirm_{giveaway.id}")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_main")]
        ]),
        parse_mode="Markdown"
    )

@router.callback_query(F.data.startswith("gw_finish_confirm_"))
async def gw_finish_confirm(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    giveaway_id = int(callback.data[len("gw_finish_confirm_"):])
    with Database() as db:
        giveaway = db.get_giveaway(giveaway_id)
        if not giveaway or not giveaway.is_active:
            await callback.answer("❌ Уже завершён", show_alert=True)
            return
        db.update_giveaway(giveaway_id, {'is_active': False})
        winners = db.get_giveaway_participants(giveaway_id, status='paid')

    await safe_edit_text(callback.message, "✅ *Розыгрыш завершён.*", parse_mode="Markdown")
    await callback.answer("✅ Завершено")

    star_winners = [w for w in winners if w.tickets >= giveaway.raffle_threshold]
    try:
        text = "🏁 *РОЗЫГРЫШ ЗАВЕРШЁН!*\n\nСпасибо всем, кто участвовал! 🎉"
        if star_winners:
            names = "\n".join(f"⭐ {sanitize_text(w.game_nickname or w.name)}" for w in star_winners)
            text += f"\n\nУчастники розыгрыша приза:\n{names}"
        await callback.bot.send_message(
            giveaway.media_chat_id, text,
            message_thread_id=get_giveaway_topic_id(), parse_mode="Markdown"
        )
    except Exception as e:
        logger.warning(f"Не удалось объявить завершение розыгрыша в группе: {e}")

# ===== РУЧНОЙ СБОР (выбор ролей - дилеры/спонсоры/оба, настройка каждый раз заново) =====

@router.message(F.text == "🕹 Ручной сбор")
async def handle_admin_manual_collection_picker(message: Message):
    if not is_admin(message.from_user.id):
        return
    await prompt_collection_slot(message, "manual")


async def handle_admin_manual_collection_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    real_user_id = message.from_user.id
    sent = await message.answer(
        "🕹 *РУЧНОЙ СБОР*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "В отличие от авторежима, здесь можно выбрать, какие роли вообще "
        "участвуют в конкретном сборе - недоступная роль пропадёт у "
        "участников при регистрации и не будет показываться в объявлениях "
        "и статистике.\n\n"
        "Выберите тип сбора:",
        reply_markup=Keyboards.admin_manual_collection_reply(),
        parse_mode="Markdown"
    )
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

@router.message(F.text == "🎫 Сбор только Дилеры")
async def handle_manual_dealers_only_btn(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await start_manual_collection_wizard(message, state, include_donat=True, include_ruby=False)

@router.message(F.text == "💎 Сбор только Спонсоры")
async def handle_manual_sponsors_only_btn(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await start_manual_collection_wizard(message, state, include_donat=False, include_ruby=True)

@router.message(F.text == "🎫💎 Дилеры и Спонсоры")
async def handle_manual_both_btn(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await start_manual_collection_wizard(message, state, include_donat=True, include_ruby=True)

async def start_manual_collection_wizard(message: Message, state: FSMContext, include_donat: bool, include_ruby: bool, collection_slot: int = 1):
    if collection_slot not in (1, 2):
        raise ValueError("Некорректный номер сбора")
    await state.clear()
    await state.update_data(
        manual_include_donat=include_donat,
        manual_include_ruby=include_ruby,
        collection_slot=collection_slot,
    )
    await message.answer(
        "📝 *Шаг 1.* Введите текст анонса (то, что увидят в группе):",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="admin_main")]]
        ),
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_manual_announce)

@router.message(AdminStates.waiting_manual_announce)
async def process_manual_announce(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    text = message.text.strip() if message.text else ""
    if not text:
        await message.answer("❌ Текст не может быть пустым. Введите текст анонса:")
        return

    await state.update_data(manual_announce=text)
    await message.answer("*Шаг 2.* Введите время начала (например `14:00`):", parse_mode="Markdown")
    await state.set_state(AdminStates.waiting_manual_time)

@router.message(AdminStates.waiting_manual_time)
async def process_manual_time(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    time_str = message.text.strip() if message.text else ""
    if not re.match(r'^\d{1,2}:\d{2}$', time_str):
        await message.answer("❌ Формат времени: ЧЧ:ММ, например `14:00`. Введите ещё раз:", parse_mode="Markdown")
        return

    await state.update_data(manual_time=time_str)
    data = await state.get_data()
    if data['manual_include_donat']:
        await message.answer(
            "*Шаг 3.* Выберите способ оплаты:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="💳 СБП", callback_data="manual_payment_sbp")],
                [InlineKeyboardButton(text="🏢 Самозанятый", callback_data="manual_payment_self_employed")],
                [InlineKeyboardButton(text="🏛 ИП", callback_data="manual_payment_ip")],
            ]),
            parse_mode="Markdown"
        )
    else:
        # Сбор только для спонсоров - реальной оплаты тут нет (участники
        # просто присылают скрин своих рубинов/алмазов на подтверждение,
        # деньги никуда не переводятся) - способ оплаты и номер вечеринки
        # этому типу сбора не нужны, сразу к лимитам спонсоров.
        await state.update_data(
            manual_payment_method=None, manual_payment_method_name="",
            manual_payment_phone="", manual_payment_bank="", manual_party_count=None
        )
        await ask_manual_ruby_step(message, state)

@router.callback_query(F.data.startswith("manual_payment_"))
async def process_manual_payment_method(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    method = callback.data[len("manual_payment_"):]
    method_name = config.PAYMENT_METHODS.get(method, method)
    await state.update_data(manual_payment_method=method, manual_payment_method_name=method_name)

    await safe_edit_text(
        callback.message,
        f"✅ Способ: {method_name}\n\n*Шаг 4.* Введите номер телефона для оплаты:",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_manual_payment_phone)
    await callback.answer()

@router.message(AdminStates.waiting_manual_payment_phone)
async def process_manual_payment_phone(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    phone = message.text.strip() if message.text else ""
    if not phone:
        await message.answer("❌ Введите номер телефона:")
        return

    await state.update_data(manual_payment_phone=phone)
    await message.answer("*Шаг 5.* Следующим сообщением введите банк:", parse_mode="Markdown")
    await state.set_state(AdminStates.waiting_manual_payment_bank)

@router.message(AdminStates.waiting_manual_payment_bank)
async def process_manual_payment_bank(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    bank = message.text.strip() if message.text else ""
    if not bank:
        await message.answer("❌ Введите банк:")
        return

    await state.update_data(manual_payment_bank=bank)
    await message.answer(
        "*Шаг 6.* Комментарий к оплате (например «На поддержку игры») - "
        "участники увидят его рядом с реквизитами. Если не нужен - отправьте `-`:",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_manual_payment_comment)

@router.message(AdminStates.waiting_manual_payment_comment)
async def process_manual_payment_comment(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    comment = message.text.strip() if message.text else ""
    if comment == "-":
        comment = ""

    await state.update_data(manual_payment_comment=comment)
    await message.answer(
        f"*Шаг 7.* Сколько всего будет вечеринок (сейчас стоит {get_party_count()})?",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_manual_party_count)

@router.message(AdminStates.waiting_manual_party_count)
async def process_manual_party_count(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    count = validate_input(message.text.strip() if message.text else "", 1, 1000000)
    if count is None:
        await message.answer("❌ Введите целое число")
        return

    await state.update_data(manual_party_count=count)
    data = await state.get_data()
    if data['manual_include_donat']:
        await message.answer("*Шаг 8.* Сколько стоит 1 билет (в рублях)?", parse_mode="Markdown")
        await state.set_state(AdminStates.waiting_manual_price_per_ticket)
    else:
        await ask_manual_ruby_step(message, state)

@router.message(AdminStates.waiting_manual_price_per_ticket)
async def process_manual_price_per_ticket(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    count = validate_input(message.text.strip() if message.text else "", 1, 1000000)
    if count is None:
        await message.answer("❌ Введите целое число")
        return

    await state.update_data(manual_price_per_ticket=count)
    await message.answer("*Шаг 9.* Сколько мест (билетов) для дилеров?", parse_mode="Markdown")
    await state.set_state(AdminStates.waiting_manual_max_donat)

@router.message(AdminStates.waiting_manual_max_donat)
async def process_manual_max_donat(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    count = validate_input(message.text.strip() if message.text else "", 1, 10000)
    if count is None:
        await message.answer("❌ Введите целое число")
        return

    await state.update_data(manual_max_donat=count)
    await message.answer(
        "*Шаг 10.* Сколько билетов всего для дилеров (общий пул, "
        "не путать с местами - один дилер может взять больше одного билета)?",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_manual_max_tickets)

@router.message(AdminStates.waiting_manual_max_tickets)
async def process_manual_max_tickets(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    count = validate_input(message.text.strip() if message.text else "", 1, 1000000)
    if count is None:
        await message.answer("❌ Введите целое число")
        return

    await state.update_data(manual_max_tickets=count)
    await message.answer("*Шаг 11.* Сколько билетов минимально для дилеров?", parse_mode="Markdown")
    await state.set_state(AdminStates.waiting_manual_min_tickets)

@router.message(AdminStates.waiting_manual_min_tickets)
async def process_manual_min_tickets(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    count = validate_input(message.text.strip() if message.text else "", 1, 10000)
    if count is None:
        await message.answer("❌ Введите целое число")
        return

    await state.update_data(manual_min_tickets=count)
    await ask_manual_ruby_step(message, state)

async def ask_manual_ruby_step(message: Message, state: FSMContext):
    data = await state.get_data()
    if data['manual_include_ruby']:
        await message.answer("Сколько мест для спонсоров?", parse_mode="Markdown")
        await state.set_state(AdminStates.waiting_manual_max_ruby)
    else:
        await ask_manual_guests_step(message, state)

@router.message(AdminStates.waiting_manual_max_ruby)
async def process_manual_max_ruby(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    count = validate_input(message.text.strip() if message.text else "", 1, 10000)
    if count is None:
        await message.answer("❌ Введите целое число")
        return

    await state.update_data(manual_max_ruby=count)
    await message.answer("Сколько минимальное количество рубинов для спонсоров?", parse_mode="Markdown")
    await state.set_state(AdminStates.waiting_manual_min_ruby)

@router.message(AdminStates.waiting_manual_min_ruby)
async def process_manual_min_ruby(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    count = validate_input(message.text.strip() if message.text else "", 1, 1000000)
    if count is None:
        await message.answer("❌ Введите целое число")
        return

    await state.update_data(manual_min_ruby=count)
    await ask_manual_guests_step(message, state)

async def ask_manual_guests_step(message: Message, state: FSMContext):
    await message.answer(
        "Нужны гости в этом сборе?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Да", callback_data="manual_guests_yes")],
            [InlineKeyboardButton(text="❌ Нет", callback_data="manual_guests_no")],
        ])
    )
    await state.set_state(None)

@router.callback_query(F.data == "manual_guests_no")
async def process_manual_guests_no(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    await state.update_data(manual_max_guest=0, manual_randomizer_enabled=False)
    await show_manual_collection_confirm(callback, state)

@router.callback_query(F.data == "manual_guests_yes")
async def process_manual_guests_yes(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    await safe_edit_text(callback.message, "Сколько мест для гостей?", parse_mode="Markdown")
    await state.set_state(AdminStates.waiting_manual_max_guest)
    await callback.answer()

@router.message(AdminStates.waiting_manual_max_guest)
async def process_manual_max_guest(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    count = validate_input(message.text.strip() if message.text else "", 1, 10000)
    if count is None:
        await message.answer("❌ Введите целое число")
        return

    await state.update_data(manual_max_guest=count)
    await message.answer(
        "Подключить рандомайзер гостей?\n\n"
        "Если включить - как только заполнятся ВСЕ места дилеров/спонсоров, "
        "бот сам разыграет гостевые места случайно среди тех, кто уже написал "
        "боту и ждёт роли (⏳ «Ожидают выбора роли»), и пришлёт вам финальный "
        "список с кнопкой «🎮 Пригласить в игру».\n\n"
        "Если выключить - можно будет запустить рандомайзер вручную в любой "
        "момент через «🎲 Гости SCM».",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Да, подключить", callback_data="manual_randomizer_yes")],
            [InlineKeyboardButton(text="❌ Нет, вручную", callback_data="manual_randomizer_no")],
        ]),
        parse_mode="Markdown"
    )
    await state.set_state(None)

@router.callback_query(F.data.in_({"manual_randomizer_yes", "manual_randomizer_no"}))
async def process_manual_randomizer_choice(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    await state.update_data(manual_randomizer_enabled=callback.data == "manual_randomizer_yes")
    await show_manual_collection_confirm(callback, state)

async def show_manual_collection_confirm(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    randomizer_line = "✅ Включён" if data.get('manual_randomizer_enabled') else "❌ Выключен (вручную)"
    max_guest = data.get('manual_max_guest', 0)

    lines = [
        "🔎 *ПРОВЕРЬТЕ ПЕРЕД ПУБЛИКАЦИЕЙ*",
        "━━━━━━━━━━━━━━━━━━━━━━",
        "",
        f"📝 *Анонс:*\n{sanitize_text(data['manual_announce'])}",
        "",
        f"🕐 *Время:* {data['manual_time']}",
        "",
    ]
    if data['manual_include_donat']:
        details_preview = f"📱 {sanitize_text(data['manual_payment_phone'])}\n🏦 {sanitize_text(data['manual_payment_bank'])}"
        if data.get('manual_payment_comment'):
            details_preview += f"\n💬 {sanitize_text(data['manual_payment_comment'])}"
        lines += [
            f"💳 *Оплата:* {data['manual_payment_method_name']}\n{details_preview}",
            "",
            f"🕺 *Вечеринок:* {data['manual_party_count']}",
            "",
            f"🎫 *Мест дилерам:* {data['manual_max_donat']}",
            f"🎫 *Билетов всего:* {data['manual_max_tickets']}",
            f"🎫 *Мин. билетов:* {data['manual_min_tickets']}",
            f"💵 *Цена билета:* {data['manual_price_per_ticket']}₽",
            "",
        ]
    if data['manual_include_ruby']:
        lines += [
            f"💎 *Мест спонсорам:* {data['manual_max_ruby']}",
            f"💎 *Мин. рубинов:* {data['manual_min_ruby']}",
            "",
        ]
    if max_guest > 0:
        lines += [
            f"🎲 *Мест гостям:* {max_guest}",
            f"🎰 *Рандомайзер гостей:* {randomizer_line}",
            "",
        ]
    lines.append("Опубликовать анонс и открыть сбор с этими настройками?")

    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Опубликовать и открыть сбор", callback_data="admin_manual_collection_confirm")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_main")]
    ])
    await safe_edit_text(callback.message, "\n".join(lines), reply_markup=keyboard, parse_mode="Markdown")
    await callback.answer()

@router.callback_query(F.data == "admin_manual_collection_confirm")
async def admin_manual_collection_confirm(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    data = await state.get_data()
    required = ['manual_announce', 'manual_time', 'manual_include_donat', 'manual_include_ruby']
    if data.get('manual_include_donat'):
        required += ['manual_payment_method', 'manual_payment_phone', 'manual_payment_bank', 'manual_party_count']
    if not all(k in data for k in required):
        await callback.answer("❌ Данные потерялись, начните заново", show_alert=True)
        await state.clear()
        return

    # Manual slot 2 has its own settings, topic, applications and receipts.
    if data.get("collection_slot") == 2:
        await publish_collection_two_from_wizard(callback, state, data, mode="manual")
        return

    chat_id = get_welcome_chat_id()
    if not chat_id:
        await callback.answer("❌ Группа не привязана (Привязка к группе)", show_alert=True)
        return

    # Тот же фикс тайминга callback.answer(), что и в admin_auto_mode_confirm -
    # см. комментарий там подробно.
    await callback.answer("⏳ Публикую и рассылаю...")
    try:
        await safe_edit_text(callback.message, "⏳ *Публикую анонс и рассылаю уведомления...*", parse_mode="Markdown")
    except Exception:
        pass

    include_donat = data['manual_include_donat']
    include_ruby = data['manual_include_ruby']
    max_guest = data.get('manual_max_guest', 0)
    randomizer_enabled = data.get('manual_randomizer_enabled', False)

    with Database() as db:
        db.set_setting('party_announce_text', data['manual_announce'])
        set_party_time(db, data['manual_time'])

        # Сбор только для спонсоров - реальной оплаты нет (участники шлют
        # скрин рубинов/алмазов, не переводят деньги) и номер вечеринки тут
        # не при чём - способ оплаты и party_count НЕ трогаем вообще (остаются
        # такими же, как были - это глобальные настройки, общие для всего
        # бота, не только для этого сбора).
        if include_donat:
            comment = data.get('manual_payment_comment', '')
            # см. аналогичный комментарий в auto-режиме - details попадает в
            # payment_details_{method}, который потом уходит каждому участнику
            # с parse_mode="Markdown", поэтому обязательно экранируем.
            details = f"📱 {sanitize_text(data['manual_payment_phone'])}\n🏦 {sanitize_text(data['manual_payment_bank'])}"
            if comment:
                details += f"\n💬 {sanitize_text(comment)}"
            db.set_setting('payment_method', data['manual_payment_method'])
            db.set_setting(f"payment_details_{data['manual_payment_method']}", details)
            db.set_setting('party_count', str(data['manual_party_count']))

        # Роль, которой нет в этом сборе, получает лимит 0 - это заставляет
        # её пропасть у участников при выборе роли (current_role_selection_keyboard)
        # и из объявлений/статистики (slots_line в update_party_slots_message
        # и т.д.) - см. "Грабли" в README про этот принцип.
        db.set_setting('max_donat', str(data['manual_max_donat']) if include_donat else '0')
        db.set_setting('max_tickets', str(data['manual_max_tickets']) if include_donat else '0')
        db.set_setting('min_tickets_override', str(data['manual_min_tickets']) if include_donat else '0')
        if include_donat:
            db.set_setting('price_per_ticket', str(data['manual_price_per_ticket']))

        db.set_setting('max_ruby', str(data['manual_max_ruby']) if include_ruby else '0')
        db.set_setting('min_ruby_override', str(data['manual_min_ruby']) if include_ruby else '0')

        db.set_setting('max_guest', str(max_guest))
        db.set_setting('auto_randomizer_enabled', '1' if randomizer_enabled else '0')
        db.set_setting('randomizer_triggered', '')

    # См. тот же комментарий в admin_auto_mode_confirm - дописываем
    # минимальные пороги в публикуемый анонс. Тут же ещё и роль, которой
    # нет в этом сборе (include_donat/include_ruby), корректно пропускаем -
    # не показываем порог по билетам в сборе "только спонсоры", и наоборот.
    threshold_lines = []
    if include_donat:
        threshold_lines.append(f"🎫 Минимум билетов для дилера: {data['manual_min_tickets']}")
    if include_ruby:
        threshold_lines.append(f"💎 Минимум рубинов для участия: {data['manual_min_ruby']}")
    announce_with_thresholds = data['manual_announce']
    if threshold_lines:
        announce_with_thresholds += "\n\n" + "\n".join(threshold_lines)

    bot_info = await callback.bot.get_me()
    deep_link = f"https://t.me/{bot_info.username}?start=join"
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🎟 Перейти к боту для участия", url=deep_link)]]
    )

    try:
        sent = await callback.bot.send_message(
            chat_id,
            announce_with_thresholds,
            message_thread_id=get_welcome_topic_id(),
            reply_markup=kb,
            parse_mode="Markdown"
        )
    except Exception as e:
        try:
            await safe_edit_text(callback.message, f"❌ *Не удалось опубликовать анонс:*\n{e}", parse_mode="Markdown")
        except Exception:
            pass
        return

    with Database() as db:
        db.set_setting('announcement_message_id', str(sent.message_id))
        db.set_setting('announcement_chat_id', str(chat_id))
        mark_collection_opened(db)
        db.set_setting('collection_created_by', str(callback.from_user.id))
        db.set_setting('collection_created_by_name', callback.from_user.full_name)
        # См. тот же комментарий в admin_auto_mode_confirm - "Собрано SCM"
        # обнуляем прямо при открытии, не полагаясь только на закрытие
        # предыдущего сбора.
        db.reset_stats()

    await maybe_trigger_auto_randomizer(callback.bot)
    await notify_pending_users_collection_started(
        callback.bot,
        f"🎉 *Начался сбор SCM Party!*\n\nВремя: {data['manual_time']}\nМожете участвовать - жмите кнопку ниже:",
        deep_link=deep_link
    )

    await state.clear()
    randomizer_line = "✅ Включён" if randomizer_enabled else "❌ Выключен"
    summary = [
        "✅ *Готово! Анонс опубликован, сбор открыт.*",
        "",
        f"🕐 Время: {data['manual_time']}",
        "",
    ]
    if include_donat:
        summary.insert(3, f"🕺 Номер вечеринки: {data['manual_party_count']}")
        summary.append(
            f"🎫 Мест дилерам: {data['manual_max_donat']} (билетов всего {data['manual_max_tickets']}, "
            f"мин. {data['manual_min_tickets']} на человека, {data['manual_price_per_ticket']}₽/билет)"
        )
    if include_ruby:
        summary.append(f"💎 Мест спонсорам: {data['manual_max_ruby']} (мин. {data['manual_min_ruby']} рубинов)")
    if max_guest > 0:
        summary.append(f"🎲 Мест гостям: {max_guest}")
        summary.append(f"🎰 Рандомайзер гостей: {randomizer_line}")

    await safe_edit_text(callback.message, "\n".join(summary), parse_mode="Markdown")
    await update_party_slots_message(callback.bot)

@router.callback_query(F.data == "admin_close_collection_start")
async def admin_close_collection_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    with Database() as db:
        current = db.get_setting('collection_open', '0') == '1'

    if not current:
        await callback.answer("Сбор уже закрыт", show_alert=True)
        return

    a, b = random.randint(1, 9), random.randint(1, 9)
    await state.update_data(close_captcha_answer=a + b)
    await send_callback_with_background(
        callback,
        "⏸ *ЗАКРЫТЬ СБОР*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Это серьёзное действие (потребуется вернуть деньги оплатившим), "
        "поэтому сначала проверка.\n\n"
        f"Решите пример: *{a} + {b} = ?*\n\nВведите ответ числом:",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="admin_main")]]
        ),
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_close_captcha)
    await callback.answer()

@router.message(AdminStates.waiting_close_captcha)
async def process_close_captcha(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    data = await state.get_data()
    expected = data.get('close_captcha_answer')
    answer = validate_input(message.text.strip() if message.text else "", -1000, 1000)

    if answer is None or answer != expected:
        await message.answer("❌ Неверно. Отменено - если хотели закрыть сбор, нажмите кнопку ещё раз.")
        await state.clear()
        return

    await state.clear()
    await message.answer(
        "⚠️⚠️⚠️ *ВЫ ТОЧНО ХОТИТЕ ЗАКРЫТЬ СБОР?!* ⚠️⚠️⚠️\n\n"
        "*СБОР НЕ СОСТОЯЛСЯ ИЛИ ВСЁ-ТАКИ НЕТ?*\n\n"
        "Все участники (донатеры/спонсоры/гости) тихо сбросятся в «⏳ Ожидают "
        "выбора роли» без уведомлений, статистика обнулится. Деньги оплатившим "
        "донатерам и спонсорам вернуть нужно будет самостоятельно вручную - "
        "перед сбросом автоматически сделается бэкап со всеми данными на "
        "случай, если понадобится посмотреть, кому сколько возвращать.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ ДА, ЗАКРЫТЬ", callback_data="admin_close_collection_really")],
            [InlineKeyboardButton(text="❌ Нет, вернуться в меню", callback_data="admin_main")]
        ]),
        parse_mode="Markdown"
    )

@router.callback_query(F.data == "admin_close_collection_really")
async def admin_close_collection_really(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return

    await state.clear()

    with Database() as db:
        db.create_backup("Авто: перед закрытием сбора")
        db.set_setting('collection_open', '0')
        mark_collection_closed_early(db)
        announce_msg_id = db.get_setting('announcement_message_id', '')
        announce_chat_id = db.get_setting('announcement_chat_id', '')

        participants = db.get_all_participants()
        # БАГ, который это чинит: раньше сбрасывались только те, у кого РОЛЬ уже
        # DONAT/RUBY/GUEST - те, кто ещё числился PENDING (чек только на
        # проверке, или уже отклонён, но заявку не подавали заново) вообще
        # не попадали под сброс. Итог: после закрытия сбора у таких людей
        # "чек отклонён - попробуйте снова" висел в профиле НАВСЕГДА (сбор
        # закрыт, а статус не сброшен), а их чек, ожидавший проверки, всё ещё
        # можно было одобрить/отклонить админом уже ПОСЛЕ закрытия сбора.
        to_reset = [p.user_id for p in participants if p.role in (ParticipantRole.DONAT, ParticipantRole.RUBY, ParticipantRole.GUEST)
                    or (p.role == ParticipantRole.PENDING and p.receipt_status in ('pending', 'rejected'))]
        cleared_pending_guest_flags = db.clear_pending_guest_flags()
        db.set_setting('plus_guest_extra_slots', '0')  # разовая добавка мест за баллы - только на ТЕКУЩИЙ сбор, сбрасывается при закрытии
        reset_count = len(to_reset)
        # На крайний случай - снимок состава ДО сброса (см. build_compact_snapshot_text),
        # чтобы админ, просто нажавший "Закрыть" и не заходивший в списки, всё
        # равно получил, кто был в сборе.
        snapshot_entries = [
            {'role': p.role, 'name': p.name, 'nickname': p.game_nickname,
             'tag': p.game_tag, 'tickets': p.tickets, 'ruby_amount': p.ruby_amount}
            for p in participants if p.role in (ParticipantRole.DONAT, ParticipantRole.RUBY, ParticipantRole.GUEST)
        ]

        for uid in to_reset:
            db.reset_participant_to_pending(uid)

        db.reset_stats()

    # Удаляем предыдущее сообщение-приглашение (с кнопкой "Перейти к боту"), если оно есть
    if announce_msg_id and announce_chat_id:
        try:
            await callback.bot.delete_message(int(announce_chat_id), int(announce_msg_id))
        except Exception as e:
            logger.warning(f"Не удалось удалить сообщение анонса при закрытии сбора: {e}")

    welcome_chat_id = get_welcome_chat_id()
    if welcome_chat_id:
        try:
            await callback.bot.send_message(
                welcome_chat_id,
                "⏸ *Сбор участников SCM Party закрыт*",
                message_thread_id=get_welcome_topic_id(),
                parse_mode="Markdown"
            )
        except Exception as e:
            logger.warning(f"Не удалось опубликовать закрытие сбора в группу: {e}")

    await safe_edit_text(
        callback.message,
        f"✅ *Сбор закрыт.*\n\n"
        f"🔄 Участников сброшено в ожидание: {reset_count}\n"
        f"📊 Статистика обнулена\n"
        f"💾 Бэкап сделан",
        parse_mode="Markdown"
    )
    await callback.answer()
    await update_party_slots_message(callback.bot)

    # См. тот же комментарий в complete_finalize - снимок на крайний случай.
    if snapshot_entries:
        try:
            await callback.bot.send_message(
                callback.from_user.id,
                build_compact_snapshot_text(snapshot_entries, "СОСТАВ ЗАКРЫТОГО СБОРА"),
                parse_mode="Markdown"
            )
        except Exception as e:
            logger.warning(f"Не удалось отправить компактный снимок сбора после закрытия: {e}")

# ===== ВСПОМОГАТЕЛЬНОЕ: АВТО-УДАЛЕНИЕ СООБЩЕНИЙ =====

async def delete_message_after_delay(bot, chat_id: int, message_id: int, delay_seconds: int):
    """Удаляет сообщение через delay_seconds. Используется для авто-удаления
    служебных подтверждений бота, чтобы не захламлять тему/чат."""
    await asyncio.sleep(delay_seconds)
    try:
        await bot.delete_message(chat_id, message_id)
    except Exception as e:
        logger.debug(f"Не удалось авто-удалить сообщение {message_id} в чате {chat_id}: {e}")

async def game_reminder_watchdog(bot):
    """Вечный фоновый цикл: раз в минуту проверяет время относительно party_time
    (считается сегодняшним). Через час после начала - автоматически закрывает
    сбор: бэкап, сброс всех донатеров/спонсоров/гостей в ожидание, сбор
    закрывается.

    Раньше тут же были "за час до начала - предложить продлить" и "за 30
    минут - напоминание с кнопкой Войти в игру" - убраны совсем (спамили
    группу поверх сообщений от рандомайзера гостей/"Пригласить в игру")."""
    while True:
        try:
            with Database() as db:
                # Раз в сутки чистим бэкапы старше 3 дней - на случай затишья, когда
                # долго не создаётся ни одного нового бэкапа (create_backup чистит
                # сама при каждом вызове, но этого недостаточно, если вызовов давно
                # не было).
                today_str = datetime.now().strftime('%Y-%m-%d')
                if db.get_setting('backups_last_cleanup_date', '') != today_str:
                    db.cleanup_old_backups(days=3)
                    db.set_setting('backups_last_cleanup_date', today_str)

                # Дневная статистика активности группы - храним только последние
                # 30 дней, иначе таблица растёт бесконечно (запись на человека в день).
                if db.get_setting('activity_daily_last_cleanup_date', '') != today_str:
                    db.cleanup_old_daily_activity(days=30)
                    db.set_setting('activity_daily_last_cleanup_date', today_str)

                # Рейтинг/бейджи обнуляются раз в полгода целиком - следующая
                # проверка каждую минуту (тот же цикл), но реально срабатывает
                # только когда 180 дней истекло с прошлого обнуления.
                rating_period_start_str = db.get_setting('rating_period_start', '')
                if not rating_period_start_str:
                    db.set_setting('rating_period_start', datetime.now().isoformat())
                else:
                    try:
                        rating_period_start = datetime.fromisoformat(rating_period_start_str)
                    except ValueError:
                        rating_period_start = datetime.now()
                        db.set_setting('rating_period_start', rating_period_start.isoformat())
                    if datetime.now() - rating_period_start >= timedelta(days=180):
                        db.reset_all_badge_stats()
                        db.set_setting('rating_period_start', datetime.now().isoformat())
                        logger.info("🏆 Рейтинг/бейджи обнулены - прошло 6 месяцев")

                # Модуль активности группы - проверка неактивных раз в сутки
                # (предупреждения + автокик), см. maybe_run_inactivity_check().
                run_activity_check = db.get_setting('activity_last_check_date', '') != today_str
                if run_activity_check:
                    db.set_setting('activity_last_check_date', today_str)

                expired_user_votes = db.get_expired_user_collection_votes()

            if run_activity_check:
                try:
                    await maybe_run_inactivity_check(bot)
                except Exception as e:
                    logger.error(f"Ошибка проверки неактивных участников: {e}")

            try:
                await maybe_post_daily_checkin(bot)
            except Exception as e:
                logger.error(f"Ошибка публикации ежедневной отметки 'Я здесь': {e}")

            # По просьбе - еженедельная публикация топ-3 по Е-баллам в топик
            # отключена (см. maybe_post_plus_weekly_stats: теперь сразу return,
            # ничего не постит и не начисляет недельные бонусы за серию).            try:
                await maybe_pay_salaries(bot)
            except Exception as e:
                logger.error(f"Ошибка выплаты зарплаты Е-баллами: {e}")

            for uc in expired_user_votes:
                try:
                    await finalize_user_collection_vote(bot, uc)
                except Exception as e:
                    logger.error(f"Ошибка подведения итогов голосования сбора пользователя {uc.id}: {e}")

            # "За час до начала - продлить сбор?", "За 30 минут - напоминание
            # с кнопкой Войти в игру" и "автозакрытие через час после
            # party_time" убраны совсем (по просьбе) - слишком спамили в
            # группу отдельными сообщениями поверх того, что уже приходит от
            # рандомайзера гостей/"Пригласить в игру" при заполнении мест.
            # Закрытие сбора теперь привязано к реальному моменту отправки
            # кнопки "Войти в игру" (через 5 минут после неё) - см.
            # close_collection_after_invite, вызывается из invsel_send.
        except Exception as e:
            logger.error(f"Ошибка в game_reminder_watchdog: {e}")
        await asyncio.sleep(60)

async def close_collection_after_invite(bot, delay_seconds: int = 300):
    """Закрывает сбор через delay_seconds (по умолчанию 5 минут) после того,
    как в группу отправлена кнопка "Войти в игру" (см. invsel_send). Заменяет
    собой старое автозакрытие "через час после party_time" - теперь привязано
    к реальному моменту, когда все данные разосланы и игра действительно
    вот-вот начнётся, а не к заранее заданному времени."""
    await asyncio.sleep(delay_seconds)
    try:
        with Database() as db:
            if db.get_setting('collection_open', '0') != '1':
                return  # уже закрыт вручную/по-другому - ничего не делаем

            db.create_backup("Авто: закрытие через 5 мин после 'Войти в игру'")
            # См. тот же комментарий про баг с "чек отклонён - попробуйте
            # снова", застревающий навсегда - сбрасываем и тех, кто ещё
            # PENDING с чеком на проверке/отклонённым, не только уже
            # одобренных.
            paid_participants = [
                p for p in db.get_all_participants()
                if p.role in (ParticipantRole.DONAT, ParticipantRole.RUBY, ParticipantRole.GUEST)
                or (p.role == ParticipantRole.PENDING and p.receipt_status in ('pending', 'rejected'))
            ]
            reset_ids = [p.user_id for p in paid_participants]
            for uid in reset_ids:
                db.reset_participant_to_pending(uid)
            # Как при ручном завершении: не переносить деньги и регистрации
            # прошедшего сбора в статистику следующего. Бэкап выше уже создан.
            db.reset_stats()
            db.set_setting('collection_open', '0')

        welcome_chat_id = get_welcome_chat_id()
        if welcome_chat_id and reset_ids:
            try:
                await bot.send_message(
                    welcome_chat_id,
                    "🏁 *Игра окончена!*\n\n"
                    "Сбор автоматически закрыт. Спасибо всем за участие, "
                    "увидимся на следующей SCM Party! 🎉",
                    message_thread_id=get_welcome_topic_id(),
                    parse_mode="Markdown"
                )
            except Exception as e:
                logger.warning(f"Не удалось опубликовать 'Игра окончена' в группу: {e}")

        await update_party_slots_message(bot)
        logger.info(f"🏁 Авто-закрытие сбора (через 5 мин после 'Войти в игру'): сброшено {len(reset_ids)} участников")
    except Exception as e:
        logger.error(f"Ошибка в close_collection_after_invite: {e}")

@router.callback_query(F.data == "admin_manage_users")
async def admin_manage_users(callback: CallbackQuery):
    """Целевая точка "Назад" у нескольких более глубоких инлайн-экранов -
    как и остальные подобные точки, убирает инлайн-клавиатуру у старого
    сообщения и открывает reply-версию снизу."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await _render_back_manage_users(callback.message, callback.from_user.id)
    await callback.answer()

@router.callback_query(F.data == "admin_pending_users")
async def admin_pending_users(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    text, keyboard = build_admin_bot_directory_page("telegram", 0)
    await send_callback_with_background(callback, text, reply_markup=keyboard, parse_mode=None)
    await callback.answer()

@router.callback_query(F.data.startswith("admin_pending_users_page_"))
async def admin_pending_users_page(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    page = int(callback.data[len("admin_pending_users_page_"):])
    await render_pending_users_page(callback, page)

async def render_pending_users_page(callback: CallbackQuery, page: int):
    per_page = 15
    with Database() as db:
        pending = db.get_participants_by_role(ParticipantRole.PENDING)

    if not pending:
        await send_callback_with_background(
            callback,
            "👥 *ПОЛЬЗОВАТЕЛИ БОТА*\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "Сейчас никто не ожидает выбора роли.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="admin_manage_users")]]
            ),
            parse_mode="Markdown"
        )
        await callback.answer()
        return

    total_pages = max(1, (len(pending) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    chunk = pending[page * per_page: page * per_page + per_page]

    text = (
        "👥 *ПОЛЬЗОВАТЕЛИ БОТА*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
    )
    for i, p in enumerate(chunk, page * per_page + 1):
        text += format_pending_user_block(i, p)
        text += "\n\n"
    text += f"\n━━━━━━━━━━━━━━━━━━━━━━\n🎯 *Всего: {len(pending)}*"

    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton(text="◀️ Пред", callback_data=f"admin_pending_users_page_{page - 1}"))
    if total_pages > 1:
        nav_row.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
    if (page + 1) * per_page < len(pending):
        nav_row.append(InlineKeyboardButton(text="След ▶️", callback_data=f"admin_pending_users_page_{page + 1}"))

    rows = []
    if nav_row:
        rows.append(nav_row)
    rows.append([InlineKeyboardButton(text="🔙 Назад", callback_data="admin_manage_users")])

    await send_callback_with_background(callback, text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="Markdown")
    await callback.answer()

@router.callback_query(F.data == "admin_create_user_start")
async def admin_create_user_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    await state.update_data(ext_mode='simple')
    await send_callback_with_background(
        callback,
        "➕ *СОЗДАТЬ ПОЛЬЗОВАТЕЛЯ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Для людей не из нашей группы - добавляете их в базу вручную "
        "(ник + тег). Попадают в «⏳ Ожидают выбора роли» и могут пользоваться "
        "ботом (участвовать в голосованиях и т.д.) без проверки подписки на группу.\n\n"
        "*Шаг 1 из 3.* Пришлите один из вариантов:\n"
        "• числовой ID (например: `123456789`)\n"
        "• перешлите сюда любое сообщение от этого человека\n\n"
        "_Юзернейм (`@username`/ссылку) можно попробовать, но Telegram обычно "
        "не даёт боту узнать ID по нему, если человек никогда не писал этому "
        "боту - для незнакомых людей надёжнее ID или пересылка._\n\n"
        "Как узнать ID: попросите человека написать любому боту вроде "
        "@userinfobot и прислать вам, что он покажет.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="🚫 Без ID (просто занять место)", callback_data="admin_noreg_simple")],
                [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_manage_users")]
            ]
        ),
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_external_user_id)
    await callback.answer()

@router.callback_query(F.data == "admin_add_collection_user_start")
async def admin_add_collection_user_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    await state.update_data(ext_mode='collection')

    with Database() as db:
        pending = db.get_participants_by_role(ParticipantRole.PENDING)[:20]

    rows = [[InlineKeyboardButton(text=f"{p.name[:25]}", callback_data=f"premcur_pick_{p.user_id}")] for p in pending]
    rows.append([InlineKeyboardButton(text="🏷 Добавить по тегу", callback_data="premcur_bytag")])
    rows.append([InlineKeyboardButton(text="🆕 Новый человек не из нашей группы (ID/пересылка)", callback_data="admin_add_collection_external")])
    rows.append([InlineKeyboardButton(text="🚫 Без ID (просто занять место)", callback_data="admin_noreg_collection")])
    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data="admin_manage_users")])

    note = "\n\n_(показаны первые 20 из ожидающих)_" if len(pending) == 20 else ""
    await send_callback_with_background(
        callback,
        "➕ *ДОБАВИТЬ В УЧАСТНИКИ СБОРА*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Выберите, кого добавить: из своего списка ожидающих (уже писали `+ник` в группе), "
        "по тегу, или добавьте совсем нового человека, если его нет ни в группе, ни в списках." + note,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="Markdown"
    )
    await callback.answer()

@router.callback_query(F.data == "admin_add_collection_external")
async def admin_add_collection_external(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    await state.update_data(ext_mode='collection')
    await send_callback_with_background(
        callback,
        "➕ *ДОБАВИТЬ В УЧАСТНИКИ СБОРА*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Для людей не из нашей группы - добавляете их с ролью "
        "(Донатер/Спонсор/Гость), и они сразу попадают в список участников "
        "сбора (как будто уже подтверждены), без проверки подписки на группу.\n\n"
        "*Шаг 1 из 4.* Пришлите один из вариантов:\n"
        "• числовой ID (например: `123456789`)\n"
        "• перешлите сюда любое сообщение от этого человека\n\n"
        "_Юзернейм (`@username`/ссылку) можно попробовать, но Telegram обычно "
        "не даёт боту узнать ID по нему, если человек никогда не писал этому "
        "боту - для незнакомых людей надёжнее ID или пересылка._\n\n"
        "Как узнать ID: попросите человека написать любому боту вроде "
        "@userinfobot и прислать вам, что он покажет.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="admin_manage_users")]]
        ),
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_external_user_id)
    await callback.answer()

@router.message(AdminStates.waiting_external_user_id)
async def process_external_user_id(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещён")
        return

    resolved_user_id = None
    resolved_name = None
    resolved_username = None

    # Способ 1 (самый надёжный) - админ переслал сюда любое сообщение от нужного
    # человека. Работает даже если человек никогда не писал этому боту.
    if message.forward_from:
        resolved_user_id = message.forward_from.id
        resolved_name = message.forward_from.full_name
        resolved_username = message.forward_from.username
    elif message.forward_sender_name:
        await message.answer(
            "❌ У этого человека скрыта информация о пересылке (приватность), "
            "поэтому по пересланному сообщению узнать его ID нельзя.\n\n"
            "Попробуйте прислать числовой ID (например, через @userinfobot)."
        )
        return
    elif message.text:
        raw = message.text.strip()
        if raw.lstrip('-').isdigit():
            resolved_user_id = int(raw)
        else:
            username = raw.lstrip('@')
            if 't.me/' in username:
                username = username.split('t.me/')[-1]
            username = username.split('?')[0].strip('/')
            try:
                chat = await message.bot.get_chat(f"@{username}")
                resolved_user_id = chat.id
                resolved_name = chat.full_name if hasattr(chat, 'full_name') else chat.first_name
                resolved_username = chat.username
            except Exception as e:
                await message.answer(
                    "❌ Не удалось найти пользователя по этой ссылке/юзернейму.\n\n"
                    "Это ограничение Telegram: бот не может узнать ID человека по "
                    "юзернейму, если тот никогда не писал этому боту и не состоит "
                    "с ним в общей группе - для незнакомых людей это просто не "
                    "работает, и дело не в ошибке.\n\n"
                    "Два рабочих варианта:\n"
                    "1️⃣ Попросите его прислать вам его ID через @userinfobot и "
                    "пришлите сюда это число.\n"
                    "2️⃣ Если у вас есть с ним личная переписка - перешлите сюда "
                    "любое его сообщение, я возьму ID из пересылки.",
                )
                return
    else:
        await message.answer(
            "❌ Пришлите числовой ID, @username, ссылку на профиль - или перешлите "
            "сюда любое сообщение от этого человека."
        )
        return

    if not resolved_user_id:
        await message.answer("❌ Не удалось распознать. Введите числовой ID или @username")
        return

    with Database() as db:
        existing = db.get_participant(resolved_user_id)
    if existing:
        await message.answer(
            f"⚠️ Этот пользователь уже есть в базе: *{sanitize_text(existing.name)}* "
            f"(роль: {get_role_name(existing.role)}).\n\n"
            "Создание нового отменено.",
            parse_mode="Markdown"
        )
        await state.clear()
        return

    data = await state.get_data()
    mode = data.get('ext_mode', 'simple')

    await state.update_data(
        ext_user_id=resolved_user_id,
        ext_name=resolved_name,
        ext_username=resolved_username
    )

    if mode == 'collection':
        await message.answer(
            "✅ Пользователь найден.\n\n"
            "*Шаг 2 из 4.* Выберите роль:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="💰 Донатер", callback_data="ext_role_donat")],
                [InlineKeyboardButton(text="💎 Спонсор", callback_data="ext_role_ruby")],
                [InlineKeyboardButton(text="🎲 Гость", callback_data="ext_role_guest")],
                [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_manage_users")]
            ]),
            parse_mode="Markdown"
        )
    else:
        await message.answer(
            "✅ Пользователь найден.\n\n"
            "*Шаг 2 из 3.* Введите игровой никнейм:",
            parse_mode="Markdown"
        )
        await state.set_state(AdminStates.waiting_external_nickname)

@router.callback_query(F.data.startswith("admin_noreg_"))
async def handle_noreg_participant(callback: CallbackQuery, state: FSMContext):
    """"Без ID" - для случаев, когда человек оплатил лично/наличными в обход
    бота, у него нет Telegram-аккаунта в системе. Пропускаем ТОЛЬКО шаг
    определения Telegram ID (ставится синтетический) и имя из Telegram
    ("Без регистрации", реального-то нет) - игровой ник и тег при этом
    вводятся по-настоящему, как обычно, дальше по тому же флоу."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    mode = callback.data[len("admin_noreg_"):]  # 'simple' или 'collection'
    synthetic_id = generate_synthetic_user_id()

    await state.update_data(
        ext_mode=mode,
        ext_user_id=synthetic_id,
        ext_name="Без регистрации",
        ext_username=None,
    )

    if mode == 'collection':
        await safe_edit_text(
            callback.message,
            "🚫 *БЕЗ РЕГИСТРАЦИИ*\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"Займёт место в статистике как «Без регистрации» (ID `{synthetic_id}`) - "
            "без реального Telegram-аккаунта. Игровой ник и тег ниже вводятся как обычно.\n\n"
            "*Шаг 2 из 4.* Выберите роль:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="💰 Донатер", callback_data="ext_role_donat")],
                [InlineKeyboardButton(text="💎 Спонсор", callback_data="ext_role_ruby")],
                [InlineKeyboardButton(text="🎲 Гость", callback_data="ext_role_guest")],
                [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_manage_users")]
            ]),
            parse_mode="Markdown"
        )
    else:
        await safe_edit_text(
            callback.message,
            "🚫 *БЕЗ РЕГИСТРАЦИИ*\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"Займёт место как «Без регистрации» (ID `{synthetic_id}`) - без реального "
            "Telegram-аккаунта. Игровой ник и тег ниже вводятся как обычно.\n\n"
            "*Шаг 2 из 3.* Введите игровой никнейм:",
            parse_mode="Markdown"
        )
        await state.set_state(AdminStates.waiting_external_nickname)
    await callback.answer()

@router.callback_query(F.data.startswith("ext_role_"))
async def process_external_role(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    role_key = callback.data[len("ext_role_"):]
    role_map = {
        'donat': (ParticipantRole.DONAT, "💰 Донатер"),
        'ruby': (ParticipantRole.RUBY, "💎 Спонсор"),
        'guest': (ParticipantRole.GUEST, "🎲 Гость"),
    }
    if role_key not in role_map:
        await callback.answer("❌ Ошибка", show_alert=True)
        return

    role, role_label = role_map[role_key]
    data = await state.get_data()
    if 'ext_user_id' not in data:
        await callback.answer("❌ Сессия потерялась, начните заново", show_alert=True)
        return

    await state.update_data(ext_role=role.value, ext_role_label=role_label)
    await safe_edit_text(
        callback.message,
        f"✅ Роль: {role_label}\n\n"
        "*Шаг 3 из 4.* Введите игровой никнейм:",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_external_nickname)
    await callback.answer()

@router.message(AdminStates.waiting_external_nickname)
async def process_external_nickname(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещён")
        return

    nickname = message.text.strip()[:30]
    if not nickname:
        await message.answer("❌ Ник не может быть пустым. Введите ещё раз:")
        return

    await state.update_data(ext_nickname=nickname)
    data = await state.get_data()
    mode = data.get('ext_mode', 'simple')
    step_label = "Шаг 4 из 4" if mode == 'collection' else "Шаг 3 из 3"
    await message.answer(
        f"*{step_label}.* Введите игровой тег:",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_external_tag)

@router.message(AdminStates.waiting_external_tag)
async def process_external_tag(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещён")
        return

    tag = message.text.strip()[:20]
    if not tag:
        await message.answer("❌ Тег не может быть пустым. Введите ещё раз:")
        return

    with Database() as db:
        existing_by_tag = db.get_participant_by_tag(tag)
    if existing_by_tag:
        await message.answer(
            f"❌ Тег «{sanitize_text(tag)}» уже занят участником «{sanitize_text(existing_by_tag.name)}». "
            "Введите другой тег:",
            parse_mode="Markdown"
        )
        return

    await state.update_data(ext_tag=tag)
    data = await state.get_data()
    mode = data.get('ext_mode', 'simple')
    role_value = data.get('ext_role')

    if mode == 'collection' and role_value in (ParticipantRole.DONAT.value, ParticipantRole.RUBY.value):
        unit_label = "билетов" if role_value == ParticipantRole.DONAT.value else "рубинов"
        await message.answer(
            f"*Шаг 4.5.* Сколько {unit_label} добавить этому участнику? Введите число:",
            parse_mode="Markdown"
        )
        await state.set_state(AdminStates.waiting_external_amount)
        return

    await show_external_user_confirmation(message, state)

async def show_external_user_confirmation(message: Message, state: FSMContext):
    data = await state.get_data()
    mode = data.get('ext_mode', 'simple')
    tag = data.get('ext_tag', '')

    role_line = f"🏷 Роль: {data.get('ext_role_label', '?')}\n" if mode == 'collection' else ""
    amount_line = ""
    if mode == 'collection' and 'ext_amount' in data:
        role_value = data.get('ext_role')
        if role_value == ParticipantRole.DONAT.value:
            amount_line = f"🎫 Билетов: {data['ext_amount']} ({data['ext_amount'] * get_price_per_ticket()}₽)\n"
        elif role_value == ParticipantRole.RUBY.value:
            amount_line = f"💎 Рубинов: {data['ext_amount']}\n"

    text = (
        "🔎 *ПРОВЕРЬТЕ ДАННЫЕ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🆔 ID: `{data['ext_user_id']}`\n"
        f"{role_line}"
        f"{amount_line}"
        f"🎮 Ник: {sanitize_text(data.get('ext_nickname', ''))}\n"
        f"🏷 Тег: {sanitize_text(tag)}\n\n"
        "Вы всё правильно ввели?"
    )
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Да, создать", callback_data="admin_create_user_confirm")],
        [InlineKeyboardButton(text="✏️ Ввести заново", callback_data="admin_create_user_restart")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_manage_users")]
    ])
    await message.answer(text, reply_markup=keyboard, parse_mode="Markdown")
    await state.set_state(None)

@router.message(AdminStates.waiting_external_amount)
async def process_external_amount(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещён")
        return

    amount = validate_input(message.text.strip() if message.text else "", 1, 100000)
    if amount is None:
        await message.answer("❌ Введите целое число от 1 и больше")
        return

    await state.update_data(ext_amount=amount)
    await show_external_user_confirmation(message, state)

@router.callback_query(F.data == "admin_create_user_restart")
async def admin_create_user_restart(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    mode = data.get('ext_mode', 'simple')
    await state.clear()
    if mode == 'collection':
        await admin_add_collection_user_start(callback, state)
    else:
        await admin_create_user_start(callback, state)

@router.callback_query(F.data == "admin_create_user_confirm")
async def admin_create_user_confirm(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    data = await state.get_data()
    mode = data.get('ext_mode', 'simple')
    user_id = data.get('ext_user_id')
    nickname = data.get('ext_nickname')
    tag = data.get('ext_tag')
    role_value = data.get('ext_role')

    if not user_id or not nickname or not tag or (mode == 'collection' and not role_value):
        await callback.answer("❌ Данные потерялись, начните заново", show_alert=True)
        await state.clear()
        return

    role = ParticipantRole(role_value) if mode == 'collection' else ParticipantRole.PENDING

    try:
        with Database() as db:
            existing = db.get_participant(user_id)
            if existing:
                await callback.answer("⚠️ Этот пользователь уже есть в базе", show_alert=True)
                await state.clear()
                return

            amount = data.get('ext_amount', 0)
            tickets = amount if role == ParticipantRole.DONAT else 0
            ruby_amount = amount if role == ParticipantRole.RUBY else 0
            total_price = tickets * get_price_per_ticket()

            participant = db.register_primary_manual_participant({
                'user_id': user_id,
                'name': data.get('ext_name') or nickname,
                'username': data.get('ext_username'),
                'game_nickname': nickname,
                'game_tag': tag,
                'role': role,
                'tickets': tickets,
                'ruby_amount': ruby_amount,
                'total_price': total_price,
                'paid': mode == 'collection' and role != ParticipantRole.GUEST,
                'receipt_status': ('approved' if role != ParticipantRole.GUEST else 'none') if mode == 'collection' else 'none',
                'external_member': True,
            })

    except ValueError as exc:
        await callback.answer(f"❌ {str(exc)[:175]}", show_alert=True)
        return
    await state.clear()

    if mode == 'collection':
        role_label = data.get('ext_role_label', get_role_name(role))
        amount_line = ""
        if role == ParticipantRole.DONAT:
            amount_line = f"🎫 {tickets} билетов ({total_price}₽)\n"
        elif role == ParticipantRole.RUBY:
            amount_line = f"💎 {ruby_amount} рубинов\n"
        await safe_edit_text(
            callback.message,
            "✅ *Пользователь создан и сразу в списке участников сбора!*\n\n"
            f"👤 {sanitize_text(participant.name)}\n"
            f"🏷 Роль: {role_label}\n"
            f"{amount_line}"
            f"🎮 {sanitize_text(nickname)} / {sanitize_text(tag)}"
            "\n\n"
            "Может пользоваться ботом (участвовать в голосованиях и т.д.) "
            "без проверки подписки на группу.\n\n"
            "⚠️ *Важно:* пока этот человек сам не напишет боту (`/start`), "
            "бот не сможет отправлять ему сообщения - таковы ограничения Telegram "
            "для ботов. Попросите его один раз запустить бота.",
            parse_mode="Markdown"
        )
        await update_party_slots_message(callback.bot)
        await maybe_trigger_auto_randomizer(callback.bot)
    else:
        await safe_edit_text(
            callback.message,
            "✅ *Пользователь создан!*\n\n"
            f"👤 {sanitize_text(participant.name)}\n"
            f"🎮 {sanitize_text(nickname)} / {sanitize_text(tag)}\n\n"
            "Он в списке «⏳ Ожидают выбора роли» и может пользоваться ботом "
            "(участвовать в голосованиях и т.д.) без проверки подписки на группу.\n\n"
            "⚠️ *Важно:* пока этот человек сам не напишет боту (`/start`), "
            "бот не сможет отправлять ему сообщения - таковы ограничения Telegram "
            "для ботов. Попросите его один раз запустить бота.",
            parse_mode="Markdown"
        )
    await callback.answer("✅ Создан")


@router.callback_query(F.data == "admin_pending_receipts")
async def admin_pending_receipts(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    with Database() as db:
        pending = db.get_pending_receipts()

    if not pending:
        await send_callback_with_background(callback, 
            "🧾 *Неподтверждённых чеков нет*",
            reply_markup=Keyboards.admin_back(),
            parse_mode="Markdown"
        )
        await callback.answer()
        return

    text = (
        "🧾 *НЕПОДТВЕРЖДЁННЫЕ ЧЕКИ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Если пользователь пишет, что чек не дошёл до вас - найдите его здесь "
        "и нажмите «Отправить повторно».\n\n"
    )
    rows = []
    for p in pending:
        role_label = "Донатер" if p.pending_role == ParticipantRole.DONAT else "Спонсор"
        text += f"👤 {sanitize_text(p.name)} - {role_label}\n"
        rows.append([InlineKeyboardButton(
            text=f"🔄 Отправить повторно: {p.name}",
            callback_data=f"admin_resend_receipt_{p.user_id}"
        )])
    rows.append([InlineKeyboardButton(text="🔙 Назад", callback_data="admin_manage_users")])

    await send_callback_with_background(callback, 
        text,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="Markdown"
    )
    await callback.answer()

@router.callback_query(F.data.startswith("admin_resend_receipt_"))
async def admin_resend_receipt(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    user_id = int(callback.data[len("admin_resend_receipt_"):])

    with Database() as db:
        participant = db.get_participant(user_id)

    if not participant or participant.receipt_status != 'pending' or not participant.receipt_file_id:
        await callback.answer("❌ Чек не найден или уже обработан", show_alert=True)
        return

    caption = (
        "🧾 *Новый чек на проверку* (повторная отправка)\n\n"
        f"👤 {sanitize_text(participant.name)}\n"
        f"🎮 {sanitize_text(participant.game_nickname)}\n"
        f"🏷 {sanitize_text(participant.game_tag)}\n\n"
    )
    if participant.pending_role == ParticipantRole.DONAT:
        caption += f"💰 Донатер: {participant.pending_tickets} билетов, {participant.pending_total_price}₽\n"
    else:
        caption += f"💎 Спонсор: {participant.pending_ruby_amount} 💎\n"

    admin_messages = {}
    for admin_id_str in get_all_admin_ids():
        admin_id = int(admin_id_str)
        try:
            sent = await callback.bot.send_photo(
                admin_id, participant.receipt_file_id,
                caption=caption,
                reply_markup=Keyboards.receipt_review_keyboard(user_id),
                parse_mode="Markdown"
            )
            admin_messages[str(admin_id)] = sent.message_id
        except Exception as e:
            logger.warning(f"Не удалось повторно отправить чек админу {admin_id}: {e}")

    if not admin_messages:
        await callback.answer("❌ Не удалось отправить ни одному админу", show_alert=True)
        return

    with Database() as db:
        db.update_participant(user_id, {'receipt_admin_messages': json.dumps(admin_messages)})

    await callback.answer(f"✅ Отправлено повторно ({len(admin_messages)} админ(ам))", show_alert=True)

@router.callback_query(F.data == "admin_delete_participants_warning")
async def admin_delete_participants_warning(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    text = (
        "⚠️ *УДАЛЕНИЕ УЧАСТНИКОВ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "За что отвечает этот раздел:\n"
        "Здесь показан список всех зарегистрированных участников SCM Party.\n\n"
        "❗️ *Последствия нажатия на участника в списке:*\n"
        "• Окончательное удаление требует *дополнительного подтверждения*\n"
        "• Его место (донат/рубины/гость) сразу освобождается для других\n"
        "• Сам участник *не получает уведомления* об удалении\n"
        "• Действие *необратимо* - вернуть его можно только повторной регистрацией с нуля\n\n"
        "Нажмите «Согласен, продолжить», если понимаете последствия и хотите открыть список."
    )
    await send_callback_with_background(callback, text, reply_markup=Keyboards.admin_delete_warning(), parse_mode="Markdown")
    await callback.answer()

@router.callback_query(F.data == "admin_participants")
async def admin_show_participants(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    await render_admin_participants_page(callback, 0)

@router.callback_query(F.data == "admin_participants_search")
async def admin_participants_search_start(callback: CallbackQuery, state: FSMContext):
    """Поиск по ID/тегу в списке "🗑 Удаление участников" - тот же список из
    171+ человек постранично листать неудобно, если известен ID или тег
    конкретного человека."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    await send_callback_with_background(
        callback,
        "🔍 Пришлите ID пользователя или игровой тег, кого найти:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="admin_participants")]])
    )
    await state.set_state(AdminStates.waiting_delete_participant_search)
    await callback.answer()

@router.message(AdminStates.waiting_delete_participant_search)
async def process_delete_participant_search(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    if message.text in KNOWN_MENU_BUTTON_TEXTS:
        await state.clear()
        return

    raw = (message.text or "").strip().lstrip("@")
    with Database() as db:
        p = None
        if raw.isdigit():
            p = db.get_participant(int(raw))
        if not p:
            p = db.get_participant_by_tag(raw)
        if not p:
            p = db.get_participant_by_username(raw)

    if not p:
        await message.answer("❌ Не нашёл такого участника. Пришлите ID или тег ещё раз (или «🔙 Назад к панели», чтобы отменить):")
        return

    await state.clear()
    role_note = {
        ParticipantRole.DONAT: f"💰 🎫{p.tickets} | {p.total_price}₽",
        ParticipantRole.RUBY: f"💎 {p.ruby_amount} рубинов SCM",
        ParticipantRole.GUEST: "🎲 Гость",
        ParticipantRole.PENDING: "⏳ Ожидает",
    }.get(p.role, "⏳ Ожидает")
    username_note = f" @{sanitize_text(p.username)}" if p.username else ""
    tag_note = f"\n🏷 Тег: `{sanitize_for_code_span(p.game_tag)}`" if p.game_tag else ""

    await message.answer(
        f"🔍 *Найден участник:*\n\n"
        f"{sanitize_text(p.name)}{username_note}\n"
        f"{role_note}{tag_note}\n\n"
        "❌ Нажмите ниже, чтобы перейти к подтверждению удаления:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=f"❌ Удалить {sanitize_text(p.name)}", callback_data=f"admin_remove_{p.user_id}")],
            [InlineKeyboardButton(text="🔍 Искать ещё", callback_data="admin_participants_search")],
        ]),
        parse_mode="Markdown"
    )

@router.callback_query(F.data.startswith("admin_participants_page_"))
async def admin_participants_page(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    page = int(callback.data[len("admin_participants_page_"):])
    await render_admin_participants_page(callback, page)

@router.callback_query(F.data == "noop")
async def noop_callback(callback: CallbackQuery):
    await callback.answer()

async def render_admin_participants_page(callback: CallbackQuery, page: int):
    per_page = 15
    with Database() as db:
        participants = db.get_all_participants()

        if not participants:
            await send_callback_with_background(callback, 
                "👥 *Нет зарегистрированных участников SCM*",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="admin_manage_users")]]
                ),
                parse_mode="Markdown"
            )
            await callback.answer()
            return

        total_pages = max(1, (len(participants) + per_page - 1) // per_page)
        page = max(0, min(page, total_pages - 1))
        chunk = participants[page * per_page: page * per_page + per_page]

        text = "🗑 *УДАЛЕНИЕ УЧАСТНИКОВ SCM* 🗑\n"
        text += "━━━━━━━━━━━━━━━━━━━━━━\n\n"

        for i, p in enumerate(chunk, page * per_page + 1):
            kind = "🚫 Без регистрации" if is_synthetic_no_id(p.user_id) else (
                "🛠 Добавлен админом" if p.external_member else "👤 Telegram"
            )
            text += f"{i}. {sanitize_text(p.game_nickname or p.name)}"
            if p.username:
                text += f" @{sanitize_text(p.username)}"
            text += f"\n   🏷 Тег: {sanitize_text(p.game_tag or '—')} | ID {p.user_id} | {kind}"
            text += f"\n   "
            if p.role == ParticipantRole.DONAT:
                text += f"💰 🎫{p.tickets} | {p.total_price}₽"
            elif p.role == ParticipantRole.RUBY:
                text += f"💎 {p.ruby_amount} рубинов SCM"
            elif p.role == ParticipantRole.GUEST:
                text += f"🎲 Гость"
            else:
                text += f"⏳ Ожидает"
            text += "\n"

        text += f"\n━━━━━━━━━━━━━━━━━━━━━━\n"
        text += f"📄 Страница {page + 1}/{total_pages} - всего {len(participants)}\n"
        text += "❌ Нажмите на участника для удаления"

        await send_callback_with_background(callback, 
            text,
            reply_markup=Keyboards.admin_participants_list(participants, page),
            parse_mode="Markdown"
        )
        await callback.answer()

@router.callback_query(F.data.startswith("admin_remove_") & ~F.data.startswith("admin_remove_guest"))
async def admin_remove_participant(callback: CallbackQuery):
    """Legacy delete-list action: show confirmation; never remove on first tap."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    try:
        raw_user_id = int(callback.data[len("admin_remove_"):])
    except ValueError:
        await callback.answer("Некорректный ID", show_alert=True)
        return
    if is_synthetic_no_id(raw_user_id):
        await show_synthetic_user_delete_warning(callback, abs(raw_user_id))
        return
    user_id = abs(raw_user_id)
    if user_id <= 0 or user_id == callback.from_user.id or is_admin(user_id):
        await callback.answer("Нельзя удалять администратора.", show_alert=True)
        return
    await send_callback_with_background(
        callback,
        f"⚠️ *Удалить всю регистрацию пользователя* `{user_id}`?\n\n"
        "Удалятся оба игровых профиля, ник, тег и текущие заявки по двум сборам. "
        "Финансовые архивы, бэкапы и баланс Clicker останутся.",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🗑 Подтвердить удаление", callback_data=f"admin_user_confirm_delete_{user_id}")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_participants")],
        ])
    )
    await callback.answer()


# ===== АДМИН: ГОСТИ =====

@router.callback_query(F.data == "admin_guests")
async def admin_manage_guests(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    with Database() as db:
        participants = db.get_all_participants()
        guests = [p for p in participants if p.role == ParticipantRole.GUEST]
        available = [p for p in participants if p.role == ParticipantRole.PENDING]

        text = "🎲 *УПРАВЛЕНИЕ ГОСТЯМИ SCM PARTY* 🎲\n"
        text += "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        text += f"👥 *Текущие гости:* {len(guests)}\n\n"

        if guests:
            text += "🎲 *Список гостей SCM:*\n"
            for i, g in enumerate(guests, 1):
                text += f"{i}. {sanitize_text(g.name)}"
                if g.username:
                    text += f" (@{sanitize_text(g.username)})"
                text += "\n"
        else:
            text += "❌ Нет гостей SCM\n\n"

        text += "━━━━━━━━━━━━━━━━━━━━━━\n"
        text += "💡 Гости выбираются *только рандомайзером* (/guests)"

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🗑 Удалить гостя", callback_data="admin_remove_guest")],
            [InlineKeyboardButton(text="🎲 Запустить рандомайзер", callback_data="admin_guest_run_randomizer")],
            [InlineKeyboardButton(text="🔙 Назад", callback_data="admin_main")]
        ]
    )

    await send_callback_with_background(callback, text, reply_markup=keyboard, parse_mode="Markdown")
    await callback.answer()

def parse_guest_list_text(text: str) -> list:
    """Парсит вставленный админом текст вида:
    1. Anastasia тег dj5jd
    2. Ziliboba being тег djjjj
    Имя может быть из нескольких слов - всё, что между номером и словом
    "тег", берётся как имя, дальше - сам тег. Возвращает список кортежей
    (исходная_строка, имя_или_None, тег_или_None)."""
    results = []
    for line in text.strip().split('\n'):
        line = line.strip()
        if not line:
            continue
        m = re.match(r'^\d+[\.\)]?\s*(.+?)\s+тег\s+(\S+)\s*$', line, re.IGNORECASE)
        if m:
            name, tag = m.group(1).strip(), m.group(2).strip()
            results.append((line, name, tag))
        else:
            results.append((line, None, None))
    return results

@router.callback_query(F.data == "admin_manual_guest_list_start")
async def admin_manual_guest_list_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    await safe_edit_text(
        callback.message,
        "📋 *СПИСОК ГОСТЕЙ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Пришлите список одним сообщением, по одному человеку на строку, "
        "формат - номер, имя, слово «тег» и сам тег:\n\n"
        "1. Anastasia тег dj5jd\n"
        "2. Ziliboba being тег djjjj\n\n"
        "Если тег есть в базе бота (среди «⏳ Ожидают роли») - найду по нему "
        "и переведу в гостя. Если тега в базе нет - просто добавлю нового "
        "гостя с этими данными (человек может вообще не быть в нашем списке).",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_manual_guest_list)
    await callback.answer()

@router.message(AdminStates.waiting_manual_guest_list)
async def process_manual_guest_list(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    parsed = parse_guest_list_text(message.text or "")
    if not parsed:
        await message.answer("❌ Пустой список. Пришлите список ещё раз:")
        return

    with Database() as db:
        max_guest = get_max_guest()
        current_guest_count = len(db.get_participants_by_role(ParticipantRole.GUEST))
        free_slots = max_guest - current_guest_count

        # Каждая строка - либо уже существующий в боте человек (ищем по тегу
        # среди "⏳ Ожидают роли" - переводим в гостя), либо СОВСЕМ новый
        # человек, которого в списке бота нет вообще (создаём с нуля - тег
        # НЕ обязан совпадать с кем-то в базе, см. уточнение).
        to_promote = []   # существующие Participant, только сменить роль
        to_create = []    # (name, tag) - создать новых с нуля
        bad_lines = []
        for raw_line, name, tag in parsed:
            if not tag:
                bad_lines.append(f"{raw_line} _(не разобрал строку - нет слова «тег»)_")
                continue
            p = db.get_participant_by_tag(tag)
            if p and p.role == ParticipantRole.PENDING:
                to_promote.append(p)
            elif p:
                bad_lines.append(f"{raw_line} _(этот тег уже занят другой ролью в боте)_")
            else:
                to_create.append((name or tag, tag))

        total_requested = len(to_promote) + len(to_create)
        overflow_count = 0
        if free_slots >= 0 and total_requested > free_slots:
            overflow_count = total_requested - free_slots
            # Сначала обрезаем новых (их проще добавить позже вручную), потом
            # уже существующих, если всё равно не хватает места.
            cut = overflow_count
            while cut > 0 and to_create:
                to_create.pop()
                cut -= 1
            while cut > 0 and to_promote:
                to_promote.pop()
                cut -= 1
        elif free_slots < 0:
            overflow_count = total_requested
            to_promote, to_create = [], []

        confirmed_ids = []
        for p in to_promote:
            try:
                db.assign_primary_guest(p.user_id)
            except ValueError as exc:
                bad_lines.append(f"{p.game_tag or p.user_id} _({exc})_")
                continue
            confirmed_ids.append(p.user_id)

        created_labels = []
        for name, tag in to_create:
            synthetic_id = generate_synthetic_user_id()
            try:
                db.register_primary_manual_participant({
                    'user_id': synthetic_id,
                    'name': sanitize_text(name),
                    'username': None,
                    'game_nickname': sanitize_text(name),
                    'game_tag': tag,
                    'role': ParticipantRole.GUEST,
                    'tickets': 0,
                    'ruby_amount': 0,
                    'total_price': 0,
                    'paid': False,
                    'receipt_status': 'none',
                    'external_member': True,
                })
            except ValueError as exc:
                bad_lines.append(f"{tag} _({exc})_")
                continue
            confirmed_ids.append(synthetic_id)
            created_labels.append(f"{sanitize_text(name)} `{sanitize_for_code_span(tag)}`")

    await state.clear()

    summary = f"✅ Добавлено гостей: {len(confirmed_ids)}\n"
    if created_labels:
        summary += f"   из них новых (не было в боте): {len(created_labels)}\n"
    if bad_lines:
        summary += "\n❌ *Не найдены/не распознаны:*\n" + "\n".join(f"• {n}" for n in bad_lines[:15])
        if len(bad_lines) > 15:
            summary += f"\n• ... и ещё {len(bad_lines) - 15}"
    if overflow_count:
        summary += (
            f"\n\n⚠️ *Свободных мест не хватило на {overflow_count} чел.* "
            "(эти строки просто не применены - при желании увеличьте лимит "
            "гостей и пришлите их отдельным списком ещё раз)."
        )
    await message.answer(summary, parse_mode="Markdown")

    if confirmed_ids:
        await notify_guests_selected(message.bot, confirmed_ids, source="ручной список")

@router.callback_query(F.data == "admin_guest_run_randomizer")
async def admin_guest_run_randomizer(callback: CallbackQuery, state: FSMContext):
    """"Сколько гостей" (guest_draw_count) убрана как отдельная настройка -
    ручной запуск рандомайзера теперь всегда добирает ВСЕ оставшиеся
    свободные места гостей (free_slots), а не заранее заданное число за
    один прогон. Лимит гостей целиком задаётся в мастере при открытии
    сбора (🤖 Авторежим / 🕹 Ручной сбор)."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    with Database() as db:
        participants = db.get_all_participants()
        available_count = len([p for p in participants if p.role == ParticipantRole.PENDING])
        current_guest_count = len([p for p in participants if p.role == ParticipantRole.GUEST])

    max_guest = get_max_guest()
    free_slots = max_guest - current_guest_count

    if free_slots <= 0:
        await send_callback_with_background(callback, 
            f"❌ *Лимит гостей уже заполнен*\n\n"
            f"Гостей: {current_guest_count}/{max_guest}\n"
            "Лимит гостей задаётся при открытии сбора (🤖 Авторежим / 🕹 Ручной сбор).",
            reply_markup=Keyboards.admin_back(),
            parse_mode="Markdown"
        )
        await callback.answer()
        return

    if available_count < 1:
        await send_callback_with_background(callback, 
            "❌ *Нет кандидатов для выбора в гости*\n\n"
            "Кандидаты - это участники, которые уже написали боту, но ещё не выбрали роль.",
            reply_markup=Keyboards.admin_back(),
            parse_mode="Markdown"
        )
        await callback.answer()
        return

    await show_guest_roll_preview(callback.bot, callback.message.chat.id, callback.message.message_id, state, free_slots)
    await callback.answer()

@router.callback_query(F.data == "admin_remove_guest")
async def admin_remove_guest(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    with Database() as db:
        guests = db.get_participants_by_role(ParticipantRole.GUEST)

        if not guests:
            await send_callback_with_background(callback, 
                "❌ *Нет гостей для удаления*",
                reply_markup=Keyboards.admin_back(),
                parse_mode="Markdown"
            )
            await callback.answer()
            return

        text = "🗑 *УДАЛЕНИЕ ГОСТЯ SCM PARTY*\n"
        text += "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        text += "Выберите гостя для удаления:\n\n"

        builder = InlineKeyboardBuilder()
        for p in guests:
            builder.button(
                text=f"❌ {sanitize_text(p.name)}",
                callback_data=f"admin_remove_guest_{p.user_id}"
            )
        builder.button(text="🔙 Назад", callback_data="admin_guests")
        builder.adjust(1)

        await send_callback_with_background(callback, 
            text,
            reply_markup=builder.as_markup(),
            parse_mode="Markdown"
        )
        await callback.answer()

@router.callback_query(F.data.startswith("admin_remove_guest_"))
async def admin_remove_guest_action(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    user_id = int(callback.data.split("_")[3])

    with Database() as db:
        participant = db.get_participant(user_id)
        if participant:
            # БАГ, который это чинит: раньше тут менялась ТОЛЬКО роль (role =
            # PENDING), а paid/tickets/ruby_amount/receipt_status/approved_at
            # оставались от прежней роли - человек становился "⏳ Ожидает
            # выбора роли", но в профиле у него всё равно висело "✅ Оплачено:
            # Да" от старой (уже удалённой) роли гостя. Все остальные места
            # сброса в PENDING (закрытие сбора, "Удалить с текущего сбора")
            # используют reset_participant_to_pending() именно чтобы полностью
            # очищать эти поля - переводим и это место на тот же метод.
            db.reset_participant_to_pending(user_id)

            await send_callback_with_background(callback, 
                f"✅ *Гость удален*\n\n"
                f"👤 {sanitize_text(participant.name)}",
                reply_markup=Keyboards.admin_back(),
                parse_mode="Markdown"
            )
        else:
            await send_callback_with_background(callback, 
                "❌ *Участник не найден*",
                reply_markup=Keyboards.admin_back(),
                parse_mode="Markdown"
            )

    await callback.answer()
    await update_party_slots_message(callback.bot)

@router.callback_query(F.data == "admin_random_guests")
async def admin_random_guests(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    with Database() as db:
        participants = db.get_all_participants()
        available_count = len([p for p in participants if p.role == ParticipantRole.PENDING])
        current_guest_count = len([p for p in participants if p.role == ParticipantRole.GUEST])

    max_guest = get_max_guest()
    free_slots = max_guest - current_guest_count

    if free_slots <= 0:
        await send_callback_with_background(callback, 
            f"❌ *Лимит гостей уже заполнен*\n\n"
            f"Гостей: {current_guest_count}/{max_guest}\n"
            "Увеличьте лимит в «Настройки вечеринок → Пороги и лимиты», чтобы добавить ещё",
            reply_markup=Keyboards.admin_back(),
            parse_mode="Markdown"
        )
        await callback.answer()
        return

    if available_count < 1:
        await send_callback_with_background(callback, 
            "❌ *Нет кандидатов для выбора в гости*\n\n"
            "Кандидаты - это участники, которые уже написали боту, но ещё не выбрали роль.",
            reply_markup=Keyboards.admin_back(),
            parse_mode="Markdown"
        )
        await callback.answer()
        return

    text = (
        "🎲 *РАНДОМАЙЗЕР ГОСТЕЙ SCM PARTY* 🎲\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"👤 Кандидатов: {available_count}\n"
        f"🎟 Свободно мест для гостей: {free_slots}/{max_guest}\n\n"
        "Сколько гостей выбрать?\n"
        "_Сначала покажу превью - сможете отменить, прежде чем гости будут назначены и уведомлены._"
    )
    await send_callback_with_background(
        callback, text,
        reply_markup=Keyboards.admin_guest_roll_count(free_slots, available_count),
        parse_mode="Markdown"
    )
    await callback.answer()

async def edit_text_or_caption(bot, chat_id: int, message_id: int, text: str, reply_markup=None, parse_mode="Markdown"):
    """Правит и обычные текстовые сообщения, и сообщения-фото с подписью (когда включён фон admin-панели) -
    edit_message_text падает на фото-сообщениях, поэтому при неудаче пробуем edit_message_caption."""
    try:
        await bot.edit_message_text(text, chat_id=chat_id, message_id=message_id, parse_mode=parse_mode, reply_markup=reply_markup)
    except Exception:
        await bot.edit_message_caption(chat_id=chat_id, message_id=message_id, caption=text, parse_mode=parse_mode, reply_markup=reply_markup)

async def show_guest_roll_preview(bot, chat_id: int, message_id: int, state: FSMContext, count: int):
    """Показывает превью случайно выбранных гостей (никого ещё не назначает).
    Сохраняет ID выбранных кандидатов в FSM, чтобы кнопка "Подтвердить" знала, с кем работать."""
    with Database() as db:
        participants = db.get_all_participants()
        available = [p for p in participants if p.role == ParticipantRole.PENDING and p.is_guest]
        current_guest_count = len([p for p in participants if p.role == ParticipantRole.GUEST])

    max_guest = get_max_guest()
    free_slots = max_guest - current_guest_count

    if free_slots <= 0 or not available:
        try:
            await edit_text_or_caption(
                bot, chat_id, message_id,
                "❌ *Мест не осталось или кандидаты закончились*\n\nПопробуйте открыть рандомайзер заново.",
                reply_markup=Keyboards.admin_back()
            )
        except Exception:
            pass
        await state.clear()
        return

    pick_count = min(count, free_slots, len(available))
    guests = random.sample(available, pick_count)

    await state.update_data(guest_roll_ids=[g.user_id for g in guests], guest_roll_count=count)

    text = "🎲 *ПРЕВЬЮ ВЫБОРА ГОСТЕЙ* 🎲\n"
    text += "━━━━━━━━━━━━━━━━━━━━━━\n\n"
    text += f"Случайно выбрано ({pick_count} из {count} запрошенных):\n\n"
    for i, guest in enumerate(guests, 1):
        text += f"{i}. {sanitize_text(guest.name)}"
        if guest.username:
            text += f" (@{sanitize_text(guest.username)})"
        text += "\n"
    text += "\n━━━━━━━━━━━━━━━━━━━━━━\n"
    text += "Устраивает список? Подтвердите или отмените."

    try:
        await edit_text_or_caption(bot, chat_id, message_id, text, reply_markup=Keyboards.admin_guest_roll_preview())
    except Exception as e:
        logger.warning(f"Не удалось показать превью рандомайзера: {e}")

@router.callback_query(F.data.startswith("admin_guest_roll_pick_"))
async def admin_guest_roll_pick(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    count = int(callback.data[len("admin_guest_roll_pick_"):])
    await show_guest_roll_preview(callback.bot, callback.message.chat.id, callback.message.message_id, state, count)
    await callback.answer()

@router.callback_query(F.data == "admin_guest_roll_custom")
async def admin_guest_roll_custom(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    await send_callback_with_background(
        callback,
        "✏️ *Введите, сколько гостей выбрать* (число)",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="admin_guests")]]
        ),
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_guest_random_count)
    await callback.answer()

@router.message(AdminStates.waiting_guest_random_count)
async def process_guest_roll_custom_count(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    try:
        count = int(message.text.strip())
        if count < 1:
            raise ValueError
    except ValueError:
        await message.answer("❌ Введите целое положительное число")
        return

    await state.clear()
    sent = await message.answer("🎲 Кручу рандомайзер...")
    await state.update_data(guest_roll_ids=[], guest_roll_count=count)
    await show_guest_roll_preview(message.bot, sent.chat.id, sent.message_id, state, count)

# "🔄 Перебросить" (admin_guest_roll_reroll) удалена намеренно - см. комментарий
# у Keyboards.admin_guest_roll_preview() в keyboards.py.

@router.callback_query(F.data == "admin_guest_roll_confirm")
async def admin_guest_roll_confirm(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    data = await state.get_data()
    guest_ids = data.get('guest_roll_ids', [])
    await state.clear()

    if not guest_ids:
        await callback.answer("❌ Превью устарело, запустите рандомайзер заново", show_alert=True)
        return

    confirmed = []
    with Database() as db:
        max_guest = get_max_guest()
        for user_id in guest_ids:
            current_guest_count = len(db.get_participants_by_role(ParticipantRole.GUEST))
            if current_guest_count >= max_guest:
                break  # места закончились, если что-то изменилось параллельно, пока показывалось превью
            participant = db.get_participant(user_id)
            if not participant or participant.role != ParticipantRole.PENDING:
                continue  # человек уже занят другой ролью с момента превью - пропускаем
            try:
                participant = db.assign_primary_guest(user_id)
            except ValueError:
                continue
            # Забираем нужные поля СЕЙЧАС, пока сессия открыта, а не сам ORM-объект -
            # БАГ, который это чинит: каждый db.update_participant() внутри цикла делает
            # свой commit(), а commit() (expire_on_commit по умолчанию) "протухает" ВСЕ
            # объекты в сессии, не только текущий - у всех, кроме последнего выбранного
            # гостя, объект оставался протухшим, и обращение к его полям НИЖЕ, уже после
            # закрытия "with Database()", падало с DetachedInstanceError при выборе 2+
            # гостей за один прогон рандомайзера.
            confirmed.append({
                'user_id': participant.user_id,
                'name': participant.name,
                'username': participant.username,
            })

    text = "🎲 *РАНДОМАЙЗЕР ГОСТЕЙ SCM PARTY* 🎲\n"
    text += "━━━━━━━━━━━━━━━━━━━━━━\n\n"

    if not confirmed:
        text += "❌ Никого назначить не удалось (кандидаты стали недоступны или места закончились)"
    else:
        text += "🎉 *Гости назначены и уведомлены!*\n\n"
        for i, guest in enumerate(confirmed, 1):
            text += f"{i}. {sanitize_text(guest['name'])}"
            if guest['username']:
                text += f" (@{sanitize_text(guest['username'])})"
            text += "\n"
        text += "\n━━━━━━━━━━━━━━━━━━━━━━\n"
        text += "🎊 *Добро пожаловать на SCM Party!*"

        for guest in confirmed:
            try:
                await callback.bot.send_message(
                    resolve_chat_id(guest['user_id']),
                    f"🎉 *ПОЗДРАВЛЯЕМ!*\n\n"
                    f"Вы стали гостем SCM Party! 🎲\n"
                    f"📅 {get_party_date()}\n\n"
                    f"🔥 Ждем вас на вечеринке!",
                    parse_mode="Markdown"
                )
            except Exception as e:
                logger.warning(f"Не удалось уведомить гостя {guest['user_id']}: {e}")

    await send_callback_with_background(callback, text, reply_markup=Keyboards.admin_back(), parse_mode="Markdown")
    await callback.answer()

    if confirmed:
        await update_party_slots_message(callback.bot)

# ===== АДМИН: НАСТРОЙКИ =====

@router.callback_query(F.data == "admin_settings_full")
async def admin_full_settings(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    with Database() as db:
        participants = db.get_all_participants()
        total_revenue = get_active_collection_stat(db, 'total_revenue')
        guest_count = len([p for p in participants if p.role == ParticipantRole.GUEST])
        donat_count = len([p for p in participants if p.role == ParticipantRole.DONAT])
        ruby_count = len([p for p in participants if p.role == ParticipantRole.RUBY])

    party_count = get_party_count()
    min_tickets = get_min_tickets_effective()
    min_ruby = get_min_ruby_effective()

    text = (
        "⚙️ *ПОЛНЫЕ НАСТРОЙКИ SCM PARTY* ⚙️\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "📊 *Настройки вечеринок:*\n"
        f"🕺 Количество вечеринок: {party_count}\n"
        f"🎫 Мин. билетов: {min_tickets}\n"
        f"💎 Мин. рубинов: {min_ruby}\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "💰 *Настройки оплаты:*\n"
        f"💳 Способ: {get_active_payment_info()['method_name']}\n"
        f"📝 Реквизиты: {get_active_payment_info()['details']}\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "👥 *Статистика:*\n"
        f"👤 Участников: {len(participants)}\n"
        f"💰 Донатеров: {donat_count}\n"
        f"💎 Спонсоров: {ruby_count}\n"
        f"🎲 Гостей: {guest_count}\n"
        f"💵 Собрано: {total_revenue}₽"
    )

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📊 Настроить пороги", callback_data="admin_edit_thresholds")],
            [InlineKeyboardButton(text="💰 Настройка оплаты", callback_data="admin_edit_payment")],
            [InlineKeyboardButton(text="📦 Докупить пакеты", callback_data="admin_topup_start")],
            [InlineKeyboardButton(text="🔙 Назад", callback_data="admin_manage_scm")]
        ]
    )

    await send_callback_with_background(callback, text, reply_markup=keyboard, parse_mode="Markdown")
    await callback.answer()

@router.callback_query(F.data == "admin_set_party_count")
async def admin_set_party_count(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    current_count = get_party_count()

    await send_callback_with_background(
        callback,
        f"🕺 *КОЛИЧЕСТВО ВЕЧЕРИНОК*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📊 *Текущее значение:* {current_count}\n\n"
        "Это просто счётчик - сколько вечеринок (сборов/игр) уже было. "
        "Ни на билеты, ни на рубины, ни на лимиты мест это никак не влияет - "
        "они настраиваются отдельно и независимо.\n\n"
        "Выберите действие:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="➕ Повысить", callback_data="admin_party_delta_up"),
             InlineKeyboardButton(text="➖ Понизить", callback_data="admin_party_delta_down")],
            [InlineKeyboardButton(text="✏️ Задать точное число", callback_data="admin_set_party_count_exact")],
            [InlineKeyboardButton(text="🔙 Назад", callback_data="admin_edit_thresholds")]
        ]),
        parse_mode="Markdown"
    )
    await callback.answer()

@router.callback_query(F.data == "admin_set_party_count_exact")
async def admin_set_party_count_exact(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    current_count = get_party_count()
    await send_callback_with_background(
        callback,
        f"✏️ *КОЛИЧЕСТВО ВЕЧЕРИНОК*\n\n"
        f"Текущее значение: *{current_count}*\n\n"
        "Введите новое количество вечеринок:",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="admin_edit_thresholds")]]
        ),
        parse_mode="Markdown"
    )
    await state.update_data(party_count_delta_direction=None)
    await state.set_state(AdminStates.waiting_set_party_count)
    await callback.answer()

async def admin_party_delta_start(callback: CallbackQuery, state: FSMContext, direction: str):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    current_count = get_party_count()
    verb = "прибавить" if direction == 'up' else "убавить"
    await send_callback_with_background(
        callback,
        f"{'➕' if direction == 'up' else '➖'} *КОЛИЧЕСТВО ВЕЧЕРИНОК*\n\n"
        f"Текущее значение: *{current_count}*\n\n"
        f"На сколько {verb}? Введите число:",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="admin_edit_thresholds")]]
        ),
        parse_mode="Markdown"
    )
    await state.update_data(party_count_delta_direction=direction)
    await state.set_state(AdminStates.waiting_set_party_count)
    await callback.answer()

@router.callback_query(F.data == "admin_party_delta_up")
async def admin_party_delta_up(callback: CallbackQuery, state: FSMContext):
    await admin_party_delta_start(callback, state, 'up')

@router.callback_query(F.data == "admin_party_delta_down")
async def admin_party_delta_down(callback: CallbackQuery, state: FSMContext):
    await admin_party_delta_start(callback, state, 'down')

@router.message(AdminStates.waiting_set_party_count)
async def process_set_party_count(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещен")
        return

    data = await state.get_data()
    direction = data.get('party_count_delta_direction')

    try:
        n = int(message.text.strip())
    except ValueError:
        await message.answer("❌ Введите корректное число!")
        return

    if direction:
        if n <= 0:
            await message.answer("❌ Введите положительное целое число (например 5):")
            return
        current = get_party_count()
        count = current + n if direction == 'up' else max(0, current - n)
        note = f" ({'+' if direction == 'up' else '-'}{n} от {current})"
    else:
        if n < 1 or n > 1000000:
            await message.answer("❌ Введите число от 1 до 1000000")
            return
        count = n
        note = ""

    with Database() as db:
        db.set_setting('party_count', str(count))

    await message.answer(
        f"✅ *Количество вечеринок обновлено!*\n\n"
        f"🎟 Новое значение: {count}{note}",
        parse_mode="Markdown"
    )
    await state.clear()
    await show_admin_panel(message)

# Настройки, которые можно редактировать по отдельности через общий числовой редактор ниже.
# key - имя в Settings, label - подпись, allow_auto - можно ли сбросить на авто/дефолт (ввести "0" или "авто")
NUMERIC_SETTINGS = {
    'min_tickets': {
        'key': 'min_tickets_override',
        'label': '🎫 Мин. билетов (донатеры)',
        'get': get_min_tickets_effective,
        'allow_auto': True,
        'auto_hint': 'значение по умолчанию (3)'
    },
    'min_ruby': {
        'key': 'min_ruby_override',
        'label': '💎 Мин. рубинов (спонсоры)',
        'get': get_min_ruby_effective,
        'allow_auto': True,
        'auto_hint': 'значение по умолчанию (200)'
    },
    'max_donat': {
        'key': 'max_donat',
        'label': '👥 Лимит мест: донатеры',
        'get': get_max_donat,
        'allow_auto': True,
        'auto_hint': f'значение из .env ({config.MAX_DONAT})'
    },
    'max_ruby': {
        'key': 'max_ruby',
        'label': '💎 Лимит мест: спонсоры',
        'get': get_max_ruby,
        'allow_auto': True,
        'auto_hint': f'значение из .env ({config.MAX_RUBY})'
    },
    'max_guest': {
        'key': 'max_guest',
        'label': '🎲 Лимит мест: гости',
        'get': get_max_guest,
        'allow_auto': True,
        'auto_hint': f'значение из .env ({config.MAX_GUEST})'
    },
    'max_tickets': {
        'key': 'max_tickets',
        'label': '🎫 Билетов всего (донатеры)',
        'get': get_max_tickets,
        'allow_auto': True,
        'auto_hint': 'столько же, сколько мест донатерам'
    },
    'price_per_ticket': {
        # БАГ/ЗАДАЧА, которую это чинит: цену билета для дилеров раньше можно
        # было поменять только внутри длинного мастера запуска НОВОГО сбора
        # (waiting_auto_price_per_ticket) - если админ по ошибке уже поставил
        # неверную цену (например, 1₽ или 3₽ вместо 120₽) в текущем сборе,
        # поправить её отдельно было негде, кроме как перезапускать весь
        # мастер заново. Теперь это обычный порог, как остальные - можно
        # поправить в любой момент прямо здесь.
        'key': 'price_per_ticket',
        'label': '💵 Цена билета, ₽ (донатеры)',
        'get': get_price_per_ticket,
        'allow_auto': True,
        'auto_hint': f'значение из .env ({config.PRICE_PER_TICKET}₽)'
    },
}

def _threshold_slot_from_callback(data: str, prefix: str) -> tuple:
    """New buttons carry :slot; older unscoped callbacks are slot 1 only."""
    fragment = (data or "")[len(prefix):]
    if ":" not in fragment:
        return fragment, 1
    code, slot_raw = fragment.rsplit(":", 1)
    return code, int(slot_raw) if slot_raw in ("1", "2") else 0


def _threshold_slot_allowed(user_id: int, slot: int) -> bool:
    return is_admin(user_id) and (slot == 1 or (slot == 2 and is_super_admin(user_id)))


def get_threshold_value(code: str, slot: int) -> int:
    if slot == 1:
        return NUMERIC_SETTINGS[code]["get"]()
    with Database() as db:
        return db.get_collection_two_thresholds()[code]


def get_threshold_default_two(code: str) -> int:
    defaults = {
        "min_tickets": 3, "min_ruby": 200,
        "max_donat": max(0, int(config.MAX_DONAT)),
        "max_ruby": max(0, int(config.MAX_RUBY)),
        "max_guest": max(0, int(config.MAX_GUEST)),
        "max_tickets": max(0, int(config.MAX_DONAT)),
        "price_per_ticket": max(1, int(config.PRICE_PER_TICKET)),
    }
    return defaults[code]


def build_thresholds_menu_text(slot: int = 1) -> str:
    if slot not in (1, 2):
        raise ValueError("Выберите сбор №1 или №2")
    values = ({code: cfg["get"]() for code, cfg in NUMERIC_SETTINGS.items()}
              if slot == 1 else None)
    if slot == 2:
        with Database() as db:
            values = db.get_collection_two_thresholds()
    text = (
        f"📊 *ПОРОГИ И ЛИМИТЫ — СБОР №{slot}*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "🎫 и 💎 задаются *независимо друг от друга* — отдельно "
        "билеты для донатеров и рубины для спонсоров.\n\n"
        "👥/💎/🎲 — максимум мест в списках.\n\n"
        "⚙️ *Текущие значения:*\n"
    )
    for code, cfg in NUMERIC_SETTINGS.items():
        text += f"{cfg['label']}: *{values[code]}*\n"
    text += "\n👇 Выберите, что изменить:"
    return text


async def render_thresholds_slot_picker(message: Message, real_user_id: int):
    temp_data.setdefault(real_user_id, {})["threshold_collection_slot"] = None
    temp_data[real_user_id]["admin_back_target"] = "scm_settings"
    sent = await message.answer(
        "📊 *НАСТРОЙКА ПОРОГОВ*\n\nВыберите сбор. "
        "Значения первого и второго сборов независимы.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🟢 Сбор №1 — основной", callback_data="threshold_slot:1")],
            [InlineKeyboardButton(text="🔵 Сбор №2 — дополнительный", callback_data="threshold_slot:2")],
        ]),
        parse_mode="Markdown",
    )
    await clear_previous_tab_after(message, real_user_id, sent.message_id)


@router.callback_query(F.data.startswith("threshold_slot:"))
async def handle_thresholds_slot_choice(callback: CallbackQuery, state: FSMContext):
    if callback.message.chat.type != "private":
        await callback.answer("Откройте личный чат с ботом.", show_alert=True)
        return
    slot_raw = callback.data[len("threshold_slot:"):]
    if slot_raw not in ("1", "2") or not _threshold_slot_allowed(callback.from_user.id, int(slot_raw)):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    slot = int(slot_raw)
    if slot == 2:
        with Database() as db:
            second = db.get_collection_slot(2)
        if second is None:
            await callback.answer("Сначала привяжите топик сбора №2.", show_alert=True)
            return
    await state.clear()
    await render_thresholds_menu_reply(callback.message, callback.from_user.id, slot)
    await callback.answer()


async def render_thresholds_menu_reply(message: Message, real_user_id: int, slot: int = 1):
    if not _threshold_slot_allowed(real_user_id, slot):
        raise ValueError("Нет прав на пороги выбранного сбора")
    temp_data.setdefault(real_user_id, {})["threshold_collection_slot"] = slot
    temp_data[real_user_id]["admin_back_target"] = "threshold_picker"
    text = build_thresholds_menu_text(slot)
    rows = [[KeyboardButton(text=cfg["label"])] for cfg in NUMERIC_SETTINGS.values()]
    if slot == 1:
        rows.append([KeyboardButton(text="🕺 Изменить количество вечеринок")])
    rows.append([KeyboardButton(text="🔙 Назад")])
    keyboard = ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True,
                                   input_field_placeholder=f"Пороги сбора №{slot}...")
    sent = await message.answer(text, reply_markup=keyboard, parse_mode="Markdown")
    await clear_previous_tab_after(message, real_user_id, sent.message_id)


@router.message(F.text.in_({cfg["label"] for cfg in NUMERIC_SETTINGS.values()}))
async def handle_numeric_setting_reply_btn(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    slot = temp_data.get(message.from_user.id, {}).get("threshold_collection_slot")
    if slot not in (1, 2) or not _threshold_slot_allowed(message.from_user.id, slot):
        await message.answer("Сначала выберите сбор в разделе «📊 Настроить пороги».")
        return
    code = next((c for c, cfg in NUMERIC_SETTINGS.items() if cfg["label"] == message.text), None)
    if not code:
        return
    placeholder = await send_message_with_background(message, "⏳", parse_mode=None)
    fake_callback = _FakeCallbackFromMessage(message, placeholder)
    await admin_edit_numeric_setting(fake_callback, state, code=code, slot=slot)


@router.message(F.text == "🕺 Изменить количество вечеринок")
async def handle_admin_set_party_count_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    if temp_data.get(message.from_user.id, {}).get("threshold_collection_slot") != 1:
        await message.answer("Счётчик вечеринок доступен только для сбора №1.")
        return
    await _admin_open_via_message(message, admin_set_party_count)


@router.callback_query(F.data.startswith("admin_edit_thresholds"))
async def admin_edit_thresholds(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    # Old unsuffixed callbacks are always scoped to collection 1.
    suffix = callback.data[len("admin_edit_thresholds"):]
    if suffix not in ("", ":1", ":2"):
        await callback.answer("Некорректный номер сбора", show_alert=True)
        return
    slot = int(suffix[1:]) if suffix else 1
    if not _threshold_slot_allowed(callback.from_user.id, slot):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await state.clear()
    await render_thresholds_menu_reply(callback.message, callback.from_user.id, slot)
    await callback.answer()


PLACES_CODES = ('max_donat', 'max_ruby', 'max_guest', 'max_tickets')


def _numeric_button(code: str, slot: int, action: str) -> str:
    return f"{action}{code}:{slot}"


def _threshold_back_callback(slot: int) -> str:
    return f"admin_edit_thresholds:{slot}"


async def _threshold_after_update(bot, code: str, slot: int,
                                  old_value: int, new_value: int):
    if code in PLACES_CODES and slot == 1:
        await update_party_slots_message(bot)
        await maybe_trigger_auto_randomizer(bot)
    if code in PLACES_CODES and slot == 2:
        await maybe_trigger_collection_two_randomizer(bot)
    if code == "price_per_ticket" and new_value != old_value:
        if slot == 1:
            chat_id, topic_id = get_welcome_chat_id(), get_welcome_topic_id()
        else:
            chat_id, topic_id = get_collection_two_topic()
            with Database() as db:
                second = db.get_collection_slot(2)
            if second is None or second.status != "open":
                return
        if chat_id:
            try:
                await bot.send_message(
                    chat_id,
                    f"💵 *Цена билета сбора №{slot} обновлена*\n\n"
                    f"Было: {old_value}₽ → Стало: *{new_value}₽*",
                    message_thread_id=topic_id,
                    parse_mode="Markdown",
                )
            except Exception as exc:
                logger.warning("Не удалось опубликовать изменение цены сбора №%s: %s", slot, exc)


@router.callback_query(F.data.startswith("admin_edit_num_") &
                       ~F.data.startswith("admin_edit_num_exact_") &
                       ~F.data.startswith("admin_edit_num_auto_"))
async def admin_edit_numeric_setting(callback: CallbackQuery, state: FSMContext,
                                     code: str = None, slot: int = None):
    if code is None:
        code, slot = _threshold_slot_from_callback(callback.data, "admin_edit_num_")
    elif slot is None:
        slot = 1
    if (code not in NUMERIC_SETTINGS or not _threshold_slot_allowed(callback.from_user.id, slot)
            or (slot == 2 and callback.message.chat.type != "private")):
        await callback.answer("⛔ Неверная настройка или нет прав доступа", show_alert=True)
        return
    cfg = NUMERIC_SETTINGS[code]
    current = get_threshold_value(code, slot)
    back = _threshold_back_callback(slot)
    if code in PLACES_CODES:
        rows = [
            [InlineKeyboardButton(text="➕ Повысить места",
                                  callback_data=_numeric_button(code, slot, "admin_delta_up_")),
             InlineKeyboardButton(text="➖ Понизить места",
                                  callback_data=_numeric_button(code, slot, "admin_delta_down_"))],
            [InlineKeyboardButton(text="✏️ Задать точное число",
                                  callback_data=_numeric_button(code, slot, "admin_edit_num_exact_"))],
        ]
        if cfg["allow_auto"]:
            rows.append([InlineKeyboardButton(
                text="♻️ Сбросить на авто",
                callback_data=_numeric_button(code, slot, "admin_edit_num_auto_"))])
        rows.append([InlineKeyboardButton(text="🔙 Назад", callback_data=back)])
        await send_callback_with_background(
            callback,
            f"✏️ *Сбор №{slot} — {cfg['label']}*\n\n"
            f"Текущее значение: *{current}*\n\nВыберите действие:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
            parse_mode="Markdown",
        )
        await callback.answer()
        return

    auto_line = ("\n♻️ Введите 0 или авто, чтобы вернуть значение по умолчанию."
                 if cfg["allow_auto"] else "")
    await send_callback_with_background(
        callback,
        f"✏️ *Сбор №{slot} — {cfg['label']}*\n\n"
        f"Текущее значение: *{current}*\n\n"
        f"Введите новое целое число{auto_line}",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отмена", callback_data=back)]]),
        parse_mode="Markdown",
    )
    await state.update_data(edit_numeric_code=code, edit_numeric_slot=slot,
                            edit_delta_direction=None)
    await state.set_state(AdminStates.waiting_set_thresholds)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_edit_num_exact_"))
async def admin_edit_num_exact(callback: CallbackQuery, state: FSMContext):
    code, slot = _threshold_slot_from_callback(callback.data, "admin_edit_num_exact_")
    if (code not in NUMERIC_SETTINGS or not _threshold_slot_allowed(callback.from_user.id, slot)
            or (slot == 2 and callback.message.chat.type != "private")):
        await callback.answer("⛔ Неверная настройка или нет прав доступа", show_alert=True)
        return
    cfg = NUMERIC_SETTINGS[code]
    current = get_threshold_value(code, slot)
    auto_line = ("\n♻️ Введите 0 или авто, чтобы вернуть значение по умолчанию."
                 if cfg["allow_auto"] else "")
    await send_callback_with_background(
        callback,
        f"✏️ *Сбор №{slot} — {cfg['label']}*\n\nТекущее значение: *{current}*\n\n"
        f"Введите новое целое число{auto_line}",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отмена", callback_data=_threshold_back_callback(slot))]]),
        parse_mode="Markdown",
    )
    await state.update_data(edit_numeric_code=code, edit_numeric_slot=slot,
                            edit_delta_direction=None)
    await state.set_state(AdminStates.waiting_set_thresholds)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_edit_num_auto_"))
async def admin_edit_num_auto(callback: CallbackQuery, state: FSMContext):
    code, slot = _threshold_slot_from_callback(callback.data, "admin_edit_num_auto_")
    if (code not in NUMERIC_SETTINGS or not _threshold_slot_allowed(callback.from_user.id, slot)
            or (slot == 2 and callback.message.chat.type != "private")):
        await callback.answer("⛔ Неверная настройка или нет прав доступа", show_alert=True)
        return
    cfg = NUMERIC_SETTINGS[code]
    if not cfg["allow_auto"]:
        await callback.answer("Сброс не предусмотрен", show_alert=True)
        return
    old = get_threshold_value(code, slot)
    try:
        with Database() as db:
            if slot == 1:
                db.set_setting(cfg["key"], "")
            else:
                db.update_collection_two_threshold(code, get_threshold_default_two(code))
        current = get_threshold_value(code, slot)
    except ValueError as exc:
        await callback.answer(str(exc)[:180], show_alert=True)
        return
    await state.clear()
    await callback.answer(f"✅ Сбор №{slot}: {current} (авто)", show_alert=True)
    await render_thresholds_menu_reply(callback.message, callback.from_user.id, slot)
    await _threshold_after_update(callback.bot, code, slot, old, current)


async def admin_delta_start(callback: CallbackQuery, state: FSMContext, direction: str):
    code, slot = _threshold_slot_from_callback(callback.data, f"admin_delta_{direction}_")
    if (code not in PLACES_CODES or not _threshold_slot_allowed(callback.from_user.id, slot)
            or (slot == 2 and callback.message.chat.type != "private")):
        await callback.answer("⛔ Неверная настройка или нет прав доступа", show_alert=True)
        return
    cfg = NUMERIC_SETTINGS[code]
    current = get_threshold_value(code, slot)
    verb = "прибавить" if direction == "up" else "убавить"
    await send_callback_with_background(
        callback,
        f"{'➕' if direction == 'up' else '➖'} *Сбор №{slot} — {cfg['label']}*\n\n"
        f"Текущее значение: *{current}*\n\nНа сколько мест {verb}? Введите число:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отмена",
                                  callback_data=_threshold_back_callback(slot))]]),
        parse_mode="Markdown",
    )
    await state.update_data(edit_numeric_code=code, edit_numeric_slot=slot,
                            edit_delta_direction=direction)
    await state.set_state(AdminStates.waiting_set_thresholds)
    await callback.answer()


@router.callback_query(F.data.startswith("admin_delta_up_"))
async def admin_delta_up(callback: CallbackQuery, state: FSMContext):
    await admin_delta_start(callback, state, direction="up")


@router.callback_query(F.data.startswith("admin_delta_down_"))
async def admin_delta_down(callback: CallbackQuery, state: FSMContext):
    await admin_delta_start(callback, state, direction="down")


@router.message(AdminStates.waiting_set_thresholds)
async def process_numeric_setting(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещен")
        return
    data = await state.get_data()
    code = data.get("edit_numeric_code")
    slot = data.get("edit_numeric_slot", 1)
    if code not in NUMERIC_SETTINGS or not _threshold_slot_allowed(message.from_user.id, slot):
        await state.clear()
        await message.answer("❌ Выберите сбор и порог заново")
        return
    if slot == 2 and message.chat.type != "private":
        await state.clear()
        await message.answer("⛔ Настройки сбора №2 доступны только в личном чате.")
        return
    if message.text in KNOWN_MENU_BUTTON_TEXTS:
        await state.clear()
        await render_thresholds_menu_reply(message, message.from_user.id, slot)
        return

    cfg = NUMERIC_SETTINGS[code]
    old_value = get_threshold_value(code, slot)
    raw = (message.text or "").strip().lower()
    direction = data.get("edit_delta_direction")
    if direction in ("up", "down"):
        try:
            delta = int(raw)
            if not 0 < delta <= 1000000:
                raise ValueError
        except ValueError:
            await message.answer("❌ Введите положительное целое число (например 5):")
            return
        new_value = (old_value + delta if direction == "up"
                     else max(0, old_value - delta))
        note = f" ({'+' if direction == 'up' else '-'}{delta} от {old_value})"
    else:
        if cfg["allow_auto"] and raw in ("0", "авто", "auto"):
            new_value = get_threshold_default_two(code) if slot == 2 else None
            note = " (значение по умолчанию)"
        else:
            try:
                new_value = int(raw)
                if not 1 <= new_value <= 1000000:
                    raise ValueError
            except ValueError:
                await message.answer("❌ Введите целое число от 1 до 1000000 (или 0/авто)")
                return
            note = ""
    try:
        with Database() as db:
            if slot == 2:
                db.update_collection_two_threshold(code, new_value)
            else:
                db.set_setting(cfg["key"], "" if new_value is None else str(new_value))
        actual_value = get_threshold_value(code, slot)
    except ValueError as exc:
        await message.answer(f"❌ {str(exc)[:300]}\nВведите другое значение или нажмите Назад.")
        return

    await state.clear()
    await message.answer(
        f"✅ *Сбор №{slot}: {cfg['label']} обновлён!*\n\n"
        f"Новое значение: *{actual_value}*{note}",
        parse_mode="Markdown",
    )
    await render_thresholds_menu_reply(message, message.from_user.id, slot)
    await _threshold_after_update(message.bot, code, slot, old_value, actual_value)


async def render_payment_slot_picker(message: Message, real_user_id: int):
    temp_data.setdefault(real_user_id, {})["admin_back_target"] = "scm_settings"
    temp_data[real_user_id]["payment_collection_slot"] = None
    sent = await message.answer(
        "💰 *НАСТРОЙКА ОПЛАТЫ*\n\nВыберите сбор. "
        "Реквизиты сборов №1 и №2 сохраняются независимо.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🟢 Сбор №1 — основной", callback_data="payment_slot:1")],
            [InlineKeyboardButton(text="🔵 Сбор №2 — дополнительный", callback_data="payment_slot:2")],
        ]),
        parse_mode="Markdown",
    )
    await clear_previous_tab_after(message, real_user_id, sent.message_id)


@router.callback_query(F.data.startswith("payment_slot:"))
async def handle_payment_slot_choice(callback: CallbackQuery, state: FSMContext):
    if callback.message.chat.type != "private":
        await callback.answer("Откройте личный чат с ботом.", show_alert=True)
        return
    raw = callback.data.partition(":")[2]
    if raw not in ("1", "2"):
        await callback.answer("Неизвестный сбор.", show_alert=True)
        return
    slot = int(raw)
    if not _threshold_slot_allowed(callback.from_user.id, slot):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    if slot == 2:
        with Database() as db:
            second = db.get_collection_slot(2)
        if second is None or second.status not in ("draft", "open"):
            await callback.answer("Для настройки оплаты №2 подготовьте или откройте второй сбор.", show_alert=True)
            return
    await state.clear()
    await render_payment_edit_menu_reply(callback.message, callback.from_user.id, slot)
    await callback.answer()


def build_payment_edit_text(slot: int = 1) -> str:
    if slot == 1:
        info = get_active_payment_info()
        return (
            "💰 *НАСТРОЙКА ОПЛАТЫ — СБОР №1*\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"💳 *Текущий активный способ:* {info['method_name']}\n"
            f"📝 *Реквизиты:* {info['details']}\n\n"
            "Выберите способ оплаты, который хотите настроить/активировать:"
        )
    if slot == 2:
        with Database() as db:
            info = db.get_collection_two_payment()
        return (
            "💰 НАСТРОЙКА ОПЛАТЫ — СБОР №2\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"💳 Текущий способ: {info['method_name']}\n"
            f"📝 Реквизиты: {info['details'] or 'не указаны'}\n\n"
            "Выберите способ оплаты, который хотите настроить/активировать:"
        )
    raise ValueError("Неизвестный сбор")


async def render_payment_edit_menu_reply(message: Message, real_user_id: int, slot: int = 1):
    if not _threshold_slot_allowed(real_user_id, slot):
        raise ValueError("Недостаточно прав для настроек выбранного сбора")
    temp_data.setdefault(real_user_id, {})["admin_back_target"] = "payment_picker"
    temp_data[real_user_id]["payment_collection_slot"] = slot
    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="💳 СБП")],
            [KeyboardButton(text="🏢 Самозанятый")],
            [KeyboardButton(text="🏛 ИП")],
            [KeyboardButton(text="🔙 Назад")],
        ],
        resize_keyboard=True,
        input_field_placeholder=f"Оплата сбора №{slot}...",
    )
    sent = await message.answer(
        build_payment_edit_text(slot),
        reply_markup=keyboard,
        parse_mode="Markdown" if slot == 1 else None,
    )
    await clear_previous_tab_after(message, real_user_id, sent.message_id)


@router.callback_query(F.data.startswith("admin_edit_payment"))
async def admin_edit_payment(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    suffix = (callback.data or "")[len("admin_edit_payment"):]
    if suffix not in ("", ":1", ":2"):
        await callback.answer("Некорректный номер сбора", show_alert=True)
        return
    slot = int(suffix[1:]) if suffix else 1
    if (not _threshold_slot_allowed(callback.from_user.id, slot)
            or (slot == 2 and callback.message.chat.type != "private")):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await render_payment_edit_menu_reply(callback.message, callback.from_user.id, slot)
    await callback.answer()


@router.message(F.text.in_({"💳 СБП", "🏢 Самозанятый", "🏛 ИП"}))
async def handle_payment_method_reply_btn(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    slot = temp_data.get(message.from_user.id, {}).get("payment_collection_slot")
    if slot not in (1, 2) or not _threshold_slot_allowed(message.from_user.id, slot):
        await message.answer("Сначала выберите сбор в разделе «💰 Настройка оплаты».")
        return
    if slot == 2 and message.chat.type != "private":
        await message.answer("⛔ Настройки второго сбора доступны только в личном чате.")
        return
    method_by_label = {"💳 СБП": "sbp", "🏢 Самозанятый": "self_employed", "🏛 ИП": "ip"}
    method = method_by_label.get(message.text)
    if not method:
        return
    placeholder = await send_message_with_background(message, "⏳", parse_mode=None)
    fake_callback = _FakeCallbackFromMessage(message, placeholder)
    await payment_method_select(fake_callback, state, method=method, slot=slot)


@router.callback_query(F.data.startswith("payment_method_"))
async def payment_method_select(callback: CallbackQuery, state: FSMContext,
                                method: str = None, slot: int = None):
    if method is None:
        raw = (callback.data or "")[len("payment_method_"):]
        if ":" in raw:
            method, slot_raw = raw.rsplit(":", 1)
            slot = int(slot_raw) if slot_raw in ("1", "2") else 0
        else:
            method, slot = raw, 1
    if slot is None:
        slot = 1
    if (method not in ("sbp", "self_employed", "ip")
            or not _threshold_slot_allowed(callback.from_user.id, slot)
            or (slot == 2 and callback.message.chat.type != "private")):
        await callback.answer("⛔ Неверный способ оплаты или нет прав", show_alert=True)
        return
    method_name = config.PAYMENT_METHODS.get(method, method)
    if slot == 1:
        with Database() as db:
            details = db.get_setting(f"payment_details_{method}", "")
    else:
        with Database() as db:
            details = db.get_collection_two_payment()["details"]
    temp_data.setdefault(callback.from_user.id, {})["editing_payment_method"] = method
    temp_data[callback.from_user.id]["editing_payment_slot"] = slot
    display_details = sanitize_text(details) if slot == 1 else details
    if slot == 1:
        await safe_edit_text(
            callback.message,
            f"✏️ *Реквизиты сбора №1 для способа «{method_name}»*\n\n"
            f"Текущие: {display_details or 'не указаны'}\n\n"
            "Введите номер телефона для оплаты:",
            parse_mode="Markdown",
        )
    else:
        await safe_edit_text(
            callback.message,
            f"✏️ Реквизиты сбора №2 для способа «{method_name}»\n\n"
            f"Текущие: {display_details or 'не указаны'}\n\n"
            "Введите номер телефона для оплаты:",
            parse_mode=None,
        )
    await state.set_state(AdminStates.waiting_edit_payment)
    await callback.answer()


@router.message(AdminStates.waiting_edit_payment)
async def process_edit_payment(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещен")
        return
    admin_id = message.from_user.id
    slot = temp_data.get(admin_id, {}).get("editing_payment_slot", 1)
    if not _threshold_slot_allowed(admin_id, slot) or (slot == 2 and message.chat.type != "private"):
        await state.clear()
        await message.answer("⛔ Нет прав на выбранный сбор.")
        return
    if message.text in KNOWN_MENU_BUTTON_TEXTS:
        await state.clear()
        await render_payment_edit_menu_reply(message, admin_id, slot)
        return
    method = temp_data.get(admin_id, {}).get("editing_payment_method")
    if method not in ("sbp", "self_employed", "ip"):
        await state.clear()
        await message.answer("❌ Ошибка сессии. Начните заново.")
        return
    phone = (message.text or "").strip()
    if not 3 <= len(phone) <= 100:
        await message.answer("❌ Введите телефон от 3 до 100 символов")
        return
    temp_data[admin_id]["editing_payment_phone"] = phone
    await message.answer("Следующим сообщением введите банк:")
    await state.set_state(AdminStates.waiting_edit_payment_bank)


@router.message(AdminStates.waiting_edit_payment_bank)
async def process_edit_payment_bank(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещен")
        return
    admin_id = message.from_user.id
    slot = temp_data.get(admin_id, {}).get("editing_payment_slot", 1)
    if not _threshold_slot_allowed(admin_id, slot) or (slot == 2 and message.chat.type != "private"):
        await state.clear()
        await message.answer("⛔ Нет прав на выбранный сбор.")
        return
    if message.text in KNOWN_MENU_BUTTON_TEXTS:
        await state.clear()
        for key in ("editing_payment_method", "editing_payment_phone", "editing_payment_slot"):
            temp_data.get(admin_id, {}).pop(key, None)
        await render_payment_edit_menu_reply(message, admin_id, slot)
        return
    method = temp_data.get(admin_id, {}).get("editing_payment_method")
    phone = temp_data.get(admin_id, {}).get("editing_payment_phone")
    if method not in ("sbp", "self_employed", "ip") or not phone:
        await state.clear()
        await message.answer("❌ Ошибка сессии. Начните заново.")
        return
    bank = (message.text or "").strip()
    if not 1 <= len(bank) <= 300:
        await message.answer("❌ Укажите банк от 1 до 300 символов")
        return
    details = f"📱 {phone}\n🏦 {bank}"
    try:
        with Database() as db:
            if slot == 1:
                db.set_setting(f"payment_details_{method}", details)
                db.set_setting("payment_method", method)
            else:
                db.update_collection_two_payment(method, details)
    except ValueError as exc:
        await message.answer(f"❌ {exc}")
        return
    for key in ("editing_payment_method", "editing_payment_phone", "editing_payment_slot"):
        temp_data.get(admin_id, {}).pop(key, None)
    await state.clear()
    method_name = config.PAYMENT_METHODS.get(method, method)
    if slot == 1:
        await message.answer(
            f"✅ *Сбор №1: сохранено и активировано!*\n\n"
            f"💳 Способ: {method_name}\n"
            f"📝 Реквизиты:\n{sanitize_text(details)}", parse_mode="Markdown")
    else:
        await message.answer(
            f"✅ Сбор №2: сохранено и активировано!\n\n"
            f"💳 Способ: {method_name}\n📝 Реквизиты:\n{details}", parse_mode=None)
    await render_payment_edit_menu_reply(message, admin_id, slot)

# ===== АДМИН: СТАТИСТИКА =====

@router.callback_query(F.data == "admin_stats")
async def admin_show_stats(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    await show_stats(callback.message, real_user_id=callback.from_user.id)
    await callback.answer()

# ===== АДМИН: АНОНС =====

def build_default_announce_text() -> str:
    """Анонс, автособираемый из текущих настроек (учитывает ручные пороги/лимиты, если заданы)"""
    return (
        f"🔥 {config.PARTY_TITLE}\n"
        f"📅 {get_party_date()}\n\n"
        f"🎟 Вход от {get_min_tickets_effective()} билетов!\n"
        f"💰 {get_price_per_ticket()}₽ билет\n\n"
        f"💎 Спонсоры от {get_min_ruby_effective()} рубинов\n\n"
        f"👥 Максимум донатеров: {get_max_donat()}\n"
        f"💎 Максимум спонсоров: {get_max_ruby()}"
    )

def get_party_announce_text(db) -> str:
    """Текущий текст анонса: сохранённый вручную (если админ его редактировал) или собранный по умолчанию"""
    saved = db.get_setting('party_announce_text', '')
    return saved if saved else build_default_announce_text()

def announce_admin_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✏️ Редактировать", callback_data="admin_announce_edit")],
            [InlineKeyboardButton(text="📤 Отправить анонс в группу", callback_data="admin_announce_send")],
            [InlineKeyboardButton(text="🔙 Назад", callback_data="admin_manage_scm")]
        ]
    )

@router.callback_query(F.data == "admin_announce")
async def admin_show_announce(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    with Database() as db:
        body = get_party_announce_text(db)
        party_time = db.get_setting('party_time', '')

    text = (
        "📝 *АНОНС SCM PARTY*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🕐 Время начала: *{party_time or 'не задано'}*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"{body}"
    )

    try:
        await send_callback_with_background(callback, 
            text,
            reply_markup=announce_admin_keyboard(),
            parse_mode="Markdown"
        )
    except Exception:
        await send_callback_with_background(callback, text, reply_markup=announce_admin_keyboard())
    await callback.answer()

@router.callback_query(F.data == "admin_announce_edit")
async def admin_announce_edit(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    await send_callback_with_background(callback, 
        "✏️ *Введите новый текст анонса*\n\n"
        "Поддерживается Markdown-разметка.\n\n"
        "Дальше бот сразу спросит время начала - оно сохранится вместе с текстом.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="admin_announce_edit_cancel")]]
        ),
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_edit_announce)
    await callback.answer()

@router.callback_query(F.data == "admin_announce_edit_cancel")
async def admin_announce_edit_cancel(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await admin_show_announce(callback)

@router.message(AdminStates.waiting_edit_announce)
async def process_admin_announce_edit(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещён")
        return

    new_text = message.text.strip() if message.text else ""
    if not new_text:
        await message.answer("❌ Текст анонса не может быть пустым. Введите текст заново.")
        return

    await state.update_data(pending_announce_text=new_text)

    with Database() as db:
        current_time = db.get_setting('party_time', '')

    await message.answer(
        "🕐 *Время начала сбора*\n\n"
        f"Сейчас стоит: *{current_time or 'не задано'}*\n\n"
        "Введите новое время, например: `21:00`\n"
        "_(или пришлите то же самое, если менять не нужно)_",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_announce_time)

@router.message(AdminStates.waiting_announce_time)
async def process_announce_time(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещён")
        return

    new_time = message.text.strip() if message.text else ""
    if not new_time:
        await message.answer("❌ Введите время, например: 21:00")
        return

    data = await state.get_data()
    new_text = data.get('pending_announce_text')
    if not new_text:
        await message.answer("❌ Текст анонса потерялся, начните заново через «📝 Настройка Анонса».")
        await state.clear()
        return

    with Database() as db:
        db.set_setting('party_announce_text', new_text)
        set_party_time(db, new_time)

    await state.clear()

    text = (
        "✅ *Анонс и время сохранены!*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🕐 Время начала: *{new_time}*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"{new_text}"
    )
    try:
        await message.answer(text, reply_markup=announce_admin_keyboard(), parse_mode="Markdown")
    except Exception:
        await message.answer(text, reply_markup=announce_admin_keyboard())

@router.callback_query(F.data == "admin_announce_send")
async def admin_announce_send(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    announce_chat_id = get_welcome_chat_id()
    if not announce_chat_id:
        await callback.answer("❌ Группа не привязана (REQUIRED_CHAT_ID)", show_alert=True)
        return

    with Database() as db:
        body = get_party_announce_text(db)

    ok = await send_freeform_text_safe(
        callback.bot, announce_chat_id, body,
        message_thread_id=get_welcome_topic_id()
    )
    if not ok:
        await callback.answer("❌ Не удалось отправить анонс в группу", show_alert=True)
        return

    await callback.answer("✅ Анонс отправлен в группу!", show_alert=True)

# ===== АДМИН: РАССЫЛКА =====

@router.callback_query(F.data == "admin_broadcast_start")
async def admin_broadcast_start(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    with Database() as db:
        pending_count = len([p for p in db.get_participants_by_role(ParticipantRole.PENDING) if not is_synthetic_no_id(p.user_id)])

    welcome_chat_id = get_welcome_chat_id()
    group_note = "и в группу" if welcome_chat_id else "_(группа не привязана - уйдёт только в личку)_"

    await send_callback_with_background(
        callback,
        "📣 *РАССЫЛКА*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"Уйдёт всем, кто сейчас в «⏳ Ожидают выбора роли» ({pending_count} чел.), {group_note}.\n\n"
        "✏️ Пришлите фото/видео/файл (текст можно добавить сразу подписью, "
        "а можно отдельным сообщением следующим шагом), либо сразу текст, "
        "если без вложения:",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="admin_manage_scm")]]
        ),
        parse_mode="Markdown"
    )
    # Запоминаем id этого сообщения-приглашения - когда админ пришлёт текст
    # рассылки, это сообщение (и собственное сообщение админа с текстом)
    # нужно будет удалить, чтобы не копились черновики в чате.
    if callback.message:
        await state.update_data(broadcast_prompt_msg_id=callback.message.message_id)
    await state.set_state(AdminStates.waiting_broadcast_text)
    await callback.answer()

async def _cleanup_broadcast_draft_messages(message: Message, state: FSMContext):
    """Удаляет сообщение-приглашение ("Пришлите текст рассылки...") и
    собственное сообщение админа с текстом/фото/файлом - оба больше не
    нужны после того как показан предпросмотр, а раньше оставались висеть
    в чате при каждой попытке написать рассылку. Плюс, если медиа и текст
    отправлялись ДВУМЯ отдельными шагами - само сообщение с медиа и
    промежуточная подсказка "✅ Медиа получено..." тоже черновики, тоже
    убираем."""
    data = await state.get_data()
    ids_to_delete = [
        data.get('broadcast_prompt_msg_id'),
        data.get('broadcast_media_msg_id'),
        data.get('broadcast_media_prompt_msg_id'),
        message.message_id,
    ]
    for msg_id in ids_to_delete:
        if not msg_id:
            continue
        try:
            await message.bot.delete_message(message.chat.id, msg_id)
        except Exception:
            pass

async def show_broadcast_preview(message: Message, state: FSMContext):
    data = await state.get_data()
    text = data.get('broadcast_text', '')
    photo = data.get('broadcast_photo')
    video = data.get('broadcast_video')
    document = data.get('broadcast_document')

    with Database() as db:
        pending_count = len([p for p in db.get_participants_by_role(ParticipantRole.PENDING) if not is_synthetic_no_id(p.user_id)])

    welcome_chat_id = get_welcome_chat_id()
    group_note = "и в группу" if welcome_chat_id else "_(группа не привязана - уйдёт только в личку)_"

    caption = (
        "👀 *ПРЕДПРОСМОТР РАССЫЛКИ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"{text}\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        f"Уйдёт {pending_count} чел. из «Ожидают выбора роли» {group_note}.\n\n"
        "Всё верно?"
    )
    preview_kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Сохранить и отправить", callback_data="admin_broadcast_send")],
        [InlineKeyboardButton(text="✏️ Ввести заново", callback_data="admin_broadcast_start")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_manage_scm")]
    ])

    # БАГ, который это чинит: подпись к медиа у Telegram ограничена 1024
    # символами (сама рассылка уже это учитывает - see send_broadcast_message),
    # а тут подпись предпросмотра ЕЩЁ длиннее исходного текста (добавляется
    # обвязка "ПРЕДПРОСМОТР РАССЫЛКИ"/"Уйдёт N чел."/"Всё верно?") - при
    # исходном тексте, близком к лимиту, ПРЕДПРОСМОТР падал с той же ошибкой
    # раньше самой отправки. Если не помещается - медиа уходит с короткой
    # пометкой, а полный текст предпросмотра (с кнопками) - отдельным
    # сообщением следом.
    has_media = bool(photo or video or document)
    short_caption = "👀 *ПРЕДПРОСМОТР РАССЫЛКИ* (текст и кнопки - в следующем сообщении)" if has_media else None
    caption_fits = len(caption) <= CAPTION_LIMIT

    try:
        if photo:
            if caption_fits:
                await message.answer_photo(photo, caption=caption, reply_markup=preview_kb, parse_mode="Markdown")
            else:
                await message.answer_photo(photo, caption=short_caption, parse_mode="Markdown")
                await message.answer(caption, reply_markup=preview_kb, parse_mode="Markdown")
        elif video:
            if caption_fits:
                await message.answer_video(video, caption=caption, reply_markup=preview_kb, parse_mode="Markdown")
            else:
                await message.answer_video(video, caption=short_caption, parse_mode="Markdown")
                await message.answer(caption, reply_markup=preview_kb, parse_mode="Markdown")
        elif document:
            if caption_fits:
                await message.answer_document(document, caption=caption, reply_markup=preview_kb, parse_mode="Markdown")
            else:
                await message.answer_document(document, caption=short_caption, parse_mode="Markdown")
                await message.answer(caption, reply_markup=preview_kb, parse_mode="Markdown")
        else:
            await message.answer(caption, reply_markup=preview_kb, parse_mode="Markdown")
    except Exception:
        # БАГ, который это чинит: старый fallback тут слепо пихал ПОЛНЫЙ
        # текст обратно в caption=..., даже когда исходная ошибка была
        # именно из-за того, что текст ДЛИННЕЕ лимита подписи (1024 символа) -
        # получалась ВТОРАЯ, уже необработанная ошибка ("подпись слишком
        # длинная"), которая и вылетала админу как "Произошла ошибка". Теперь
        # fallback без разметки повторяет ТУ ЖЕ логику "помещается/не
        # помещается", что и основная попытка выше, а не одну "короткую" ветку.
        if photo:
            if caption_fits:
                await message.answer_photo(photo, caption=caption, reply_markup=preview_kb)
            else:
                await message.answer_photo(photo, caption=short_caption.replace("*", ""))
                await message.answer(caption, reply_markup=preview_kb)
        elif video:
            if caption_fits:
                await message.answer_video(video, caption=caption, reply_markup=preview_kb)
            else:
                await message.answer_video(video, caption=short_caption.replace("*", ""))
                await message.answer(caption, reply_markup=preview_kb)
        elif document:
            if caption_fits:
                await message.answer_document(document, caption=caption, reply_markup=preview_kb)
            else:
                await message.answer_document(document, caption=short_caption.replace("*", ""))
                await message.answer(caption, reply_markup=preview_kb)
        else:
            await message.answer(caption, reply_markup=preview_kb)

@router.message(AdminStates.waiting_broadcast_text, F.photo)
async def process_broadcast_photo(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещён")
        return

    await state.update_data(
        broadcast_photo=message.photo[-1].file_id,
        broadcast_video=None,
        broadcast_document=None
    )
    if message.caption:
        # Старый способ - фото сразу с подписью - тоже работает, идём прямо
        # в предпросмотр.
        await state.update_data(broadcast_text=message.caption.strip())
        await state.set_state(None)
        await _cleanup_broadcast_draft_messages(message, state)
        await show_broadcast_preview(message, state)
        return

    # БАГ (фича), который это чинит: раньше медиа и текст можно было
    # отправить ТОЛЬКО одним сообщением (фото с подписью) - неудобно, если
    # текст длинный или его хочется набрать/поправить отдельно. Теперь медиа
    # без подписи - это отдельный шаг: сохраняем файл и просим текст следующим
    # сообщением, прежде чем показывать предпросмотр.
    media_prompt = await message.answer("✅ Медиа получено. Теперь пришлите текст анонса:")
    await state.update_data(broadcast_media_msg_id=message.message_id, broadcast_media_prompt_msg_id=media_prompt.message_id)
    await state.set_state(AdminStates.waiting_broadcast_text_after_media)

@router.message(AdminStates.waiting_broadcast_text, F.video)
async def process_broadcast_video(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещён")
        return

    await state.update_data(
        broadcast_photo=None,
        broadcast_video=message.video.file_id,
        broadcast_document=None
    )
    if message.caption:
        await state.update_data(broadcast_text=message.caption.strip())
        await state.set_state(None)
        await _cleanup_broadcast_draft_messages(message, state)
        await show_broadcast_preview(message, state)
        return

    media_prompt = await message.answer("✅ Медиа получено. Теперь пришлите текст анонса:")
    await state.update_data(broadcast_media_msg_id=message.message_id, broadcast_media_prompt_msg_id=media_prompt.message_id)
    await state.set_state(AdminStates.waiting_broadcast_text_after_media)

@router.message(AdminStates.waiting_broadcast_text, F.document)
async def process_broadcast_document(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещён")
        return

    await state.update_data(
        broadcast_photo=None,
        broadcast_video=None,
        broadcast_document=message.document.file_id
    )
    if message.caption:
        await state.update_data(broadcast_text=message.caption.strip())
        await state.set_state(None)
        await _cleanup_broadcast_draft_messages(message, state)
        await show_broadcast_preview(message, state)
        return

    media_prompt = await message.answer("✅ Медиа получено. Теперь пришлите текст анонса:")
    await state.update_data(broadcast_media_msg_id=message.message_id, broadcast_media_prompt_msg_id=media_prompt.message_id)
    await state.set_state(AdminStates.waiting_broadcast_text_after_media)

@router.message(AdminStates.waiting_broadcast_text_after_media)
async def process_broadcast_text_after_media(message: Message, state: FSMContext):
    """Второй шаг: медиа уже сохранено (см. process_broadcast_photo/video/
    document выше), теперь ждём текст анонса отдельным сообщением."""
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещён")
        return

    if message.text in KNOWN_MENU_BUTTON_TEXTS:
        await state.clear()
        return

    new_text = (message.text or "").strip()
    if not new_text:
        await message.answer("❌ Пришлите текст анонса текстом. Попробуйте ещё раз:")
        return

    await state.update_data(broadcast_text=new_text)
    await state.set_state(None)
    await _cleanup_broadcast_draft_messages(message, state)
    await show_broadcast_preview(message, state)

@router.message(AdminStates.waiting_broadcast_text)
async def process_broadcast_text(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещён")
        return

    new_text = message.text.strip() if message.text else ""
    if not new_text:
        await message.answer("❌ Пришлите текст, либо фото/видео/файл (подпись можно добавить сразу или следующим сообщением). Попробуйте ещё раз:")
        return

    await state.update_data(broadcast_text=new_text, broadcast_photo=None, broadcast_video=None, broadcast_document=None)
    await state.set_state(None)
    await _cleanup_broadcast_draft_messages(message, state)
    await show_broadcast_preview(message, state)

@router.callback_query(F.data == "admin_broadcast_send")
async def admin_broadcast_send(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    data = await state.get_data()
    broadcast_text = data.get('broadcast_text', '')
    broadcast_photo = data.get('broadcast_photo')
    broadcast_video = data.get('broadcast_video')
    broadcast_document = data.get('broadcast_document')
    if not broadcast_text and not broadcast_photo and not broadcast_video and not broadcast_document:
        await callback.answer("❌ Рассылка потерялась, начните заново", show_alert=True)
        await state.clear()
        return

    with Database() as db:
        db.set_setting('last_broadcast_text', broadcast_text)
        pending_ids = [
            p.user_id for p in db.get_participants_by_role(ParticipantRole.PENDING)
            if not is_synthetic_no_id(p.user_id)
        ]

    await callback.answer("⏳ Рассылка начата, это может занять время...")
    await safe_edit_text(callback.message, "⏳ *Рассылка отправляется...*", parse_mode="Markdown")

    sent_count = 0
    for uid in pending_ids:
        ok = await send_broadcast_message(
            callback.bot, resolve_chat_id(uid), broadcast_text,
            photo=broadcast_photo, video=broadcast_video, document=broadcast_document
        )
        if ok:
            sent_count += 1
        await asyncio.sleep(0.05)

    group_sent = False
    welcome_chat_id = get_welcome_chat_id()
    if welcome_chat_id:
        group_sent = await send_broadcast_message(
            callback.bot, welcome_chat_id, broadcast_text,
            photo=broadcast_photo, video=broadcast_video, document=broadcast_document,
            message_thread_id=get_welcome_topic_id()
        )

    await send_broadcast_pin_copy(
        callback.bot, broadcast_text,
        photo=broadcast_photo, video=broadcast_video, document=broadcast_document
    )

    await state.clear()

    result_text = (
        "✅ *РАССЫЛКА ОТПРАВЛЕНА!*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"👥 В личку: {sent_count} из {len(pending_ids)}\n"
        f"📢 В группу: {'✅ отправлено' if group_sent else '❌ не отправлено (не привязана или ошибка)'}"
    )
    await safe_edit_text(
        callback.message, result_text,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="admin_manage_scm")]]),
        parse_mode="Markdown"
    )

# ===== АДМИН: ЭКСПОРТ =====

@router.callback_query(F.data == "admin_export")
async def admin_export_data(callback: CallbackQuery):
    """ПОЛНЫЙ экспорт - всё, что нужно для восстановления бота при
    переустановке/переносе: участники (с user_id! - без него нельзя
    привязать обратно к конкретным Telegram-аккаунтам), ВСЕ настройки (не
    куратируемый список нескольких ключевых), ники/теги из активности
    группы, зарплатные админы, полная история баллов "Е" (не
    просто итоговые суммы - иначе сломались бы "последние подарки" в
    профиле и стрик по еженедельному топ-3)."""
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    with Database() as db:
        participants = db.get_all_participants()
        chat_id = get_welcome_chat_id()
        chat_members = db.get_all_chat_members_activity(chat_id) if chat_id else []
        salaried_admins = db.get_all_salaried_admins(chat_id) if chat_id else []
        plus_points = db.get_all_plus_points_raw(chat_id) if chat_id else []

        data = {
            'export_version': 2,
            'exported_at': datetime.now().isoformat(),
            'settings': db.get_all_settings(),
            'participants': [
                {
                    'user_id': p.user_id,
                    'name': p.name,
                    'username': p.username,
                    'phone': p.phone,
                    'game_nickname': p.game_nickname,
                    'game_tag': p.game_tag,
                    'role': p.role.value,
                    'tickets': p.tickets,
                    'ruby_amount': p.ruby_amount,
                    'total_price': p.total_price,
                    'paid': p.paid,
                    'is_guest': p.is_guest,
                    'guest_via_plus': p.guest_via_plus,
                    'receipt_status': p.receipt_status,
                    'registered_at': p.registered_at.isoformat() if p.registered_at else None,
                    'approved_at': p.approved_at.isoformat() if p.approved_at else None,
                }
                for p in participants
            ],
            'chat_members': [
                {
                    'chat_id': m.chat_id,
                    'user_id': m.user_id,
                    'full_name': m.full_name,
                    'username': m.username,
                }
                for m in chat_members
            ],
            'salaried_admins': [
                {
                    'chat_id': s.chat_id,
                    'user_id': s.user_id,
                    'monthly_salary': s.monthly_salary,
                    'last_paid_at': s.last_paid_at.isoformat() if s.last_paid_at else None,
                }
                for s in salaried_admins
            ],
            'plus_points': [
                {
                    'chat_id': pp.chat_id, 'giver_id': pp.giver_id, 'receiver_id': pp.receiver_id,
                    'amount': pp.amount, 'reason': pp.reason,
                    'created_at': pp.created_at.isoformat() if pp.created_at else None,
                }
                for pp in plus_points
            ],
            'stats': {
                'total_registrations': db.get_stat('total_registrations'),
                'total_revenue': db.get_stat('total_revenue')
            },
        }

        json_data = json.dumps(data, ensure_ascii=False, indent=2)
        file_bytes = BytesIO(json_data.encode('utf-8'))
        filename = f"SCM_Party_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"

        await callback.message.answer_document(
            types.BufferedInputFile(file_bytes.getvalue(), filename=filename),
            caption=f"📤 *Полный экспорт данных SCM Party*\n\n"
                    f"📅 {datetime.now().strftime('%d.%m.%Y %H:%M')}\n"
                    f"👥 Участников: {len(participants)}\n"
                    f"🏷 Ников/тегов из активности: {len(chat_members)}\n"
                    f"💼 Зарплатных админов: {len(salaried_admins)}\n"

                    f"➕ Записей баллов «Е»: {len(plus_points)}\n"
                    f"⚙️ Настроек: {len(data['settings'])}\n\n"
                    f"💵 Собрано: {db.get_stat('total_revenue')}₽\n\n"
                    "Сохраните этот файл - при переустановке/переносе бота "
                    "загрузите его через «📥 Импорт SCM», чтобы восстановить всё.",
            parse_mode="Markdown"
        )

        await callback.answer()

# ===== АДМИН: ИМПОРТ (восстановление из файла, сделанного «📤 Экспорт SCM») =====

@router.message(F.text == "📥 Импорт SCM")
async def handle_admin_import_btn(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        return
    await message.answer(
        "📥 *Импорт данных SCM Party*\n\n"
        "Пришлите файл, ранее полученный через «📤 Экспорт SCM» (`.json`).\n\n"
        "⚠️ Это ДОБАВИТ/ОБНОВИТ данные (участники находятся по ID, ничего "
        "не дублируется) - существующие сейчас данные не удаляются, "
        "но могут быть перезаписаны, если ID совпадают. Рекомендуется "
        "сделать «💾 Бэкапы» перед импортом, на всякий случай.\n\n"
        "Пришлите файл, или «🔙 Назад к панели», чтобы отменить:",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_import_json)

@router.message(AdminStates.waiting_import_json, F.document)
async def handle_admin_import_file(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        return
    doc = message.document
    if not doc.file_name.endswith('.json'):
        await message.answer("❌ Нужен файл в формате .json - пришлите файл экспорта ещё раз, или «🔙 Назад к панели», чтобы отменить.")
        return

    try:
        file = await message.bot.get_file(doc.file_id)
        file_bytes = await message.bot.download_file(file.file_path)
        payload = json.loads(file_bytes.read().decode('utf-8'))
    except Exception as e:
        await message.answer(f"❌ Не удалось прочитать файл: {e}\n\nПришлите файл ещё раз, или «🔙 Назад к панели», чтобы отменить.")
        return

    await state.clear()
    status_msg = await message.answer("⏳ Восстанавливаю данные...")

    counts = {'settings': 0, 'participants': 0, 'chat_members': 0, 'salaried_admins': 0, 'plus_points': 0}
    errors = []

    with Database() as db:
        if 'settings' in payload:
            db.import_settings(payload['settings'])
            counts['settings'] = len(payload['settings'])

        for p in payload.get('participants', []):
            try:
                p = dict(p)
                if p.get('user_id') is None:
                    errors.append("участник без user_id пропущен (старый формат экспорта)")
                    continue
                p['role'] = ParticipantRole(p['role'])
                if p.get('registered_at'):
                    p['registered_at'] = datetime.fromisoformat(p['registered_at'])
                if p.get('approved_at'):
                    p['approved_at'] = datetime.fromisoformat(p['approved_at'])
                db.import_participant(p)
                counts['participants'] += 1
            except Exception as e:
                errors.append(f"участник {p.get('user_id')}: {e}")

        for m in payload.get('chat_members', []):
            try:
                db.import_chat_member(dict(m))
                counts['chat_members'] += 1
            except Exception as e:
                errors.append(f"активность {m.get('user_id')}: {e}")

        for s in payload.get('salaried_admins', []):
            try:
                s = dict(s)
                if s.get('last_paid_at'):
                    s['last_paid_at'] = datetime.fromisoformat(s['last_paid_at'])
                existing = db.get_salaried_admin(s['chat_id'], s['user_id'])
                if not existing:
                    db.add_salaried_admin(s['chat_id'], s['user_id'], s.get('monthly_salary', 0))
                if s.get('last_paid_at'):
                    db.mark_salary_paid(s['chat_id'], s['user_id'], s['last_paid_at'])
                counts['salaried_admins'] += 1
            except Exception as e:
                errors.append(f"зарплатный админ {s.get('user_id')}: {e}")

        for pp in payload.get('plus_points', []):
            try:
                pp = dict(pp)
                if pp.get('created_at'):
                    pp['created_at'] = datetime.fromisoformat(pp['created_at'])
                db.import_plus_point(pp)
                counts['plus_points'] += 1
            except Exception as e:
                errors.append(f"балл «Е»: {e}")
        db.db.commit()

    summary = (
        "✅ *Импорт завершён*\n\n"
        f"⚙️ Настроек: {counts['settings']}\n"
        f"👥 Участников: {counts['participants']}\n"
        f"🏷 Ников/тегов из активности: {counts['chat_members']}\n"
        f"💼 Зарплатных админов: {counts['salaried_admins']}\n"

        f"➕ Записей баллов «Е»: {counts['plus_points']}\n"
    )
    if errors:
        summary += f"\n⚠️ Пропущено с ошибками: {len(errors)}\n" + "\n".join(f"• {e}" for e in errors[:10])
        if len(errors) > 10:
            summary += f"\n...и ещё {len(errors) - 10}"

    try:
        await status_msg.edit_text(summary, parse_mode="Markdown")
    except Exception:
        await message.answer(summary, parse_mode="Markdown")

@router.message(AdminStates.waiting_import_json)
async def handle_admin_import_not_file(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        return
    if message.text in KNOWN_MENU_BUTTON_TEXTS:
        await state.clear()
        return
    await message.answer("❌ Пришлите именно файл (.json), не текст. Или «🔙 Назад к панели», чтобы отменить.")

# ===== АДМИН: ФИНАЛЬНЫЙ СПИСОК =====

@router.message(Command("finallist"))
async def cmd_final_list(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещен")
        return

    with Database() as db:
        participants = db.get_all_participants()
        active = [p for p in participants if p.role != ParticipantRole.PENDING]

        if not active:
            await message.answer(
                "📋 *Список пуст*\n\n"
                "Нет активных участников",
                parse_mode="Markdown"
            )
            return

    final_text = generate_final_participants_list()
    sent = await message.answer(final_text, reply_markup=Keyboards.admin_final_list_reply(), parse_mode="Markdown")
    await clear_previous_tab_after(message, message.from_user.id, sent.message_id)

def generate_final_participants_list() -> str:
    with Database() as db:
        participants = [p for p in db.get_all_participants()
                        if p.role in (ParticipantRole.DONAT, ParticipantRole.RUBY, ParticipantRole.GUEST)]

        donat = [p for p in participants if p.role == ParticipantRole.DONAT]
        ruby = [p for p in participants if p.role == ParticipantRole.RUBY]
        guests = [p for p in participants if p.role == ParticipantRole.GUEST]

    def player_block(i: int, p, amount_line: str = None) -> str:
        """Один участник - несколько строк подряд (id, ник+тег, билеты/рубины),
        а не всё в одну длинную строку, чтобы помещалось на экране и легче
        читалось при большом списке."""
        crown = admin_badge(abs(p.user_id))
        lines = [f"{i}. {crown}ID: `{abs(p.user_id)}`"]
        nick_tag_bits = []
        if p.game_nickname:
            nick_tag_bits.append(f"Ник: `{sanitize_for_code_span(p.game_nickname)}`")
        if p.game_tag:
            nick_tag_bits.append(f"Тег: `{sanitize_for_code_span(p.game_tag)}`")
        if nick_tag_bits:
            lines.append("   " + " ".join(nick_tag_bits))
        if amount_line:
            lines.append(f"   {amount_line}")
        return "\n".join(lines)

    text = "📋 *ФИНАЛЬНЫЙ СПИСОК УЧАСТНИКОВ SCM PARTY*\n"
    text += "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
    text += f"📅 Дата сбора: {get_party_date()}\n\n"

    if donat:
        text += "💰 *Дилеры:*\n\n"
        for i, p in enumerate(donat, 1):
            text += player_block(i, p, f"🎫 Билетов: {p.tickets}") + "\n\n"

    if ruby:
        text += "💎 *Спонсоры:*\n\n"
        for i, p in enumerate(ruby, 1):
            text += player_block(i, p, f"💎 Рубинов: {p.ruby_amount}") + "\n\n"

    if guests:
        text += "🎲 *Гости:*\n\n"
        for i, p in enumerate(guests, 1):
            text += player_block(i, p) + "\n\n"

    text += "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
    text += f"📊 *ИТОГО:*\n"
    text += f"👥 Всего участников: {len(participants)}\n"
    text += f"💰 Донатеров: {len(donat)}\n"
    text += f"💎 Спонсоров: {len(ruby)}\n"
    text += f"🎲 Гостей: {len(guests)}\n"
    text += f"💵 Собрано: {sum(p.total_price for p in donat)}₽\n"
    text += "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
    text += "💡 *Для копирования:* нажмите на ID, ник или тег"

    return text

@router.callback_query(F.data == "final_compact")
async def final_compact(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    with Database() as db:
        participants = db.get_all_participants()
        donat = [p for p in participants if p.role == ParticipantRole.DONAT]
        ruby = [p for p in participants if p.role == ParticipantRole.RUBY]
        guests = [p for p in participants if p.role == ParticipantRole.GUEST]

        # Компактный список - по игроку одна строка (ник, тег, количество),
        # без ID и без разбивки на отдельные строки, как в "Финальном списке" -
        # именно так, чтобы быстро скопировать/просмотреть, не листая много.
        def player_line(i: int, p, amount: str = None) -> str:
            crown = admin_badge(abs(p.user_id))
            name_bits = []
            if p.game_nickname:
                name_bits.append(sanitize_text(p.game_nickname))
            if p.game_tag:
                name_bits.append(sanitize_text(p.game_tag))
            # Если ник/тег ещё не заполнены, обязательно показываем имя
            # участника. Раньше строка оставалась только с короной и номером.
            if not name_bits:
                name_bits.append(sanitize_text(p.name))
            line = f"{i}. {crown}" + " | ".join(name_bits)
            if amount:
                line += f" — {amount}"
            return line

        text = "📋 *КОМПАКТНЫЙ СПИСОК*\n"
        text += "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"

        if donat:
            text += "💰 *Дилеры:*\n\n"
            for i, p in enumerate(donat, 1):
                text += player_line(i, p, f"🎫 {p.tickets}") + "\n"
            text += "\n"

        if ruby:
            text += "💎 *Спонсоры:*\n\n"
            for i, p in enumerate(ruby, 1):
                text += player_line(i, p, f"💎 {p.ruby_amount}") + "\n"
            text += "\n"

        if guests:
            text += "🎲 *Гости:*\n\n"
            for i, p in enumerate(guests, 1):
                text += player_line(i, p) + "\n"
            text += "\n"

        text += "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔙 Назад", callback_data="admin_final_list")]
        ]
    )

    await safe_edit_text(callback.message, text, reply_markup=keyboard, parse_mode="Markdown")
    await callback.answer()

@router.callback_query(F.data == "final_export")
async def final_export(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    with Database() as db:
        participants = db.get_all_participants()

        data = {
            'event': {
                'name': config.PARTY_TITLE,
                'date': get_party_date(),
                'completed_at': datetime.now().isoformat()
            },
            'participants': {
                'donat': [
                    {
                        'name': p.name,
                        'username': p.username,
                        'phone': p.phone,
                        'game_nickname': p.game_nickname,
                        'game_tag': p.game_tag,
                        'tickets': p.tickets,
                        'total_price': p.total_price
                    }
                    for p in participants if p.role == ParticipantRole.DONAT
                ],
                'ruby': [
                    {
                        'name': p.name,
                        'username': p.username,
                        'phone': p.phone,
                        'game_nickname': p.game_nickname,
                        'game_tag': p.game_tag,
                        'ruby_amount': p.ruby_amount
                    }
                    for p in participants if p.role == ParticipantRole.RUBY
                ],
                'guests': [
                    {
                        'name': p.name,
                        'username': p.username,
                        'phone': p.phone,
                        'game_nickname': p.game_nickname,
                        'game_tag': p.game_tag
                    }
                    for p in participants if p.role == ParticipantRole.GUEST
                ]
            },
            'summary': {
                'total_participants': len(participants),
                'total_donat': len([p for p in participants if p.role == ParticipantRole.DONAT]),
                'total_ruby': len([p for p in participants if p.role == ParticipantRole.RUBY]),
                'total_guests': len([p for p in participants if p.role == ParticipantRole.GUEST]),
                'total_revenue': sum(p.total_price for p in participants if p.role == ParticipantRole.DONAT)
            }
        }

        json_data = json.dumps(data, ensure_ascii=False, indent=2)
        file_bytes = BytesIO(json_data.encode('utf-8'))
        filename = f"SCM_Party_Final_List_{datetime.now().strftime('%Y%m%d_%H%M')}.json"

        await callback.message.answer_document(
            types.BufferedInputFile(file_bytes.getvalue(), filename=filename),
            caption=f"📄 *ФИНАЛЬНЫЙ СПИСОК SCM PARTY*\n\n"
                    f"📅 {data['event']['date']}\n"
                    f"👥 Участников: {data['summary']['total_participants']}\n"
                    f"💵 Собрано: {data['summary']['total_revenue']}₽",
            parse_mode="Markdown"
        )

        await callback.answer()

async def final_export_excel(message: Message):
    """Экспорт финального списка в .xlsx - одна плоская таблица (роль, ID,
    имя, юзернейм, ник, тег, билеты/рубины, сумма), чтобы удобно было
    сортировать/фильтровать в Excel/Google Sheets, а не 3 разных листа."""
    if not OPENPYXL_AVAILABLE:
        await message.answer(
            "❌ *Экспорт в Excel недоступен*\n\n"
            "На сервере не установлена библиотека `openpyxl`. Нужно один раз "
            "выполнить на сервере: `pip install -r requirements.txt` "
            "(она уже добавлена в requirements.txt) и перезапустить бота.",
            parse_mode="Markdown"
        )
        return
    with Database() as db:
        participants = db.get_all_participants()

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Финальный список"

    headers = ["Роль", "Telegram ID", "Имя", "Username", "Ник", "Тег", "Билеты", "Рубины", "Сумма (₽)"]
    ws.append(headers)
    for cell in ws[1]:
        cell.font = openpyxl.styles.Font(bold=True)

    role_labels = {
        ParticipantRole.DONAT: "Дилер",
        ParticipantRole.RUBY: "Спонсор",
        ParticipantRole.GUEST: "Гость",
    }
    ordered = (
        [p for p in participants if p.role == ParticipantRole.DONAT]
        + [p for p in participants if p.role == ParticipantRole.RUBY]
        + [p for p in participants if p.role == ParticipantRole.GUEST]
    )
    for p in ordered:
        ws.append([
            role_labels.get(p.role, p.role.value),
            abs(p.user_id),
            p.name or "",
            f"@{p.username}" if p.username else "",
            p.game_nickname or "",
            p.game_tag or "",
            p.tickets if p.role == ParticipantRole.DONAT else "",
            p.ruby_amount if p.role == ParticipantRole.RUBY else "",
            p.total_price if p.role == ParticipantRole.DONAT else "",
        ])

    for col in ws.columns:
        max_len = max((len(str(c.value)) for c in col if c.value is not None), default=8)
        ws.column_dimensions[col[0].column_letter].width = min(max_len + 2, 40)

    buffer = BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    filename = f"SCM_Party_Final_List_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"

    donat_count = len([p for p in ordered if p.role == ParticipantRole.DONAT])
    ruby_count = len([p for p in ordered if p.role == ParticipantRole.RUBY])
    guest_count = len([p for p in ordered if p.role == ParticipantRole.GUEST])
    revenue = sum(p.total_price for p in ordered if p.role == ParticipantRole.DONAT)

    await message.answer_document(
        types.BufferedInputFile(buffer.getvalue(), filename=filename),
        caption=f"📊 *ФИНАЛЬНЫЙ СПИСОК SCM PARTY (Excel)*\n\n"
                f"📅 {get_party_date()}\n"
                f"💰 Дилеров: {donat_count} · 💎 Спонсоров: {ruby_count} · 🎲 Гостей: {guest_count}\n"
                f"💵 Собрано: {revenue}₽",
        parse_mode="Markdown"
    )

@router.callback_query(F.data == "admin_final_list")
async def admin_final_list(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    final_text = generate_final_participants_list()
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📋 Компактный список", callback_data="final_compact")],
            [InlineKeyboardButton(text="📄 Экспорт в JSON", callback_data="final_export")],
            [InlineKeyboardButton(text="🔙 Назад", callback_data="admin_main")]
        ]
    )
    await send_callback_with_background(callback, final_text, reply_markup=keyboard, parse_mode="Markdown")
    await callback.answer()

# ===== АДМИН: ПРИВЯЗКА К ГРУППЕ =====

@router.callback_query(F.data == "admin_set_group")
async def admin_set_group(callback: CallbackQuery, state: FSMContext):
    """Целевая точка "Назад" у нескольких более глубоких инлайн-экранов
    (изменение группы подписки, привязка комнат) - как и остальные подобные
    точки, убирает инлайн-клавиатуру у старого сообщения и открывает
    reply-версию снизу, вместо повторного показа дублирующего инлайн-меню."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    real_user_id = callback.from_user.id
    sent = await callback.message.answer(
        build_group_binding_text(), reply_markup=Keyboards.admin_group_binding_reply(), parse_mode="Markdown"
    )
    await clear_previous_tab_after(callback.message, real_user_id, sent.message_id)
    await callback.answer()

@router.callback_query(F.data == "admin_edit_required_chat")
async def admin_edit_required_chat(callback: CallbackQuery, state: FSMContext):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    await send_callback_with_background(
        callback,
        "✏️ *ИЗМЕНИТЬ ГРУППУ ПОДПИСКИ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Пришлите от одной до трёх строк:\n"
        "1) ID группы — обязательно\n"
        "2) ссылка — необязательно\n"
        "3) название — необязательно\n\n"
        "Например, достаточно просто:\n"
        "`-1001234567890`\n\n"
        "Или можно указать всё:\n"
        "`-1001234567890`\n"
        "`https://t.me/+AbCdEfGhIjKlMnOp`\n"
        "`SCM Party Group`\n\n"
        "🆔 ID группы — число с минусом (через `@getmyid_bot`)\n"
        "🔗 Ссылка — нужна для кнопки «Подписаться». Для приватной группы "
        "используйте инвайт-ссылку (`t.me/+...` или `t.me/joinchat/...`).\n"
        "📌 Название — необязательно; если бот видит группу, название попробуем определить автоматически.\n\n"
        "Введите `0`, чтобы сбросить на значения из `.env`.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="admin_set_group")]]
        ),
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_required_chat_edit)
    await callback.answer()

@router.message(AdminStates.waiting_required_chat_edit)
async def process_required_chat_edit(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещён")
        return

    raw = message.text.strip()

    if raw == "0":
        with Database() as db:
            db.set_setting('required_chat_id', '')
            db.set_setting('required_chat_link', '')
            db.set_setting('required_chat_link_disabled', '')
            db.set_setting('required_chat_name', '')
        await state.clear()
        await message.answer("♻️ Сброшено - снова используются значения из `.env`", parse_mode="Markdown")
        await show_admin_panel(message)
        return

    lines = [l.strip() for l in raw.split('\n') if l.strip()]
    if not lines:
        await message.answer(
            "❌ Укажите ID группы, например `-1001234567890`",
            parse_mode="Markdown"
        )
        return

    if len(lines) > 3:
        await message.answer(
            "❌ Можно указать максимум 3 строки: ID, ссылка, название",
            parse_mode="Markdown"
        )
        return

    chat_id_raw = lines[0]
    link_raw = lines[1] if len(lines) > 1 else ''
    name_raw = lines[2] if len(lines) > 2 else ''

    if not chat_id_raw.lstrip('-').isdigit():
        await message.answer(
            "❌ Первая строка (ID) должна быть числом, например `-1001234567890`",
            parse_mode="Markdown"
        )
        return

    if link_raw and not link_raw.startswith(('http://', 'https://')):
        await message.answer(
            "❌ Вторая строка (ссылка) должна начинаться с http:// или https://",
            parse_mode="Markdown"
        )
        return

    # Если ссылку не передали, попробуем получить название и публичную ссылку
    # напрямую из Telegram. Для приватной группы ссылка останется пустой —
    # подписка при этом всё равно проверяется по ID.
    auto_name = ''
    auto_link = ''
    try:
        chat = await message.bot.get_chat(int(chat_id_raw))
        auto_name = getattr(chat, 'title', '') or getattr(chat, 'first_name', '') or ''
        username = getattr(chat, 'username', '') or ''
        if username:
            auto_link = f"https://t.me/{username}"
    except Exception:
        pass

    final_name = name_raw or auto_name or f"Группа {chat_id_raw}"

    with Database() as db:
        db.set_setting('required_chat_id', chat_id_raw)
        if link_raw:
            db.set_setting('required_chat_link', link_raw)
            db.set_setting('required_chat_link_disabled', '0')
        elif auto_link:
            db.set_setting('required_chat_link', auto_link)
            db.set_setting('required_chat_link_disabled', '0')
        else:
            # Явно запоминаем, что для этой ручной привязки ссылка не задана,
            # чтобы старая REQUIRED_CHAT_LINK из .env не подтянулась обратно.
            db.set_setting('required_chat_link', '')
            db.set_setting('required_chat_link_disabled', '1')
        db.set_setting('required_chat_name', final_name)

    await state.clear()
    link_display = link_raw or auto_link or "не указана (проверка идёт по ID)"
    await message.answer(
        f"✅ *Группа подписки обновлена!*\n\n"
        f"🆔 ID: `{chat_id_raw}`\n"
        f"🔗 Ссылка: {link_display}\n"
        f"📌 Название: {final_name}",
        parse_mode="Markdown"
    )
    await show_admin_panel(message)

ROOM_BINDING_KINDS = {
    'collection_two': {
        'title': 'ПРИВЯЗКА ТОПИКА СБОРА №2',
        'usage': "Тема №2 будет защищена от сообщений обычных пользователей, как и первая. ВНИМАНИЕ: заявки и чеки сбора №2 хранятся независимо от первого.",
        'chat_key': 'collection_two_chat_id',
        'topic_key': 'collection_two_topic_id',
        'confirm_usage': "Топик №2 привязан и защищён от сообщений обычных пользователей. Вторым сбором можно управлять отдельно через панель.",
    },
    'nickname': {
        'title': 'ПРИВЯЗКА К КОМНАТЕ (НИКИ/ТЕГИ)',
        'usage': "После привязки бот будет читать `+ник`/`*ник` именно из этой комнаты/темы.",
        'chat_key': 'nickname_chat_id',
        'topic_key': 'nickname_topic_id',
        'confirm_usage': "Бот теперь читает `+ник`/`*ник` отсюда.",
    },
    'welcome': {
        'title': 'ПРИВЯЗКА К КОМНАТЕ (ПРИВЕТСТВИЕ/АНОНС)',
        'usage': "После привязки сюда будут отправляться: видео-приветствие, анонс, голосование за время и финальный список.",
        'chat_key': 'welcome_chat_id',
        'topic_key': 'welcome_topic_id',
        'confirm_usage': "Приветствие, анонс, голосование и финальный список теперь будут отправляться сюда.",
    },
    'broadcast': {
        'title': 'ПРИВЯЗКА ЧАТА РАССЫЛОК',
        'usage': "После привязки сюда будет ВСЕГДА дублироваться каждая 📣 Рассылка (в дополнение к личным сообщениям и основной группе) - предыдущее сообщение здесь удаляется перед отправкой нового, копится только самое свежее. 🔄 Рассылка обновлений сюда не дублируется - у неё свой отдельный адресат, тема «Ники и теги».",
        'chat_key': 'broadcast_pin_chat_id',
        'topic_key': 'broadcast_pin_topic_id',
        'confirm_usage': "📣 Рассылка теперь дублируется сюда (с заменой предыдущего сообщения).",
    },
    'giveaway': {
        'title': 'ПРИВЯЗКА ТОПИКА ДЛЯ РОЗЫГРЫША',
        'usage': "Сюда будет отправляться сам розыгрыш (детали - следующим шагом).",
        'chat_key': 'giveaway_chat_id',
        'topic_key': 'giveaway_topic_id',
        'confirm_usage': "Розыгрыш теперь привязан к этому топику.",
        # cancel_target больше не переопределяем - раньше кнопка жила в "🎁
        # Розыгрыш" (поэтому "Отмена" вела в admin_main), теперь живёт вместе
        # с остальными привязками, так что берём общий дефолт admin_set_group,
        # как у nickname/welcome/broadcast.
    },
    'plus_points': {
        'title': 'ПРИВЯЗКА ТОПИКА (Е-БАЛЛЫ)',
        'usage': "После привязки система \"Е\"/\"E\" (ответ буквой начисляет +1) будет работать ТОЛЬКО в этой теме - в остальных темах группы ответ буквой \"Е\"/\"E\" больше ничего не сделает. Если не привязано - работает во всей группе, в любой теме.",
        'chat_key': 'plus_points_chat_id',
        'topic_key': 'plus_points_topic_id',
        'confirm_usage': "Система \"Е\"/\"E\" теперь работает только в этой теме.",
    },
}

async def start_room_binding(callback: CallbackQuery, state: FSMContext, kind: str):
    cfg = ROOM_BINDING_KINDS[kind]
    with Database() as db:
        current_chat = db.get_setting(cfg['chat_key'], '')
        current_topic = db.get_setting(cfg['topic_key'], '')
    current_display = f"`{current_chat}/{current_topic}`" if current_chat else "_не привязана_"

    await send_callback_with_background(
        callback,
        f"🏠 *{cfg['title']}*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📌 *Сейчас привязана:* {current_display}\n\n"
        "Введите ID комнаты и номер темы через `/`, например:\n"
        "`3786224111/2`\n\n"
        "Это те же числа, что в ссылке на тему вида\n"
        "`t.me/c/3786224111/2` (первое число - id группы без `-100`, "
        "второе - номер темы).\n\n"
        "Можно также ввести полный ID группы с минусом: `-1003786224111/2`.\n\n"
        f"{cfg['usage']}\n\n"
        "Введите `0`, чтобы сбросить и вернуться к группе из `.env`.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data=cfg.get('cancel_target', 'admin_set_group'))]]
        ),
        parse_mode="Markdown"
    )
    await state.update_data(room_binding_kind=kind)
    await state.set_state(AdminStates.waiting_room_binding)
    await callback.answer()

@router.callback_query(F.data == "admin_bind_collection_two")
async def admin_bind_collection_two(callback: CallbackQuery, state: FSMContext):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    await start_room_binding(callback, state, 'collection_two')


@router.callback_query(F.data == "admin_bind_room")
async def admin_bind_room(callback: CallbackQuery, state: FSMContext):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    await start_room_binding(callback, state, 'nickname')

@router.callback_query(F.data == "admin_bind_welcome_room")
async def admin_bind_welcome_room(callback: CallbackQuery, state: FSMContext):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    await start_room_binding(callback, state, 'welcome')

@router.callback_query(F.data == "admin_bind_broadcast_room")
async def admin_bind_broadcast_room(callback: CallbackQuery, state: FSMContext):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    await start_room_binding(callback, state, 'broadcast')

@router.callback_query(F.data == "admin_bind_giveaway_room")
async def admin_bind_giveaway_room(callback: CallbackQuery, state: FSMContext):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    await start_room_binding(callback, state, 'giveaway')

@router.callback_query(F.data == "admin_bind_plus_points_room")
async def admin_bind_plus_points_room(callback: CallbackQuery, state: FSMContext):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    await start_room_binding(callback, state, 'plus_points')

@router.message(AdminStates.waiting_room_binding)
async def process_room_binding(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещён")
        return

    data = await state.get_data()
    kind = data.get('room_binding_kind', 'nickname')
    cfg = ROOM_BINDING_KINDS[kind]

    raw = message.text.strip()

    if raw == "0":
        # Validate before mutating settings; otherwise an open collection
        # could lose its topic binding even though the request is rejected.
        with Database() as db:
            if kind == 'collection_two':
                slot = db.get_collection_slot(2)
                if slot and slot.status == 'open':
                    await message.answer("❌ Нельзя отвязать топик открытого сбора №2.")
                    return
                if slot:
                    db.configure_collection_slot(2, chat_id=None, topic_id=None)
            db.set_setting(cfg['chat_key'], '')
            db.set_setting(cfg['topic_key'], '')
        await state.clear()
        await message.answer("♻️ Привязка сброшена - снова используется группа из `.env`", parse_mode="Markdown")
        await show_admin_panel(message)
        return

    if '/' not in raw:
        await message.answer("❌ Формат: `ID/номер_темы`, например `3786224111/2`", parse_mode="Markdown")
        return

    chat_part, topic_part = raw.rsplit('/', 1)
    chat_part = chat_part.strip()
    topic_part = topic_part.strip()

    if not chat_part.lstrip('-').isdigit() or not topic_part.isdigit():
        await message.answer("❌ Оба значения должны быть числами. Формат: `3786224111/2`", parse_mode="Markdown")
        return

    # Если ввели "короткий" id без -100 (как в ссылке t.me/c/...) - достраиваем полный chat_id
    if chat_part.startswith('-'):
        chat_id = int(chat_part)
    else:
        chat_id = int(f"-100{chat_part}")

    topic_id = int(topic_part)
    if topic_id <= 0:
        await message.answer("❌ Номер темы должен быть положительным числом.")
        return

    # Two collection topics must never point to the same Telegram thread.
    if kind == 'collection_two' and (chat_id, topic_id) == (get_welcome_chat_id(), get_welcome_topic_id()):
        await message.answer("❌ Это уже топик сбора №1. Выберите другую тему для сбора №2.")
        return
    if kind == 'welcome' and (chat_id, topic_id) == get_collection_two_topic():
        await message.answer("❌ Эта тема уже привязана к сбору №2. Выберите другую.")
        return

    with Database() as db:
        if kind == 'collection_two':
            slot = db.get_collection_slot(2)
            if slot and slot.status == 'open':
                await message.answer("❌ Нельзя менять топик открытого сбора №2. Сначала завершите его.")
                return
            db.configure_collection_slot(2, chat_id=chat_id, topic_id=topic_id)
        db.set_setting(cfg['chat_key'], str(chat_id))
        db.set_setting(cfg['topic_key'], str(topic_id))

    await state.clear()
    await message.answer(
        f"✅ *Комната привязана!*\n\n"
        f"🆔 Chat ID: `{chat_id}`\n"
        f"📌 Тема: `{topic_id}`\n\n"
        f"{cfg['confirm_usage']}",
        parse_mode="Markdown"
    )
    await show_admin_panel(message)

@router.callback_query(F.data == "admin_test_group")
async def admin_test_group(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    user_id = callback.from_user.id

    if not get_required_chat_id():
        await send_callback_with_background(callback, 
            "❌ *ID группы не указан!*\n\n"
            "Задайте его кнопкой «Изменить группу подписки» или в REQUIRED_CHAT_ID в .env",
            reply_markup=Keyboards.admin_back(),
            parse_mode="Markdown"
        )
        await callback.answer()
        return

    is_subscribed, error_msg = await check_subscription(
        callback.bot,
        user_id
    )

    if is_subscribed:
        await send_callback_with_background(callback, 
            f"✅ *Проверка пройдена!*\n\n"
            f"📌 Вы подписаны на {get_required_chat_name()}\n"
            f"🆔 ID группы: {get_required_chat_id()}",
            reply_markup=Keyboards.admin_back(),
            parse_mode="Markdown"
        )
    else:
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(
                    text=f"📢 Подписаться на {get_required_chat_name()}",
                    url=get_required_chat_link() if get_required_chat_link() else "#"
                )],
                [InlineKeyboardButton(text="🔙 Назад", callback_data="admin_danger_zone")]
            ]
        )

        await send_callback_with_background(callback, 
            f"❌ *Проверка не пройдена!*\n\n"
            f"{error_msg}\n\n"
            f"📌 ID группы: {get_required_chat_id()}",
            reply_markup=keyboard,
            parse_mode="Markdown"
        )

    await callback.answer()

# ===== АДМИН: ПРИГЛАШЕНИЕ В ИГРУ =====

INVITE_PAGE_SIZE = 12  # сколько карточек показывать на странице выбора собирателя/получателей

def get_invite_collector_candidates() -> list:
    """Кандидаты в 'собиратели' (главный по сбору) - любой зарегистрированный
    участник с игровым тегом. Не обязательно оплативший ИМЕННО этот сбор - собирать
    игру может и организатор/админ, который просто когда-то зарегистрировал ник в
    группе."""
    with Database() as db:
        participants = db.get_all_participants()
    return [p for p in participants if p.game_tag]

def get_invite_recipient_candidates(exclude_id: Optional[int]) -> list:
    """Кому можно разослать приглашение - те же критерии, что раньше были для
    рассылки всем: оплатившие донатеры/спонсоры и гости. Собиратель из списка
    исключается - незачем присылать ему самому его же данные."""
    with Database() as db:
        eligible = db.get_eligible_participants()
    return [p for p in eligible if p.user_id != exclude_id]

async def set_invite_collector(state: FSMContext, p):
    await state.update_data(
        invite_collector_id=p.user_id,
        invite_collector_name=p.name,
        invite_collector_username=p.username,
        invite_collector_nick=p.game_nickname,
        invite_collector_tag=p.game_tag,
        invite_selected=[],
        invite_page=0,
    )

def build_invite_collector_list_screen(page: int):
    """Возвращает (text, keyboard) для экрана выбора собирателя - используется и
    для редактирования существующего сообщения (callback), и для отправки нового
    (команда /invite) - см. send_callback_with_background/send_message_with_background
    ниже, оба принимают одинаковые text/reply_markup/parse_mode."""
    candidates = get_invite_collector_candidates()

    if not candidates:
        text = (
            "🎮 *ПРИГЛАШЕНИЕ В ИГРУ*\n━━━━━━━━━━━━━━━━━━━━━━\n\n"
            "❌ Пока нет ни одного зарегистрированного участника с игровым ником/тегом - "
            "некого назначить собирателем."
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="admin_main")]])
        return text, kb

    total_pages = max(1, (len(candidates) + INVITE_PAGE_SIZE - 1) // INVITE_PAGE_SIZE)
    page = max(0, min(page, total_pages - 1))
    chunk = candidates[page * INVITE_PAGE_SIZE: page * INVITE_PAGE_SIZE + INVITE_PAGE_SIZE]

    rows = []
    for p in chunk:
        label = sanitize_text(p.name)
        if p.username:
            label += f" (@{sanitize_text(p.username)})"
        rows.append([InlineKeyboardButton(text=f"👤 {label}", callback_data=f"invcol_pick_{p.user_id}")])

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="◀️", callback_data=f"invcol_page_{page - 1}"))
    if total_pages > 1:
        nav.append(InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop"))
    if (page + 1) * INVITE_PAGE_SIZE < len(candidates):
        nav.append(InlineKeyboardButton(text="▶️", callback_data=f"invcol_page_{page + 1}"))
    if nav:
        rows.append(nav)

    rows.append([InlineKeyboardButton(text="🔍 Поиск по ID или тегу", callback_data="invcol_search")])
    rows.append([InlineKeyboardButton(text="✏️ Ввести ник и тег вручную", callback_data="invcol_manual")])
    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data="admin_main")])

    text = (
        "🎮 *ПРИГЛАШЕНИЕ В ИГРУ*\n━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "*Шаг 1 из 2.* Кто собирает игру (главный по сбору)? Выберите из списка "
        "или найдите по ID/игровому тегу:"
    )
    return text, InlineKeyboardMarkup(inline_keyboard=rows)

async def render_invite_collector_list(callback: CallbackQuery, page: int):
    text, kb = build_invite_collector_list_screen(page)
    await send_callback_with_background(callback, text, reply_markup=kb, parse_mode="Markdown")

async def send_invite_collector_list_new(message: Message, page: int):
    text, kb = build_invite_collector_list_screen(page)
    await send_message_with_background(message, text, reply_markup=kb, parse_mode="Markdown")

def build_invite_collector_confirm_screen(p):
    nick = sanitize_text(p.game_nickname) if p.game_nickname else "_не указан_"
    tag = f"`{sanitize_for_code_span(p.game_tag)}`" if p.game_tag else "_не указан_"
    username = f" (@{sanitize_text(p.username)})" if p.username else ""
    text = (
        "🎮 *ПРИГЛАШЕНИЕ В ИГРУ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"✅ Собиратель: *{sanitize_text(p.name)}*{username}\n"
        f"🆔 ID: `{p.user_id}`\n"
        f"🎮 Ник: {nick}\n"
        f"🏷 Тег: {tag}\n\n"
        "*Шаг 2 из 2.* Нажмите «➡️ Далее», чтобы выбрать, кому разослать эти данные."
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➡️ Далее", callback_data="invcol_next")],
        [InlineKeyboardButton(text="🔄 Выбрать другого", callback_data="admin_invite")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_main")]
    ])
    return text, kb

async def render_invite_collector_confirm(callback: CallbackQuery, p):
    text, kb = build_invite_collector_confirm_screen(p)
    await send_callback_with_background(callback, text, reply_markup=kb, parse_mode="Markdown")

async def send_invite_collector_confirm_new(message: Message, p):
    text, kb = build_invite_collector_confirm_screen(p)
    await send_message_with_background(message, text, reply_markup=kb, parse_mode="Markdown")

@router.callback_query(F.data == "invcol_manual")
async def invcol_manual(callback: CallbackQuery, state: FSMContext):
    """Собиратель вручную - ник и тег вводятся текстом, НЕ сохраняются как
    пользователь бота, действуют только для этой одной рассылки/списка."""
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    await safe_edit_text(
        callback.message,
        "✏️ *СОБИРАТЕЛЬ ВРУЧНУЮ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Не сохраняется как пользователь бота - действует только для этой рассылки.\n\n"
        "Введите игровой никнейм собирателя:",
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_invite_manual_nick)
    await callback.answer()

@router.message(AdminStates.waiting_invite_manual_nick)
async def process_invite_manual_nick(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    nick = message.text.strip() if message.text else ""
    if not nick:
        await message.answer("❌ Введите никнейм:")
        return
    await state.update_data(invite_manual_nick=nick)
    await message.answer("Теперь введите игровой тег собирателя:")
    await state.set_state(AdminStates.waiting_invite_manual_tag)

@router.message(AdminStates.waiting_invite_manual_tag)
async def process_invite_manual_tag(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    tag = message.text.strip() if message.text else ""
    if not tag:
        await message.answer("❌ Введите тег:")
        return

    data = await state.get_data()
    nick = data.get('invite_manual_nick', '')
    synthetic_id = generate_synthetic_user_id()

    await state.update_data(
        invite_collector_id=synthetic_id,
        invite_collector_name=nick,
        invite_collector_username=None,
        invite_collector_nick=nick,
        invite_collector_tag=tag,
    )
    await state.set_state(None)

    tag_line = f"`{sanitize_for_code_span(tag)}`"
    text = (
        "🎮 *ПРИГЛАШЕНИЕ В ИГРУ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"✅ Собиратель (вручную): *{sanitize_text(nick)}*\n"
        f"🏷 Тег: {tag_line}\n\n"
        "*Шаг 2 из 2.* Нажмите «➡️ Далее», чтобы разослать эти данные."
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➡️ Далее", callback_data="invcol_next")],
        [InlineKeyboardButton(text="🔄 Выбрать другого", callback_data="admin_invite")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_main")]
    ])
    await message.answer(text, reply_markup=kb, parse_mode="Markdown")

@router.callback_query(F.data == "admin_invite")
async def admin_invite(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    data = await state.get_data()
    if data.get("invite_collection_slot") not in (1, 2):
        # Entry from other admin panels must not default silently to slot 1.
        await callback.message.answer(
            "🎮 Выберите сбор для отправки приглашений в игру:",
            reply_markup=collection_slot_picker("invite"),
        )
        await callback.answer()
        return
    await state.update_data(invite_collector_id=None, invite_collector_name=None,
                             invite_collector_username=None, invite_collector_nick=None,
                             invite_collector_tag=None, invite_selected=[], invite_page=0)
    await render_invite_collector_list(callback, 0)
    await callback.answer()

@router.message(Command("invite"))
async def cmd_invite_all(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещен")
        return
    await state.clear()
    await prompt_collection_slot(message, "invite")

@router.callback_query(F.data.startswith("invcol_page_"))
async def invcol_page(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    page = int(callback.data[len("invcol_page_"):])
    await state.update_data(invite_page=page)
    await render_invite_collector_list(callback, page)
    await callback.answer()

@router.callback_query(F.data.startswith("invcol_pick_"))
async def invcol_pick(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    picked_id = int(callback.data[len("invcol_pick_"):])
    with Database() as db:
        p = db.get_participant(picked_id)
    if not p:
        await callback.answer("❌ Не найден", show_alert=True)
        return
    await set_invite_collector(state, p)
    await render_invite_collector_confirm(callback, p)
    await callback.answer()

@router.callback_query(F.data == "invcol_search")
async def invcol_search(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    await send_callback_with_background(
        callback,
        "🔍 *ПОИСК СОБИРАТЕЛЯ*\n━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Пришлите числовой ID пользователя или его игровой тег (можно с @ или без):",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="admin_invite")]]),
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_invite_collector_search)
    await callback.answer()

@router.message(AdminStates.waiting_invite_collector_search)
async def process_invite_collector_search(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    query = (message.text or "").strip().lstrip('@')
    if not query:
        await message.answer("❌ Пришлите ID или тег текстом:")
        return

    with Database() as db:
        participants = db.get_all_participants()

    found = None
    if query.isdigit():
        found = next((p for p in participants if p.user_id == int(query)), None)
    if not found:
        found = next((p for p in participants if p.game_tag and p.game_tag.lower() == query.lower()), None)

    if not found:
        await message.answer("❌ Не нашёл никого с таким ID или тегом. Попробуйте ещё раз:")
        return

    await state.set_state(None)
    await set_invite_collector(state, found)
    await send_invite_collector_confirm_new(message, found)

@router.callback_query(F.data == "invcol_next")
async def invcol_next(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    data = await state.get_data()
    if not data.get('invite_collector_id'):
        await callback.answer("❌ Сначала выберите собирателя", show_alert=True)
        return
    await render_invite_send_confirm(callback, data)
    await callback.answer()

async def render_invite_send_confirm(callback: CallbackQuery, data: dict):
    """Шаг 2 из 2 - выбирать получателей вручную не нужно: сообщение с данными
    собирателя уходит автоматически всем, кто сейчас в сборе под ролью донатер,
    спонсор или гость (сам собиратель из рассылки исключается)."""
    collector_id = data.get('invite_collector_id')
    if data.get("invite_collection_slot") == 2:
        with Database() as db:
            candidates = db.get_collection_two_invite_recipients(
                collector_id if isinstance(collector_id, int) and collector_id > 0 else None
            )
        if not candidates:
            await send_callback_with_background(
                callback,
                "🔵 Сбор №2: пока нет подтверждённых участников для приглашений.",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="🔙 Назад", callback_data="admin_main")
                ]]), parse_mode=None,
            )
            return
        counts = {role: sum(p.role == role for p in candidates)
                  for role in ("donat", "ruby", "guest")}
        lines = [
            "🎮 ПРИГЛАШЕНИЕ В ИГРУ — СБОР №2",
            f"👑 Собиратель: {data.get('invite_collector_name') or '?'}",
            f"🎫 Дилеры: {counts['donat']}",
            f"💎 Спонсоры: {counts['ruby']}",
            f"🎲 Гости: {counts['guest']}",
            f"👥 Всего подтверждённых: {len(candidates)}",
            "",
            "Приглашения уйдут только участникам сбора №2.",
        ]
        await send_callback_with_background(
            callback, "\n".join(lines),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=f"📨 Отправить ({len(candidates)})",
                                      callback_data="invsel_send")],
                [InlineKeyboardButton(text="🔄 Другой собиратель", callback_data="admin_invite")],
                [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_main")],
            ]), parse_mode=None,
        )
        return
    candidates = get_invite_recipient_candidates(collector_id)
    collector_name = data.get('invite_collector_name') or '?'

    if not candidates:
        text = "❌ *Некого приглашать*\n\nНет оплативших участников или гостей (кроме собирателя)."
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="admin_main")]])
        await send_callback_with_background(callback, text, reply_markup=kb, parse_mode="Markdown")
        return

    by_role = {}
    for p in candidates:
        by_role[p.role] = by_role.get(p.role, 0) + 1
    role_lines = "\n".join(
        f"{get_role_emoji(role)} {get_role_name(role)}: {count}" for role, count in by_role.items()
    )

    text = (
        "🎮 *ПРИГЛАШЕНИЕ В ИГРУ*\n━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"👑 Собиратель: *{sanitize_text(collector_name)}*\n\n"
        "*Шаг 2 из 2.* Данные собирателя уйдут всем, кто сейчас в сборе "
        f"(донатеры, спонсоры, гости) - выбирать вручную не нужно:\n\n"
        f"{role_lines}\n"
        f"👥 Всего получат: {len(candidates)}"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"📨 Отправить всем ({len(candidates)})", callback_data="invsel_send")],
        [InlineKeyboardButton(text="🔄 Выбрать другого собирателя", callback_data="admin_invite")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_main")]
    ])
    await send_callback_with_background(callback, text, reply_markup=kb, parse_mode="Markdown")

async def send_collector_invite_to_participant(bot, user_id: int, collector: dict, *, collection_slot: int = 1) -> bool:
    """Шлёт участнику данные собирателя (главного по сбору), чтобы добавиться друг
    к другу в друзья в игре, плюс кнопку для входа в игру."""
    try:
        nick = sanitize_text(collector['nick']) if collector.get('nick') else "не указан"
        tag_raw = collector.get('tag') or ''
        tag_line = f"`{sanitize_for_code_span(tag_raw)}`" if tag_raw else "не указан"
        collector_name = sanitize_text(collector.get('name') or '?')
        collector_username = f" (@{sanitize_text(collector['username'])})" if collector.get('username') else ""
        # Собиратель "вручную" (ник+тег, без реального Telegram-аккаунта) -
        # id синтетический (отрицательный, см. generate_synthetic_user_id) -
        # строку с ID в этом случае не показываем, участнику она бесполезна.
        collector_id = collector.get('user_id')
        id_line = f"🆔 ID: `{collector_id}`\n" if collector_id and collector_id > 0 else ""

        message_text = (
            ("🎮 *ПРИГЛАШЕНИЕ В ИГРУ — СБОР №2!*\n" if collection_slot == 2 else "🎮 *ПРИГЛАШЕНИЕ В ИГРУ SCM PARTY!*\n") +
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"👑 Ваш собиратель (главный по сбору): *{collector_name}*{collector_username}\n\n"
            "Добавьте его в друзья в игре или дождитесь, пока добавится он сам - вот его данные:\n"
            f"{id_line}"
            f"🎮 Ник: {nick}\n"
            f"🏷 Тег: {tag_line}\n"
            "_(тег можно скопировать нажатием)_\n\n"
            "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
            "🔥 *Заходите в игру!*"
        )
        keyboard = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=config.GAME_BUTTON_TEXT, url=config.GAME_LINK)]
        ])
        await bot.send_message(resolve_chat_id(user_id), message_text, reply_markup=keyboard, parse_mode="Markdown")
        return True
    except Exception as e:
        logger.error(f"Ошибка отправки приглашения (собиратель) участнику {user_id}: {e}")
        return False

async def send_collection_two_game_invitations(
    callback: CallbackQuery, state: FSMContext, data: dict
):
    """Dispatch only the second collection's confirmed members.

    A persistent DB outbox claims each user BEFORE the external send, so
    repeated callbacks cannot create a second set of invitations.
    """
    if not is_super_admin(callback.from_user.id) or callback.message.chat.type != "private":
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    collector = {
        "user_id": data.get("invite_collector_id"),
        "name": data.get("invite_collector_name"),
        "username": data.get("invite_collector_username"),
        "nick": data.get("invite_collector_nick"),
        "tag": data.get("invite_collector_tag"),
    }
    try:
        with Database() as db:
            batch = db.start_collection_two_game_invites(collector)
            entries = db.get_collection_two_invite_recipients(
                collector["user_id"] if isinstance(collector["user_id"], int)
                and collector["user_id"] > 0 else None
            )
            names = {p.user_id: p.display_name or str(p.user_id) for p in entries}
        pending = [uid for uid in batch["recipients"] if uid not in batch["attempted"]]
    except (ValueError, TypeError, KeyError) as exc:
        await callback.answer(str(exc)[:180], show_alert=True)
        return

    await callback.answer("⏳ Отправляю участникам сбора №2...")
    await send_callback_with_background(
        callback, "⏳ Отправка приглашений участникам сбора №2...", parse_mode=None
    )

    delivered_now = 0
    failed_now = []
    for uid in pending:
        try:
            with Database() as db:
                claimed = db.mark_collection_two_invite_attempt(uid)
            if not claimed:
                continue
            ok = await send_collector_invite_to_participant(
                callback.bot, uid, collector, collection_slot=2
            )
            with Database() as db:
                db.mark_collection_two_invite_attempt(uid, result=ok)
            if ok:
                delivered_now += 1
            else:
                failed_now.append(names.get(uid, str(uid)))
        except Exception:
            logger.exception("Collection 2 game invitation failed for user %s", uid)
            failed_now.append(names.get(uid, str(uid)))

    group_result = "Публикация в топик №2 уже запрошена ранее."
    try:
        with Database() as db:
            post = db.claim_collection_two_game_post()
            if post:
                chat_id, topic_id, final_batch = post
                approved = db.get_collection_two_invite_recipients(
                    collector["user_id"] if isinstance(collector["user_id"], int)
                    and collector["user_id"] > 0 else None
                )
                names_by_role = {
                    role: [e.game_nickname or e.display_name or str(e.user_id)
                           for e in approved if e.role == role
                           and e.user_id in final_batch["recipients"]]
                    for role in ("donat", "ruby", "guest")
                }
                slot = db.get_collection_slot(2)
                time_label = json.loads(slot.settings_json or "{}").get("start_time", "")
        if post:
            lines = ["🔵 СБОР №2 ГОТОВ — ВХОДИМ В ИГРУ!", ""]
            for role, title in (
                ("donat", "🎫 Дилеры"), ("ruby", "💎 Спонсоры"), ("guest", "🎲 Гости")
            ):
                names_for_role = names_by_role[role]
                if names_for_role:
                    lines += [f"{title} ({len(names_for_role)}):"] + [
                        "• " + str(n).replace("\n", " ")[:100] for n in names_for_role
                    ] + [""]
            lines += [
                "━━━━━━━━━━━━━━━━━━━━━━",
                f"👑 Собиратель: {collector['name']}",
                f"🏷 Тег: {collector['tag']}",
            ]
            if time_label:
                lines.append(f"🕐 Время: {time_label}")
            lines.append("Добавьте собирателя в друзья и нажмите кнопку для входа!")
            pages = split_roster_message("\n".join(lines))
            for index, page in enumerate(pages):
                sent = await callback.bot.send_message(
                    chat_id, page, message_thread_id=topic_id,
                    reply_markup=(
                        InlineKeyboardMarkup(inline_keyboard=[[
                            InlineKeyboardButton(text=config.GAME_BUTTON_TEXT,
                                                 url=config.GAME_LINK)
                        ]]) if index == len(pages) - 1 else None
                    ), parse_mode=None,
                )
                if index == len(pages) - 1:
                    with Database() as db:
                        db.record_collection_two_game_post(sent.message_id)
            group_result = "✅ Список и кнопка входа опубликованы только в топике №2."
    except Exception as exc:
        logger.exception("Could not publish collection 2 game-entry message")
        group_result = (
            "⚠️ Публикацию в топик №2 не удалось завершить. "
            "Проверьте группу и права бота; повторная публикация "
            "автоматически заблокирована для защиты от дублей."
        )

    with Database() as db:
        slot = db.get_collection_slot(2)
        current = json.loads(slot.settings_json or "{}").get("game_invitation", {}) if slot else {}
    await state.clear()
    total = len(current.get("recipients", []))
    delivered = len(current.get("delivered", []))
    failed = len(current.get("failed", []))
    unresolved = len(current.get("attempted", [])) - delivered - failed
    summary = (
        f"🎮 Сбор №2 — приглашения\n\n"
        f"📨 Доставлено: {delivered} из {total}\n"
        f"❌ Не доставлено: {failed}\n"
        f"⚠️ Незавершённых попыток: {unresolved}\n"
        f"В этом запуске отправлено: {delivered_now}\n\n"
        f"{group_result}"
    )
    if failed_now:
        summary += "\n\nНе доставлены:\n" + "\n".join(
            "• " + str(name).replace("\n", " ")[:80] for name in failed_now[:10]
        )
    await send_callback_with_background(
        callback, summary,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🔙 В админку", callback_data="admin_main")
        ]]), parse_mode=None,
    )


@router.callback_query(F.data == "invsel_send")
async def invsel_send(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    data = await state.get_data()
    collector_id = data.get('invite_collector_id')
    if not collector_id:
        await callback.answer("❌ Данные потерялись, начните заново", show_alert=True)
        return
    if data.get("invite_collection_slot") == 2:
        await send_collection_two_game_invitations(callback, state, data)
        return

    candidates = get_invite_recipient_candidates(collector_id)
    if not candidates:
        await callback.answer("❌ Некого приглашать", show_alert=True)
        return

    collector = {
        'user_id': collector_id,
        'name': data.get('invite_collector_name'),
        'username': data.get('invite_collector_username'),
        'nick': data.get('invite_collector_nick'),
        'tag': data.get('invite_collector_tag'),
    }

    # Тот же фикс, что и в admin_auto_mode_confirm/announce_publish/usercol -
    # отвечаем на callback СРАЗУ, до цикла рассылки приглашений (иначе при
    # большом числе получателей callback query успевает протухнуть).
    await callback.answer("⏳ Отправляю приглашения...")
    await send_callback_with_background(callback, "⏳ *Отправка приглашений...*", parse_mode="Markdown")

    recipient_ids = [p.user_id for p in candidates]
    recipient_names = {p.user_id: p.name for p in candidates}

    success_count = 0
    failed_names = []
    for uid in recipient_ids:
        ok = await send_collector_invite_to_participant(callback.bot, uid, collector)
        if ok:
            success_count += 1
            with Database() as db:
                db.update_participant(uid, {'invite_sent': True})
        else:
            failed_names.append(recipient_names.get(uid, str(uid)))
        # Дублируем тем же приглашением в личные уведомления самого Clicker -
        # если участник туда не заходил, ok выше (Telegram) уже сработал, это
        # дополнительный канал, поэтому пробуем всегда, независимо от ok.

    await state.clear()

    # Готовый список с кнопкой "Войти в игру" - отдельным новым сообщением в
    # группу (тема приветствия/анонса), а не в то же сообщение анонса.
    welcome_chat_id = get_welcome_chat_id()
    if welcome_chat_id:
        with Database() as db:
            eligible = db.get_eligible_participants()
            party_time = db.get_setting('party_time', '')
        donat_names = [sanitize_text(p.name) for p in eligible if p.role == ParticipantRole.DONAT]
        ruby_names = [sanitize_text(p.name) for p in eligible if p.role == ParticipantRole.RUBY]
        guest_names = [sanitize_text(p.name) for p in eligible if p.role == ParticipantRole.GUEST]

        def fmt_names(names):
            return "\n".join(f"• {n}" for n in names) if names else "_никого_"

        collector_name = sanitize_text(collector['name'] or '?')
        collector_tag_line = f"`{sanitize_for_code_span(collector['tag'])}`" if collector.get('tag') else "не указан"

        lines = [
            "🎮 *СБОР ГОТОВ - ВХОДИМ В ИГРУ!*",
            "━━━━━━━━━━━━━━━━━━━━━━",
            "",
        ]

        # Пустые роли (0 человек) не показываем - если сбор был только для
        # спонсоров ("алмазы"), например, незачем писать "Донатеры (0): никого".
        if donat_names:
            lines += [f"💰 *Донатеры ({len(donat_names)}):*", fmt_names(donat_names), ""]
        if ruby_names:
            lines += [f"💎 *Спонсоры ({len(ruby_names)}):*", fmt_names(ruby_names), ""]
        if guest_names:
            lines += [f"🎲 *Гости ({len(guest_names)}):*", fmt_names(guest_names), ""]

        # Собиратель/тег/время - только ВНИЗУ, после списка (не наверху) - если
        # список длинный, не всем удобно скроллить обратно наверх, чтобы найти,
        # кого добавлять в друзья и во сколько заходить.
        lines += [
            "━━━━━━━━━━━━━━━━━━━━━━",
            f"👑 Собиратель: *{collector_name}*",
            f"🏷 Тег: {collector_tag_line}",
        ]
        if party_time:
            lines.append(f"🕐 Время: *{party_time}*")
        lines.append("Если его нет у вас в друзьях - добавьте в друзья в игре!")
        group_text = "\n".join(lines)
        try:
            await callback.bot.send_message(
                welcome_chat_id, group_text,
                message_thread_id=get_welcome_topic_id(),
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text=config.GAME_BUTTON_TEXT, url=config.GAME_LINK)]
                ]),
                parse_mode="Markdown"
            )
            # Сбор закроется через 5 минут после этого сообщения (не по
            # заранее заданному времени party_time) - см. close_collection_after_invite.
            asyncio.create_task(close_collection_after_invite(callback.bot))
        except Exception as e:
            logger.warning(f"Не удалось опубликовать готовый список с кнопкой Войти в игру в группу: {e}")

    result_text = (
        "✅ *ПРИГЛАШЕНИЯ ОТПРАВЛЕНЫ!*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"👑 Собиратель: {sanitize_text(collector['name'] or '?')}\n"
        f"📨 Доставлено: {success_count} из {len(recipient_ids)}\n"
    )
    if failed_names:
        result_text += "\n❌ *Не удалось отправить:*\n" + "\n".join(f"• {sanitize_text(n)}" for n in failed_names[:10])
        if len(failed_names) > 10:
            result_text += f"\n• ... и ещё {len(failed_names) - 10}"

    await send_callback_with_background(
        callback, result_text,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 В админку", callback_data="admin_main")]]),
        parse_mode="Markdown"
    )
# ===== АДМИН: ЗАВЕРШЕНИЕ (проверка -> встреча -> подтверждения -> игра) =====

@router.callback_query(F.data == "admin_complete")
async def admin_complete(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    a, b = random.randint(1, 9), random.randint(1, 9)
    await state.update_data(complete_captcha_answer=a + b)
    await send_callback_with_background(
        callback,
        "🎯 *ЗАВЕРШИТЬ СБОР*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Это серьёзное действие, поэтому сначала небольшая проверка "
        "(чтобы не завершить сбор случайным нажатием).\n\n"
        f"Решите пример: *{a} + {b} = ?*\n\nВведите ответ числом:",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="admin_main")]]
        ),
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_complete_captcha)
    await callback.answer()

@router.message(AdminStates.waiting_complete_captcha)
async def process_complete_captcha(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return

    data = await state.get_data()
    expected = data.get('complete_captcha_answer')
    answer = validate_input(message.text.strip() if message.text else "", -1000, 1000)

    if answer is None or answer != expected:
        await message.answer("❌ Неверно. Отменено - если хотели завершить сбор, нажмите кнопку ещё раз.")
        await state.clear()
        return

    await state.clear()
    warn_msg = await message.answer(
        "⚠️⚠️⚠️ *ВЫ ТОЧНО ХОТИТЕ ЗАВЕРШИТЬ СБОР?!* ⚠️⚠️⚠️\n\n"
        "*ИГРА ЗАКОНЧЕНА ИЛИ ВСЁ-ТАКИ НЕТ?*\n\n"
        "Всем подходящим участникам уйдёт прощальное сообщение, сбор и набор "
        "участников закроется, и все (донатеры/спонсоры/гости) вернутся "
        "в «⏳ Ожидают выбора роли» - ждём следующий набор.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ ДА, ЗАВЕРШИТЬ", callback_data="admin_complete_really")],
            [InlineKeyboardButton(text="❌ Нет, вернуться в меню", callback_data="admin_main")]
        ]),
        parse_mode="Markdown"
    )
    with Database() as db:
        db.set_setting(f'complete_flow_msgs_{message.from_user.id}', str(warn_msg.message_id))

@router.callback_query(F.data == "admin_complete_really")
async def admin_complete_really(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    await show_complete_verify_list(callback.message)
    await callback.answer()

async def show_complete_verify_list(message: Message):
    with Database() as db:
        eligible = db.get_eligible_participants()

    if len(eligible) < 1:
        await message.answer(
            "⚠️ *Нет подтверждённых участников*\n\n"
            "Донатеров, спонсоров или гостей пока нет.",
            reply_markup=Keyboards.admin_back(),
            parse_mode="Markdown"
        )
        return

    donat = [p for p in eligible if p.role == ParticipantRole.DONAT]
    ruby = [p for p in eligible if p.role == ParticipantRole.RUBY]
    guests = [p for p in eligible if p.role == ParticipantRole.GUEST]

    text = (
        "🎯 *ПРОВЕРКА СПИСКА ПЕРЕД ЗАВЕРШЕНИЕМ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
    )
    if donat:
        text += "💰 *Донатеры:*\n"
        for i, p in enumerate(donat, 1):
            text += f"{i}. {sanitize_text(p.name)} ({sanitize_text(p.game_nickname)})\n"
        text += "\n"
    if ruby:
        text += "💎 *Спонсоры:*\n"
        for i, p in enumerate(ruby, 1):
            text += f"{i}. {sanitize_text(p.name)} ({sanitize_text(p.game_nickname)})\n"
        text += "\n"
    if guests:
        text += "🎲 *Гости:*\n"
        for i, p in enumerate(guests, 1):
            text += f"{i}. {sanitize_text(p.name)} ({sanitize_text(p.game_nickname)})\n"
        text += "\n"

    text += "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
    text += f"👥 Всего: {len(eligible)}\n\n"
    text += "Сверьте список. Если всё верно - нажмите «Далее»."

    sent = await message.answer(
        text,
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="✅ Завершить", callback_data="complete_finalize")],
                [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_main")]
            ]
        ),
        parse_mode="Markdown"
    )
    with Database() as db:
        key = f'complete_flow_msgs_{message.from_user.id}'
        existing = db.get_setting(key, '')
        combined = f"{existing},{sent.message_id}" if existing else str(sent.message_id)
        db.set_setting(key, combined)

def build_compact_snapshot_text(entries: list, title: str) -> str:
    """Компактный снимок состава сбора (ник | тег - количество) на момент
    завершения/закрытия - на крайний случай, если админ просто нажал
    "Завершить"/"Закрыть" и дальше не заморачивался с отдельными списками.
    entries - список dict с ключами role/name/nickname/tag/tickets/ruby_amount.
    Строится ДО сброса участников в PENDING, пока данные ещё не потеряны."""
    donat = [e for e in entries if e['role'] == ParticipantRole.DONAT]
    ruby = [e for e in entries if e['role'] == ParticipantRole.RUBY]
    guests = [e for e in entries if e['role'] == ParticipantRole.GUEST]

    def player_line(i: int, e: dict, amount: str = None) -> str:
        name_bits = []
        if e.get('nickname'):
            name_bits.append(sanitize_text(e['nickname']))
        if e.get('tag'):
            name_bits.append(sanitize_text(e['tag']))
        if not name_bits:
            name_bits.append(sanitize_text(e['name']))
        line = f"{i}. " + " | ".join(name_bits)
        if amount:
            line += f" — {amount}"
        return line

    text = f"📋 *{title}*\n"
    text += "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n\n"
    if not (donat or ruby or guests):
        text += "_Никого не было в сборе._"
        return text

    if donat:
        text += "💰 *Дилеры:*\n\n"
        for i, e in enumerate(donat, 1):
            text += player_line(i, e, f"🎫 {e['tickets']}") + "\n"
        text += "\n"
    if ruby:
        text += "💎 *Спонсоры:*\n\n"
        for i, e in enumerate(ruby, 1):
            text += player_line(i, e, f"💎 {e['ruby_amount']}") + "\n"
        text += "\n"
    if guests:
        text += "🎲 *Гости:*\n\n"
        for i, e in enumerate(guests, 1):
            text += player_line(i, e) + "\n"
        text += "\n"
    text += "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    return text

@router.callback_query(F.data == "complete_finalize")
async def complete_finalize(callback: CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    await callback.answer("⏳ Завершаю сбор, это может занять время...")

    with Database() as db:
        eligible = db.get_eligible_participants()
        cleared_pending_guest_flags = db.clear_pending_guest_flags()
        db.set_setting('plus_guest_extra_slots', '0')  # разовая добавка мест за баллы - только на ТЕКУЩИЙ сбор, сбрасывается при закрытии
        # Забираем то, что понадобится ниже, СЕЙЧАС, пока сессия ещё открыта -
        # reset_stats() коммитит изменения в этой же сессии, и после коммита
        # SQLAlchemy "протухает" уже загруженные объекты (expire_on_commit),
        # так что после выхода из "with" читать p.user_id напрямую уже нельзя.
        eligible_info = [(p.user_id, p.role, p.name, p.username, p.tickets, p.ruby_amount) for p in eligible]
        eligible_count = len(eligible_info)
        # Отдельно, с ником/тегом - для компактного снимка на крайний случай
        # (см. build_compact_snapshot_text ниже), чтобы не трогать все места,
        # которые уже распаковывают eligible_info как 6-элементный тюпл.
        snapshot_entries = [
            {'role': p.role, 'name': p.name, 'nickname': p.game_nickname,
             'tag': p.game_tag, 'tickets': p.tickets, 'ruby_amount': p.ruby_amount}
            for p in eligible
        ]

        # Рейтинг/бейджи и "История участия" - засчитываем участие ТОЛЬКО тут,
        # при настоящем завершении сбора (не при досрочном "⏸ Закрыть сбор").
        # БАГ, который это чинит: раньше запись в историю добавлялась при
        # КАЖДОМ подтверждении чека - в том числе при докупке билетов/рубинов
        # (participant.tickets копится, +=, а не перезаписывается) - из-за
        # этого за один и тот же сбор в истории плодились дубли "Донатер" на
        # каждую отдельную покупку вместо одной записи с итоговым количеством.
        event_name = config.PARTY_TITLE
        event_date = get_party_date()
        for uid, role, name, username, tickets, ruby_amount in eligible_info:
            spent_amount = tickets if role == ParticipantRole.DONAT else ruby_amount if role == ParticipantRole.RUBY else 0
            db.increment_badge_stats(uid, name, username, role, amount=spent_amount)
            db.add_participation_history({
                'user_id': uid,
                'event_name': event_name,
                'event_date': event_date,
                'role': role,
                'tickets': tickets,
                'ruby_amount': ruby_amount,
                'status': 'active'
            })

        db.create_backup("Авто: перед завершением сбора (🎯 Завершить сбор)")

        # БАГ, который это чинит: раньше здесь не было сброса участников обратно
        # в PENDING (в отличие от "⏸ Закрыть сбор", где этот цикл есть) - роль/
        # билеты/рубины/оплата так и оставались висеть на донатерах/спонсорах/
        # гостях прошлого сбора навсегда, хотя сообщение админу утверждало "все
        # участники сброшены в ожидание". На следующем сборе такие участники не
        # могли зарегистрироваться заново (can_assign_role требует role == PENDING).
        for uid, role, name, username, tickets, ruby_amount in eligible_info:
            db.reset_participant_to_pending(uid)

        db.reset_stats()
        db.set_setting('collection_open', '0')
        mark_collection_closed_early(db)

        # "🎯 Завершить сбор" - это осознанное подтверждение админом, что вечеринка
        # СОСТОЯЛАСЬ. Раньше "Количество вечеринок" было чисто ручной настройкой,
        # которую никто не увеличивал автоматически - число расходилось с реальным
        # счётом (например, показывало 102 вместо фактических 64). Теперь считаем
        # автоматически: +1 к счётчику при каждом настоящем завершении сбора.
        # "⏸ Закрыть сбор" (досрочная отмена) и авто-закрытие вотчдогом сюда
        # намеренно НЕ включены - это не полноценное "вечеринка состоялась".
        try:
            new_party_count = int(db.get_setting('party_count', '51')) + 1
        except ValueError:
            new_party_count = 52
        db.set_setting('party_count', str(new_party_count))

    farewell_text = "🥰 *До следующих сборов!*\n\nСпасибо, что выбрали нашего бота."

    sent_count = 0
    for user_id, _role, _name, _username, _tickets, _ruby in eligible_info:
        ok = await safe_send_message(callback.bot, resolve_chat_id(user_id), farewell_text, parse_mode="Markdown")
        if ok:
            sent_count += 1
        await asyncio.sleep(0.05)

    await safe_edit_text(
        callback.message,
        f"✅ *Сбор завершён!*\n\nСообщение отправлено {sent_count} из {eligible_count} участников.\n\n"
        "Сбор закрыт, все участники сброшены в ожидание - ждём следующий набор.\n\n"
        f"🕺 Количество вечеринок: {new_party_count} (посчитано автоматически)",
        parse_mode="Markdown"
    )

    # На крайний случай - если админ просто нажал "Завершить" и дальше не
    # заходил ни в "Финальный список", ни в "Компактный список" - присылаем
    # снимок состава сбора отдельным сообщением, пока данные ещё под рукой
    # (после сброса в PENDING их так просто уже не собрать).
    try:
        await callback.bot.send_message(
            callback.from_user.id,
            build_compact_snapshot_text(snapshot_entries, "СОСТАВ ЗАВЕРШЁННОГО СБОРА"),
            parse_mode="Markdown"
        )
    except Exception as e:
        logger.warning(f"Не удалось отправить компактный снимок сбора после завершения: {e}")

    # Чистим промежуточные сообщения этого флоу (капча, предупреждение) - кроме
    # текущего, которое мы только что отредактировали в финальный результат выше.
    admin_id = callback.from_user.id
    with Database() as db:
        key = f'complete_flow_msgs_{admin_id}'
        stored_ids_str = db.get_setting(key, '')
        db.set_setting(key, '')
    if stored_ids_str:
        for mid_str in stored_ids_str.split(','):
            try:
                mid = int(mid_str)
            except ValueError:
                continue
            if mid == callback.message.message_id:
                continue
            try:
                await callback.bot.delete_message(callback.message.chat.id, mid)
            except Exception:
                pass

    # По завершению сбора ВСЕ участники (донатеры/спонсоры/гости) возвращаются
    # в "Ожидают выбора роли" - они уже получили прощальное сообщение выше, но
    # в базе больше не числятся оплатившими/гостями, чтобы список был чистым
    # к следующему набору.
    if eligible_info:
        with Database() as db:
            for uid, _role, _name, _username, _tickets, _ruby in eligible_info:
                db.reset_participant_to_pending(uid)
        await update_party_slots_message(callback.bot)

@router.callback_query(F.data.startswith("premcur_pick_"))
async def premcur_pick(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    target_id = int(callback.data[len("premcur_pick_"):])
    with Database() as db:
        p = db.get_participant(target_id)
    if not p:
        await callback.answer("❌ Участник не найден в базе", show_alert=True)
        return
    await state.update_data(premcur_target_id=p.user_id, premcur_target_name=p.name)
    await premcur_ask_role(callback.message, state)
    await callback.answer()

@router.callback_query(F.data == "premcur_bytag")
async def premcur_bytag(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    await safe_edit_text(
        callback.message,
        "✏️ *Введите игровой тег участника:*",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="admin_manage_users")]]),
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_addcol_tag)
    await callback.answer()

@router.message(AdminStates.waiting_addcol_tag)
async def process_addcol_tag(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    tag = message.text.strip()
    with Database() as db:
        p = db.get_participant_by_tag(tag)
    if not p:
        await message.answer(f"❌ Участник с тегом «{sanitize_text(tag)}» не найден. Введите тег ещё раз:", parse_mode="Markdown")
        return
    await state.update_data(premcur_target_id=p.user_id, premcur_target_name=p.name)
    await premcur_ask_role(message, state)

async def premcur_ask_role(message: Message, state: FSMContext):
    await message.answer(
        "🎭 Какую роль назначить в этом сборе?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="💰 Дилер (донатер)", callback_data="premcurrole_donat")],
            [InlineKeyboardButton(text="💎 Спонсор", callback_data="premcurrole_ruby")],
        ])
    )

@router.callback_query(F.data.startswith("premcurrole_"))
async def premcur_pick_role(callback: CallbackQuery, state: FSMContext):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    role_pref = callback.data[len("premcurrole_"):]
    await state.update_data(premcur_role=role_pref)
    unit = "билетов" if role_pref == 'donat' else "алмазов"
    await safe_edit_text(
        callback.message,
        f"🔢 Сколько {unit} указать? Введите число:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="admin_manage_users")]])
    )
    await state.set_state(AdminStates.waiting_addcol_amount)
    await callback.answer()

@router.message(AdminStates.waiting_addcol_amount)
async def process_addcol_amount(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    amount = validate_input(message.text.strip() if message.text else "", 1, 100000)
    if amount is None:
        await message.answer("❌ Введите положительное число:")
        return

    data = await state.get_data()
    target_id = data['premcur_target_id']
    target_name = data.get('premcur_target_name', '?')
    role_pref = data['premcur_role']
    role = ParticipantRole.DONAT if role_pref == 'donat' else ParticipantRole.RUBY

    updates = {'role': role, 'paid': True, 'receipt_status': 'confirmed'}
    if role_pref == 'donat':
        updates['tickets'] = amount
        updates['total_price'] = amount * get_price_per_ticket()
        updates['ruby_amount'] = 0
    else:
        updates['ruby_amount'] = amount
        updates['tickets'] = 0
        updates['total_price'] = 0

    with Database() as db:
        db.update_participant(target_id, updates)

    await state.clear()
    await message.answer(
        f"✅ *Готово!* {sanitize_text(target_name)} добавлен(а) в текущий сбор "
        f"({role_pref_label(role_pref)}, {amount}).",
        parse_mode="Markdown"
    )
    try:
        await message.bot.send_message(
            resolve_chat_id(target_id),
            "🎉 *Вы в списке участников SCM Party!*\n\n"
            f"📌 Роль: {role_pref_label(role_pref)}\n"
            "Ждите время начала - как обычно, придёт напоминание за 30 минут.",
            parse_mode="Markdown"
        )
    except Exception as e:
        logger.warning(f"Не удалось уведомить {target_id} о добавлении в сбор: {e}")
    await update_party_slots_message(message.bot)
    await maybe_trigger_auto_randomizer(message.bot)
    await show_admin_panel(message)

# Хэш пароля подтверждения для "🔄 Сброс SCM" - сам пароль нигде в коде не хранится
# в открытом виде, сравнивается только хэш введённого текста с этим значением.
RESET_PASSWORD_HASH = "192179bdba69e7054d971661f2e7150495412bf2eb7f048535ad85b2464e11e4"

@router.callback_query(F.data == "admin_reset")
async def admin_reset_party(callback: CallbackQuery, state: FSMContext):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    await send_callback_with_background(callback, 
        "⚠️ *ВНИМАНИЕ! СБРОС SCM PARTY* ⚠️\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Вы уверены, что хотите сбросить все данные?\n\n"
        "🚫 *Это действие НЕЛЬЗЯ будет отменить!*\n\n"
        "Будут удалены:\n"
        "• ❌ Все участники\n"
        "• ❌ Все гости\n"
        "• ❌ Статистика\n"
        "• ❌ История\n\n"
        "Для подтверждения введите пароль:",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="admin_danger_zone")]]
        ),
        parse_mode="Markdown"
    )
    await state.set_state(AdminStates.waiting_reset_password)
    await callback.answer()

@router.message(AdminStates.waiting_reset_password)
async def process_reset_password(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        return

    entered = message.text.strip() if message.text else ""
    entered_hash = hashlib.sha256(entered.encode()).hexdigest()

    if entered_hash != RESET_PASSWORD_HASH:
        await message.answer(
            "❌ Неверный пароль. Сброс отменён - если хотели сбросить, "
            "нажмите «🔄 Сброс SCM» ещё раз."
        )
        await state.clear()
        return

    await state.clear()

    with Database() as db:
        db.create_backup("Авто: перед полным сбросом SCM")
        db.clear_all_participants()
        db.reset_stats()

    temp_data.clear()

    await message.answer(
        "✅ *SCM PARTY УСПЕШНО СБРОШЕНА* ✅\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Все данные очищены.\n"
        "Можно начинать заново! 🚀",
        reply_markup=Keyboards.admin_back(),
        parse_mode="Markdown"
    )

# ===== "СУПЕР АДМИН ПАНЕЛЬ" / БЭКАПЫ =====

@router.callback_query(F.data == "admin_danger_zone")
async def admin_danger_zone(callback: CallbackQuery):
    """Целевая точка "Назад" у экранов внутри "Супер админ панель" (Бэкапы, Экспорт SCM,
    Привязка к группе, Рассылка обновлений, Сброс SCM) - как и остальные
    подобные точки (admin_manage_scm, admin_edit_thresholds, admin_edit_payment,
    admin_topup_start), убирает инлайн-клавиатуру у старого сообщения и
    открывает reply-версию снизу, вместо повторного показа дублирующего
    инлайн-меню поверх уже видимой reply-клавиатуры."""
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    real_user_id = callback.from_user.id
    sent = await callback.message.answer(
        build_danger_zone_menu_text(),
        reply_markup=Keyboards.admin_danger_zone_reply(is_super_admin(real_user_id)),
        parse_mode="Markdown"
    )
    await clear_previous_tab_after(callback.message, real_user_id, sent.message_id)
    await callback.answer()

def build_update_broadcast_view() -> tuple:
    with Database() as db:
        saved_text = db.get_setting('update_broadcast_text', '')
        saved_photo = db.get_setting('update_broadcast_photo', '')
        saved_video = db.get_setting('update_broadcast_video', '')
        saved_document = db.get_setting('update_broadcast_document', '')
        pending_count = len([p for p in db.get_participants_by_role(ParticipantRole.PENDING) if not is_synthetic_no_id(p.user_id)])

    nickname_chat_id = get_nickname_chat_id()
    group_note = "и в тему «Ники и теги»" if nickname_chat_id else "_(тема «Ники и теги» не привязана - уйдёт только в личку)_"
    body = saved_text if saved_text else "_текст ещё не задан_"
    media_note = ""
    if saved_photo:
        media_note = "\n🖼 Приложено фото"
    elif saved_video:
        media_note = "\n🎬 Приложено видео"
    elif saved_document:
        media_note = "\n📎 Приложен файл"

    text = (
        "🔄 *РАССЫЛКА ОБНОВЛЕНИЙ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"{body}{media_note}\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        f"При отправке уйдёт {pending_count} чел. из «Ожидают выбора роли» {group_note}."
    )

    rows = [[InlineKeyboardButton(text="✏️ Редактировать", callback_data="admin_update_broadcast_edit")]]
    if saved_text or saved_photo or saved_video or saved_document:
        rows.append([InlineKeyboardButton(text="📤 Отправить", callback_data="admin_update_broadcast_send")])
    rows.append([InlineKeyboardButton(text="🔙 Назад", callback_data="admin_danger_zone")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)

@router.callback_query(F.data == "admin_update_broadcast")
async def admin_update_broadcast(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    text, keyboard = build_update_broadcast_view()
    try:
        await send_callback_with_background(callback, text, reply_markup=keyboard, parse_mode="Markdown")
    except Exception:
        await send_callback_with_background(callback, text, reply_markup=keyboard)
    await callback.answer()

@router.callback_query(F.data == "admin_update_broadcast_edit")
async def admin_update_broadcast_edit(callback: CallbackQuery, state: FSMContext):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    await send_callback_with_background(
        callback,
        "✏️ *Введите текст рассылки обновлений*\n\n"
        "Поддерживается Markdown-разметка, либо пришлите фото/видео/файл с "
        "подписью. Текст (и медиа) сохранится - отправите, когда будете "
        "готовы (кнопкой «📤 Отправить»), можно не сразу.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="admin_update_broadcast")]]
        ),
        parse_mode="Markdown"
    )
    # Как и в обычной "Рассылке" - запоминаем id сообщения-приглашения, чтобы
    # удалить его вместе с собственным сообщением админа после сохранения
    # текста (см. process_update_broadcast_edit).
    if callback.message:
        await state.update_data(update_broadcast_prompt_msg_id=callback.message.message_id)
    await state.set_state(AdminStates.waiting_update_broadcast_text)
    await callback.answer()

async def _finish_update_broadcast_edit(message: Message, state: FSMContext, text: str,
                                         photo: str = None, video: str = None, document: str = None):
    """Общий хвост для всех 4 вариантов ввода (текст/фото/видео/файл) -
    сохраняет в settings (не в FSM state, в отличие от обычной "Рассылки" -
    этот текст должен переживать перезапуск бота между "сохранить" и
    "отправить"), чистит черновик и возвращает на экран рассылки обновлений
    вместо корня админ-панели (это чинит старый баг - см. ниже)."""
    with Database() as db:
        db.set_setting('update_broadcast_text', text)
        db.set_setting('update_broadcast_photo', photo or '')
        db.set_setting('update_broadcast_video', video or '')
        db.set_setting('update_broadcast_document', document or '')

    data = await state.get_data()
    prompt_msg_id = data.get('update_broadcast_prompt_msg_id')
    await state.clear()

    # БАГ, который это чинит: раньше после сохранения текста бот бросал
    # админа сразу в корень админ-панели (show_admin_panel) вместо возврата
    # на сам экран "Рассылка обновлений" - приходилось заново идти
    # Супер админ панель -> Рассылка обновлений, чтобы увидеть сохранённый текст и
    # кнопку "Отправить". Заодно удаляем сообщение-приглашение и собственное
    # сообщение админа с текстом/медиа - иначе оба остаются висеть в чате.
    if prompt_msg_id:
        try:
            await message.bot.delete_message(message.chat.id, prompt_msg_id)
        except Exception:
            pass
    view_text, keyboard = build_update_broadcast_view()
    # БАГ, который это чинит: текст рассылки - произвольный ввод админа, а не
    # заранее подготовленный текст бота. Одиночная "*" без пары (как в "*ник")
    # ломает parse_mode="Markdown" - Telegram не может распарсить разметку, и
    # это падало необработанным исключением прямо здесь, хотя сам текст к
    # этому моменту уже сохранён в базу (db.set_setting выше отработал) -
    # админ видел "Произошла ошибка" и терялся, думая что черновик пропал.
    # Тот же fallback, что уже есть в соседней admin_update_broadcast.
    try:
        await message.answer(view_text, reply_markup=keyboard, parse_mode="Markdown")
    except Exception:
        await message.answer(view_text, reply_markup=keyboard)
    try:
        await message.bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

@router.message(AdminStates.waiting_update_broadcast_text, F.photo)
async def process_update_broadcast_photo(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещён")
        return
    await _finish_update_broadcast_edit(
        message, state,
        text=message.caption.strip() if message.caption else "",
        photo=message.photo[-1].file_id
    )

@router.message(AdminStates.waiting_update_broadcast_text, F.video)
async def process_update_broadcast_video(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещён")
        return
    await _finish_update_broadcast_edit(
        message, state,
        text=message.caption.strip() if message.caption else "",
        video=message.video.file_id
    )

@router.message(AdminStates.waiting_update_broadcast_text, F.document)
async def process_update_broadcast_document(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещён")
        return
    await _finish_update_broadcast_edit(
        message, state,
        text=message.caption.strip() if message.caption else "",
        document=message.document.file_id
    )

@router.message(AdminStates.waiting_update_broadcast_text)
async def process_update_broadcast_edit(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        await message.answer("⛔ Доступ запрещён")
        return

    new_text = message.text.strip() if message.text else ""
    if not new_text:
        await message.answer("❌ Текст не может быть пустым, либо пришлите фото/видео/файл с подписью. Попробуйте ещё раз:")
        return

    await _finish_update_broadcast_edit(message, state, text=new_text)

@router.callback_query(F.data == "admin_update_broadcast_send")
async def admin_update_broadcast_send(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    with Database() as db:
        saved_text = db.get_setting('update_broadcast_text', '')
        saved_photo = db.get_setting('update_broadcast_photo', '') or None
        saved_video = db.get_setting('update_broadcast_video', '') or None
        saved_document = db.get_setting('update_broadcast_document', '') or None
    if not saved_text and not saved_photo and not saved_video and not saved_document:
        await callback.answer("❌ Сначала введите текст через «✏️ Редактировать»", show_alert=True)
        return

    await callback.answer("⏳ Рассылка начата, это может занять время...")
    await safe_edit_text(callback.message, "⏳ *Рассылка обновления отправляется...*", parse_mode="Markdown")

    with Database() as db:
        pending_ids = [
            p.user_id for p in db.get_participants_by_role(ParticipantRole.PENDING)
            if not is_synthetic_no_id(p.user_id)
        ]

    sent_count = 0
    for uid in pending_ids:
        ok = await send_broadcast_message(
            callback.bot, resolve_chat_id(uid), saved_text,
            photo=saved_photo, video=saved_video, document=saved_document
        )
        if ok:
            sent_count += 1
        await asyncio.sleep(0.05)

    # БАГ, который это чинит: раньше "Рассылка обновлений" дублировалась ещё
    # и в основную группу (приветственный топик), и в отдельный закреплённый
    # pin-топик - для этой конкретной рассылки это было лишним и путало (её
    # аудитория - именно пользователи бота, а не вся группа целиком). Теперь
    # второй адресат - тема "Ники и теги", а не группа/pin-топик (те остались
    # только у обычной "📣 Рассылка").
    topic_sent = False
    nickname_chat_id = get_nickname_chat_id()
    if nickname_chat_id:
        topic_sent = await send_broadcast_message(
            callback.bot, nickname_chat_id, saved_text,
            photo=saved_photo, video=saved_video, document=saved_document,
            message_thread_id=get_nickname_topic_id()
        )

    result_text = (
        "✅ *РАССЫЛКА ОБНОВЛЕНИЯ ОТПРАВЛЕНА!*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"👥 В личку: {sent_count} из {len(pending_ids)}\n"
        f"📌 В тему «Ники и теги»: {'✅ отправлено' if topic_sent else '❌ не отправлено (тема не настроена или ошибка)'}"
    )
    await safe_edit_text(
        callback.message, result_text,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="admin_danger_zone")]]),
        parse_mode="Markdown"
    )

def format_backup_label(b) -> str:
    when = b.created_at.strftime("%d.%m %H:%M") if b.created_at else "?"
    label = b.label or "Ручной бэкап"
    try:
        count = len(json.loads(b.data_json))
    except Exception:
        count = "?"
    return f"#{b.id} · {when} · {label} · {count} чел."

@router.callback_query(F.data == "admin_backups")
async def admin_backups(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    with Database() as db:
        backups = db.get_backups()

    text = (
        "💾 *БЭКАПЫ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Выберите бэкап, чтобы посмотреть его или восстановить."
    )
    rows = [[InlineKeyboardButton(text="➕ Создать бэкап сейчас", callback_data="admin_backup_create")]]
    for b in backups:
        rows.append([InlineKeyboardButton(text=format_backup_label(b), callback_data=f"admin_backup_view_{b.id}")])
    rows.append([InlineKeyboardButton(text="🔙 Назад", callback_data="admin_danger_zone")])

    await send_callback_with_background(callback, text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="Markdown")
    await callback.answer()

@router.callback_query(F.data == "admin_backup_create")
async def admin_backup_create(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    with Database() as db:
        backup = db.create_backup("Ручной бэкап")

    await callback.answer(f"✅ Бэкап #{backup.id} создан")
    await admin_backups(callback)

@router.callback_query(F.data.startswith("admin_backup_view_"))
async def admin_backup_view(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    backup_id = int(callback.data[len("admin_backup_view_"):])
    with Database() as db:
        backup = db.get_backup(backup_id)

    if not backup:
        await callback.answer("❌ Бэкап не найден", show_alert=True)
        return

    snapshot = json.loads(backup.data_json)
    when = backup.created_at.strftime("%d.%m.%Y %H:%M") if backup.created_at else "?"

    text = (
        f"💾 *БЭКАП #{backup.id}*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🕐 {when}\n"
        f"📝 {backup.label or 'Ручной бэкап'}\n"
        f"👥 Всего в снимке: {len(snapshot)}\n\n"
    )
    for role_key, role_label, emoji in (
        ('donat', 'Донатеры', '💰'), ('ruby', 'Спонсоры', '💎'), ('guest', 'Гости', '🎲')
    ):
        items = [s for s in snapshot if s.get('role') == role_key]
        if not items:
            continue
        text += f"{emoji} *{role_label} ({len(items)}):*\n"
        for s in items[:15]:
            amount = f"{s.get('tickets', 0)} билетов" if role_key == 'donat' else (
                f"{s.get('ruby_amount', 0)} 💎" if role_key == 'ruby' else ""
            )
            text += f"• {sanitize_text(s.get('name') or '?')}"
            if amount:
                text += f" - {amount}"
            text += "\n"
        if len(items) > 15:
            text += f"...и ещё {len(items) - 15}\n"
        text += "\n"

    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="♻️ Восстановить этот бэкап", callback_data=f"admin_backup_restore_{backup.id}")],
        [InlineKeyboardButton(text="🔙 Назад к списку", callback_data="admin_backups")]
    ])
    await send_long_text(callback.message, text)
    await callback.message.answer("👆 Данные бэкапа выше", reply_markup=keyboard)
    await callback.answer()

@router.callback_query(F.data.startswith("admin_backup_restore_") & ~F.data.startswith("admin_backup_restore_confirm_"))
async def admin_backup_restore_warning(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    backup_id = int(callback.data[len("admin_backup_restore_"):])
    with Database() as db:
        backup = db.get_backup(backup_id)

    if not backup:
        await callback.answer("❌ Бэкап не найден", show_alert=True)
        return

    snapshot = json.loads(backup.data_json)
    when = backup.created_at.strftime("%d.%m.%Y %H:%M") if backup.created_at else "?"

    await callback.message.answer(
        f"⚠️ *ВОССТАНОВИТЬ БЭКАП #{backup.id}?*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🕐 От {when} ({backup.label or 'ручной'})\n"
        f"👥 {len(snapshot)} участников\n\n"
        "❗️ Это перезапишет текущие роли/билеты/рубины у всех, кто есть в "
        "этом бэкапе, на данные из него. Действие необратимо (кроме как "
        "восстановить другой бэкап).\n\n"
        "Точно восстановить?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="✅ Да, восстановить", callback_data=f"admin_backup_restore_confirm_{backup.id}")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_backups")]
        ]),
        parse_mode="Markdown"
    )
    await callback.answer()

@router.callback_query(F.data.startswith("admin_backup_restore_confirm_"))
async def admin_backup_restore_confirm(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещен", show_alert=True)
        return

    backup_id = int(callback.data[len("admin_backup_restore_confirm_"):])

    with Database() as db:
        # Бэкапим ТЕКУЩЕЕ состояние перед восстановлением - на случай, если
        # восстановили не тот бэкап, можно откатиться обратно.
        db.create_backup(f"Авто: перед восстановлением бэкапа #{backup_id}")
        restored = db.restore_backup(backup_id)
        if restored:
            mark_collection_opened(db)

    if not restored:
        await callback.answer("❌ Не удалось восстановить (бэкап не найден)", show_alert=True)
        return

    await safe_edit_text(
        callback.message,
        f"✅ *Восстановлено!*\n\nИз бэкапа #{backup_id} восстановлено участников: {len(restored)}.\n"
        "Сбор снова открыт (продолжается).\n\n"
        "Текущее состояние (до восстановления) тоже сохранено отдельным бэкапом - "
        "если что-то не так, можно откатиться обратно.",
        parse_mode="Markdown"
    )
    await callback.answer("✅ Восстановлено")
    await update_party_slots_message(callback.bot)

    for user_id, role, amount in restored:
        if role not in (ParticipantRole.DONAT, ParticipantRole.RUBY, ParticipantRole.GUEST):
            continue
        unit = "билетов" if role == ParticipantRole.DONAT else "рубинов" if role == ParticipantRole.RUBY else ""
        amount_line = f"\n{amount} {unit}" if unit else ""
        try:
            await callback.bot.send_message(
                resolve_chat_id(user_id),
                f"✅ *Ваша роль восстановлена!*\n\n"
                f"🏷 Роль: {get_role_emoji(role)} {get_role_name(role)}{amount_line}\n\n"
                "Сбор продолжается, всё как было.",
                parse_mode="Markdown"
            )
        except Exception as e:
            logger.warning(f"Не удалось уведомить {user_id} о восстановлении роли: {e}")

# ===== ТЕСТОВЫЙ СБОР =====
# Не отдельный мастер - буквально ТОТ ЖЕ мастер, что и Авторежим (см.
# admin_auto_mode_begin и всю цепочку waiting_auto_* состояний), включая
# способ оплаты/реквизиты - просто с флагом test_mode=True в данных
# состояния. Единственная разница в самом конце (admin_auto_mode_confirm):
# если флаг есть - в настройки пишется collection_test_mode='1', из-за чего
# process_ticket_count/process_ruby_custom назначают роль сразу, без запроса
# чека (см. is_collection_test_mode()). "✅ Перевести в реальный сбор"
# использует УЖЕ заполненные тут реквизиты - вводить их второй раз не нужно.

@router.message(F.text == "🧪 Тестовый сбор")
async def handle_admin_test_collection_picker(message: Message):
    if not is_admin(message.from_user.id):
        return
    await prompt_collection_slot(message, "test")


async def handle_admin_test_collection_btn(message: Message):
    if not is_admin(message.from_user.id):
        return
    real_user_id = message.from_user.id
    test_active = is_collection_test_mode()
    status = "🧪 Идёт тестовый сбор" if test_active else "⏸ Тестовый сбор не запущен"
    sent = await message.answer(
        "🧪 *ТЕСТОВЫЙ СБОР*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        f"📌 *Статус:* {status}\n\n"
        "🔍 *Сбор проверка* - тот же мастер, что и в Авторежиме (анонс, время, "
        "оплата, реквизиты, лимиты) - заполняете один раз, как обычно. "
        "Разница только в том, что участники записываются на роль СРАЗУ, без "
        "чека - просто чтобы прикинуть, сколько наберётся желающих. Публично "
        "выглядит как обычный сбор SCM.\n\n"
        "✅ *Перевести в реальный сбор* - когда счёт устраивает: всем уже "
        "записанным дилерам/спонсорам придут уже настроенные реквизиты "
        "оплаты и просьба прислать чек. С этого момента сбор работает как "
        "обычный - подтверждаете чеки, дальше голосование за гостей и всё "
        "остальное как всегда.",
        reply_markup=Keyboards.admin_test_collection_reply(test_active),
        parse_mode="Markdown"
    )
    await clear_previous_tab_after(message, real_user_id, sent.message_id)

@router.message(F.text == "🔍 Сбор проверка")
async def handle_test_collection_start_btn(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    with Database() as db:
        collection_already_open = db.get_setting('collection_open', '0') == '1'
    if collection_already_open:
        await message.answer("❌ Сбор уже идёт (тестовый или обычный) - сначала завершите текущий.")
        return
    await _admin_open_via_message(message, admin_test_mode_start, state)

async def admin_test_mode_start(callback: CallbackQuery, state: FSMContext, *, collection_slot: int = 1):
    if not is_admin(callback.from_user.id):
        await callback.answer("⛔ Доступ запрещён", show_alert=True)
        return
    if collection_slot not in (1, 2):
        await callback.answer("Некорректный номер сбора", show_alert=True)
        return
    await state.clear()
    await state.update_data(test_mode=True, collection_slot=collection_slot)
    await send_callback_with_background(
        callback,
        "🧪 *СБОР ПРОВЕРКА - КАК ЭТО РАБОТАЕТ*\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n\n"
        "Тот же мастер из 15 шагов, что и в Авторежиме (анонс, время, оплата, "
        "реквизиты, лимиты, гости, рандомайзер) - заполняете один раз, "
        "включая реквизиты оплаты.\n\n"
        "*Разница:* пока сбор идёт как тестовый - участники записываются на "
        "роль СРАЗУ, без чека. Публично это выглядит как обычный сбор SCM.\n\n"
        "Когда наберёте нужное количество - «🧪 Тестовый сбор» → «✅ Перевести "
        "в реальный сбор»: всем уже записанным разом придут уже настроенные "
        "здесь реквизиты и просьба прислать чек - дальше всё как обычно.\n\n"
        "━━━━━━━━━━━━━━━━━━━━━━\n"
        "Готовы настроить? Погнали 👇",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="▶️ Начать настройку", callback_data="admin_auto_mode_begin")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_main")]
        ]),
        parse_mode="Markdown"
    )
    await callback.answer()

@router.message(F.text == "❌ Завершить тестовый сбор")
async def handle_test_collection_cancel_btn(message: Message):
    """Закрывает тестовый сбор без перевода в реальный - все, кто успел
    записаться (без чека, это же тест), сбрасываются обратно в ожидание.
    Зеркалит admin_close_collection_really (⏸ Закрыть сбор), только для
    тестового режима - тот же бэкап/сброс/снимок на крайний случай."""
    if not is_admin(message.from_user.id):
        return
    if not is_collection_test_mode():
        await message.answer("❌ Тестовый сбор сейчас не идёт.")
        return

    with Database() as db:
        db.create_backup("Авто: перед завершением тестового сбора")
        db.set_setting('collection_open', '0')
        db.set_setting('collection_test_mode', '0')
        mark_collection_closed_early(db)
        announce_msg_id = db.get_setting('announcement_message_id', '')
        announce_chat_id = db.get_setting('announcement_chat_id', '')

        participants = db.get_all_participants()
        # БАГ, который это чинит: раньше сбрасывались только те, у кого РОЛЬ уже
        # DONAT/RUBY/GUEST - те, кто ещё числился PENDING (чек только на
        # проверке, или уже отклонён, но заявку не подавали заново) вообще
        # не попадали под сброс. Итог: после закрытия сбора у таких людей
        # "чек отклонён - попробуйте снова" висел в профиле НАВСЕГДА (сбор
        # закрыт, а статус не сброшен), а их чек, ожидавший проверки, всё ещё
        # можно было одобрить/отклонить админом уже ПОСЛЕ закрытия сбора.
        to_reset = [p.user_id for p in participants if p.role in (ParticipantRole.DONAT, ParticipantRole.RUBY, ParticipantRole.GUEST)
                    or (p.role == ParticipantRole.PENDING and p.receipt_status in ('pending', 'rejected'))]
        cleared_pending_guest_flags = db.clear_pending_guest_flags()
        db.set_setting('plus_guest_extra_slots', '0')  # разовая добавка мест за баллы - только на ТЕКУЩИЙ сбор, сбрасывается при закрытии
        reset_count = len(to_reset)
        snapshot_entries = [
            {'role': p.role, 'name': p.name, 'nickname': p.game_nickname,
             'tag': p.game_tag, 'tickets': p.tickets, 'ruby_amount': p.ruby_amount}
            for p in participants if p.role in (ParticipantRole.DONAT, ParticipantRole.RUBY, ParticipantRole.GUEST)
        ]

        for uid in to_reset:
            db.reset_participant_to_pending(uid)

        db.reset_stats()

    if announce_msg_id and announce_chat_id:
        try:
            await message.bot.delete_message(int(announce_chat_id), int(announce_msg_id))
        except Exception as e:
            logger.warning(f"Не удалось удалить сообщение анонса при завершении тестового сбора: {e}")

    welcome_chat_id = get_welcome_chat_id()
    if welcome_chat_id:
        try:
            await message.bot.send_message(
                welcome_chat_id,
                "⏸ *Сбор участников SCM Party закрыт*",
                message_thread_id=get_welcome_topic_id(),
                parse_mode="Markdown"
            )
        except Exception as e:
            logger.warning(f"Не удалось опубликовать закрытие тестового сбора в группу: {e}")

    await message.answer(
        f"✅ *Тестовый сбор завершён.*\n\n"
        f"🔄 Участников сброшено в ожидание: {reset_count}\n"
        f"📊 Статистика обнулена\n"
        f"💾 Бэкап сделан",
        parse_mode="Markdown"
    )
    await update_party_slots_message(message.bot)

    if snapshot_entries:
        try:
            await message.bot.send_message(
                message.from_user.id,
                build_compact_snapshot_text(snapshot_entries, "СОСТАВ ЗАВЕРШЁННОГО ТЕСТОВОГО СБОРА"),
                parse_mode="Markdown"
            )
        except Exception as e:
            logger.warning(f"Не удалось отправить компактный снимок тестового сбора: {e}")

    await handle_admin_test_collection_btn(message)

@router.message(F.text == "✅ Перевести в реальный сбор")
async def handle_test_to_real_btn(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    if not is_collection_test_mode():
        await message.answer("❌ Тестовый сбор сейчас не идёт.")
        return

    pay_info = get_active_payment_info()
    if not pay_info.get('details'):
        await message.answer(
            "❌ Способ оплаты не настроен. Сначала задайте реквизиты через "
            "«💰 Настройка оплаты/доп. пакетов» → «💰 Настройка оплаты», потом возвращайтесь сюда."
        )
        return

    with Database() as db:
        candidates = db.get_participants_by_role(ParticipantRole.DONAT) + db.get_participants_by_role(ParticipantRole.RUBY)

    if not candidates:
        with Database() as db:
            db.set_setting('collection_test_mode', '0')
        await message.answer("В тестовом сборе никто не записался. Тестовый режим выключен, сбор остался открытым как обычный.")
        return

    await message.answer(f"⏳ Рассылаю реквизиты {len(candidates)} участникам...")

    bot_id = message.bot.id
    sent_count = 0
    payment_info_line = f"\n💳 *Способ:* {pay_info['method_name']}\n📝 *Реквизиты:* {pay_info['details']}"

    for p in candidates:
        target_id = resolve_chat_id(p.user_id)
        with Database() as db:
            # БАГ, который это чинит: approve_payment() решает "это докупка
            # или первая регистрация" по признаку participant.role == pending_role
            # (см. is_topup в database.py). В тестовом сборе роль назначалась
            # СРАЗУ (без подтверждения), поэтому у участника уже стояло
            # role=RUBY с суммой 200 - при подтверждении ТОГО ЖЕ чека это
            # выглядело как "уже спонсор, докупает ещё" и 200 ПРИБАВЛЯЛОСЬ к
            # уже имеющимся 200 = 400. Сбрасываем role обратно в PENDING (как
            # у любого, кто выбрал роль, но ещё не прислал/не подтвердил чек)
            # - тогда approve_payment корректно ставит сумму как есть, а не
            # прибавляет. Место в "Свободные места" на это время временно не
            # считается занятым - это ожидаемо и одинаково с обычной
            # регистрацией (роль по-настоящему подтверждается только чеком).
            db.update_participant(p.user_id, {
                'role': ParticipantRole.PENDING,
                'tickets': 0,
                'ruby_amount': 0,
                'total_price': 0,
                'paid': False,
                'receipt_status': 'none',
                'pending_role': p.role,
                'pending_tickets': p.tickets,
                'pending_ruby_amount': p.ruby_amount,
                'pending_total_price': p.total_price,
            })

        # Выставляем FSM-состояние САМОМУ участнику (не тому, кто нажал
        # кнопку) - дальше он присылает фото, и его подхватывает уже
        # существующий, проверенный process_receipt (RegistrationStates.
        # waiting_receipt, F.photo) - тот же самый код, что и в обычном
        # сборе, без дублирования логики одобрения/отклонения.
        target_key = StorageKey(bot_id=bot_id, chat_id=target_id, user_id=target_id)
        target_state = FSMContext(storage=state.storage, key=target_key)
        await target_state.set_state(RegistrationStates.waiting_receipt)
        temp_data.setdefault(target_id, {})
        temp_data[target_id]['role'] = 'donat' if p.role == ParticipantRole.DONAT else 'ruby'
        temp_data[target_id]['tickets'] = p.tickets
        temp_data[target_id]['ruby_amount'] = p.ruby_amount
        temp_data[target_id]['total_price'] = p.total_price

        role_line = f"🎫 *Билетов:* {p.tickets} шт.\n💵 *Сумма:* {p.total_price}₽" if p.role == ParticipantRole.DONAT else f"💎 *Рубинов:* {p.ruby_amount}"
        receipt_ask = (
            "🧾 *Пришлите скрин оплаты* - администратор его проверит и подтвердит участие."
            if p.role == ParticipantRole.DONAT else
            "💎 *Пришлите скрин рубинов* (без данных оплаты) - администратор его проверит и подтвердит участие."
        )
        try:
            await message.bot.send_message(
                target_id,
                "✅ *Сбор переведён в реальный!*\n\n"
                f"{role_line}\n"
                f"{payment_info_line}\n\n"
                f"{receipt_ask}",
                parse_mode="Markdown"
            )
            sent_count += 1
        except Exception as e:
            logger.warning(f"Не удалось отправить реквизиты после перевода в реальный сбор пользователю {target_id}: {e}")
        await asyncio.sleep(0.05)

    with Database() as db:
        db.set_setting('collection_test_mode', '0')

    # Роли всех кандидатов только что сброшены в PENDING (см. цикл выше) -
    # "Свободные места" должно сразу отразить, что подтверждённых пока 0,
    # а не показывать устаревшие тестовые цифры до первого одобренного чека.
    await update_party_slots_message(message.bot)

    chat_id = get_welcome_chat_id()
    if chat_id:
        bot_info = await message.bot.get_me()
        deep_link = f"https://t.me/{bot_info.username}?start=join"
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🎟 Перейти к боту для оплаты", url=deep_link)]])
        try:
            await message.bot.send_message(
                chat_id,
                "💳 *Сбор начался - пора оплатить!*\n\n"
                "Кто записался - зайдите в бота, вам пришли реквизиты для оплаты. "
                "Пришлите скрин чека/рубинов, и место будет за вами 👇",
                message_thread_id=get_welcome_topic_id(),
                reply_markup=kb,
                parse_mode="Markdown"
            )
        except Exception as e:
            logger.warning(f"Не удалось отправить сообщение о переходе в реальный сбор в группу: {e}")

    await message.answer(
        f"✅ *Сбор переведён в реальный!*\n\n"
        f"Реквизиты отправлены {sent_count} из {len(candidates)} участников. "
        "Дальше как обычно - подтверждайте чеки в «🧾 Все чеки», после заполнения "
        "мест сработает голосование за гостей и всё остальное как всегда.",
        parse_mode="Markdown"
    )

@router.message(F.photo)
async def handle_stray_receipt_after_test_conversion(message: Message, state: FSMContext):
    """Подстраховка на случай, если после "Перевести в реальный сбор" человек
    успел стереть FSM-состояние (например, отправил /start по привычке, а
    /start ВСЕГДА чистит состояние - см. cmd_start) до того, как прислал чек.
    process_receipt (привязанный к RegistrationStates.waiting_receipt) в этом
    случае не срабатывает, и чек молча проваливался в "Не понял это
    сообщение" - реальный случай, который поймали. Регистрируем ПОСЛЕДНИМ из
    всех "F.photo" обработчиков в файле (aiogram проверяет по порядку
    регистрации) - сработает, только если ни один более конкретный
    обработчик фото (в т.ч. process_receipt при живом состоянии) не подошёл,
    поэтому ничего чужого не перехватывает."""
    current_state = await state.get_state()
    if current_state is not None:
        return

    real_user_id = message.from_user.id
    with Database() as db:
        user_id = db.get_effective_user_id(real_user_id)
        participant = db.get_participant(user_id)

    if not participant or participant.pending_role not in (ParticipantRole.DONAT, ParticipantRole.RUBY):
        return
    # БАГ, который это чинит: раньше тут же проверялось "role уже DONAT/RUBY" -
    # это было верно только для старой версии перевода в реальный сбор (там
    # роль оставалась выставленной с тестовой фазы). Теперь конвертация
    # сбрасывает role обратно в PENDING (см. комментарий в handle_test_to_real_btn
    # про is_topup/удвоение суммы) - то есть человек в этот момент выглядит
    # ТОЧНО так же, как обычный участник, выбравший роль, но ещё не приславший
    # чек. Проверяем только то, что реально важно: чек ещё не на рассмотрении
    # и участие ещё не оплачено.
    if participant.paid or participant.receipt_status == 'pending':
        return

    temp_data.setdefault(user_id, {})
    temp_data[user_id]['role'] = 'donat' if participant.pending_role == ParticipantRole.DONAT else 'ruby'
    temp_data[user_id]['tickets'] = participant.pending_tickets or 0
    temp_data[user_id]['ruby_amount'] = participant.pending_ruby_amount or 0
    temp_data[user_id]['total_price'] = participant.pending_total_price or 0
    await state.set_state(RegistrationStates.waiting_receipt)
    await process_receipt(message, state)

@router.errors()
async def error_handler(event: ErrorEvent):
    logger.error(f"❌ Глобальная ошибка: {event.exception}", exc_info=event.exception)

    try:
        update = event.update
        message = None
        if update.message:
            message = update.message
        elif update.callback_query and update.callback_query.message:
            message = update.callback_query.message

        if message:
            await message.answer(
                "❌ Произошла ошибка. Пожалуйста, попробуйте позже.\n"
                "Если ошибка повторяется, обратитесь к администратору."
            )
    except Exception as inner_e:
        logger.error(f"❌ Ошибка внутри error_handler: {inner_e}")

    return True
