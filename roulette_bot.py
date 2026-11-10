"""Telegram entrypoints for SCM roulette.

Only root superadmins can turn public access on/off.
Admins can preview while the public gate is closed.
"""
import os
from private_replies import private_reply, cleanup_reply
import asyncio
from urllib.parse import urlsplit

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo

from models import SessionLocal
from roulette import ROOT_IDS, allowed, public_enabled, toggle_public

router = Router(name="scm_roulette")


@router.message(F.chat.type == 'private', F.text == '🌆 SCM City')
async def city_open(message: Message, state: FSMContext):
    from city import allowed as city_allowed
    with SessionLocal() as db:
        if not city_allowed(db, message.from_user.id):
            await message.answer('SCM City пока доступен только администрации.')
            return
    await state.clear()
    base = _miniapp_url()
    if not base:
        await message.answer('Требуется HTTPS-адрес Mini App.')
        return
    parts = urlsplit(base)
    url = parts.scheme + '://' + parts.netloc + '/city'
    await message.answer(
        '🌆 SCM City — закрытая альфа\n\n'
        'Общий город, машины, квартиры и обустройство жилья. '
        'Покупки за ебалы с общего баланса SCM. Играйте с основного профиля.\n\n'
        'Управление: джойстик и кнопка действия. На компьютере — WASD и E.',
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text='🌆 Открыть SCM City', web_app=WebAppInfo(url=url))]]),
    )


def _city_access_keyboard(enabled):
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text='🔴 Закрыть для пользователей' if enabled else '🟢 Открыть для пользователей',
                             callback_data='city:public:' + ('off' if enabled else 'on'))],
        [InlineKeyboardButton(text='⬅️ Ко всем играм', callback_data='games:access:list')]])


def _city_access_text(enabled):
    return ('🌆 SCM CITY — ДОСТУП\n\n'
            'Администраторам и суперадминистраторам доступен всегда.\n'
            'Остальным пользователям: ' + ('🟢 ОТКРЫТ' if enabled else '🔴 ЗАКРЫТ') +
            '\n\nПо умолчанию игра закрыта. Настройка сохраняется после обновлений. '
            'Кнопка появится при следующем открытии меню игр.')


@router.message(F.chat.type == 'private', F.text == '🌆 Доступ к SCM City')
async def city_superadmin_entry(message: Message, state: FSMContext):
    if not message.from_user or message.from_user.id not in ROOT_IDS:
        await message.answer('⛔ Только для суперадминистраторов.')
        return
    from city import public_enabled as city_enabled
    await state.clear()
    with SessionLocal() as db:
        enabled = city_enabled(db)
    await message.answer(_city_access_text(enabled), reply_markup=_city_access_keyboard(enabled))


@router.callback_query(F.data == 'games:access:open:city')
@router.callback_query(F.data.in_({'city:public:on', 'city:public:off'}))
async def city_access(callback: CallbackQuery):
    if not callback.from_user or callback.from_user.id not in ROOT_IDS:
        await callback.answer('Только для суперадминистраторов', show_alert=True)
        return
    from city import public_enabled as city_enabled, set_public as city_set_public
    if callback.data.startswith('city:public:'):
        await asyncio.to_thread(city_set_public, callback.from_user.id, callback.data.endswith(':on'))
    with SessionLocal() as db:
        enabled = city_enabled(db)
    await callback.message.edit_text(_city_access_text(enabled), reply_markup=_city_access_keyboard(enabled))
    await callback.answer('Доступ обновлён')


def _miniapp_url():
    from config import config
    source = (os.getenv("BOTHOST_PUBLIC_URL") or config.MINIAPP_API_URL or config.MINIAPP_URL).strip()
    # The Clicker may be configured with an index.html path or ?api=...
    # Roulette runs on the same server but at /roulette, not at /index.html/roulette.
    parts = urlsplit(source)
    if parts.scheme != "https" or not parts.netloc:
        return ""
    return parts.scheme + "://" + parts.netloc + "/roulette"


@router.message(F.chat.type == "private", Command("groupinvite"))
async def private_group_invitation_command(message: Message):
    """Recovery for referral guests after an expired/failed group invitation.

    No public permanent join URL is used. Users must already have started
    registration or have a signed referral attribution in SCM Bot.
    """
    uid = message.from_user.id if message.from_user else 0
    if not uid:
        return
    from models import Participant
    from roulette_features import RouletteReferral, _membership, private_group_invite
    from roulette import BotSession
    with BotSession() as db:
        registered = bool(db.query(Participant.user_id).filter_by(user_id=uid).first())
        invited = bool(db.query(RouletteReferral.invitee_id).filter_by(invitee_id=uid).first())
    if not (registered or invited):
        await message.answer(
            "🔐 Основная группа SCM закрыта. Сначала открой SCM Bot "
            "по приглашению друга или пройди регистрацию в боте."
        )
        return
    if await _membership(uid):
        await message.answer("✓ Ты уже состоишь в основной группе SCM Sunday City Mafia.")
        return
    try:
        link = await private_group_invite(uid)
    except (RuntimeError, ValueError) as err:
        await message.answer("⚠️ " + str(err))
        return
    await message.answer(
        "🔐 Твоё приглашение в SCM Sunday City Mafia:\n"
        "Ссылка на одно вступление, действует 24 часа.\n\n"
        "После входа в группу зарегистрируй игровой ник и тег "
        "в теме «Ники и теги». Бот предложит ввести код пригласившего "
        "в течение 90 секунд. Если кода нет — нажми «Отмена».",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🔐 Вступить в SCM Sunday City Mafia", url=link)
        ]]),
    )


@router.callback_query(F.data.startswith("referralcode:cancel:"))
async def cancel_nickname_referral_code(callback: CallbackQuery):
    """Cancel the 90-second prompt without affecting nickname registration."""
    from roulette_features import finish_referral_prompt
    import asyncio
    import logging

    uid = callback.from_user.id if callback.from_user else 0
    try:
        owner = int(str(callback.data or "").rsplit(":", 1)[-1])
    except (TypeError, ValueError):
        await callback.answer("Некорректный запрос", show_alert=True)
        return
    if not uid or uid != owner:
        await callback.answer("Это приглашение другого пользователя", show_alert=True)
        return
    if not callback.message or not getattr(callback.message, "chat", None):
        await callback.answer("Время ввода кода истекло")
        return
    status, info = await asyncio.to_thread(
        finish_referral_prompt, uid, callback.message.chat.id, None, cancel=True
    )
    if info:
        for message_id in (info["prompt_message_id"], info["registration_message_id"]):
            if message_id:
                try:
                    await callback.bot.delete_message(callback.message.chat.id, message_id)
                except Exception:
                    logging.getLogger(__name__).debug(
                        "referral cancel cleanup unavailable chat=%s message=%s",
                        callback.message.chat.id, message_id
                    )
    await callback.answer(
        "✅ Без кода. Регистрация ника и тега сохранена."
        if status == "cancelled" else "Запрос уже закрыт."
    )


# Register additional games here when their public access gate is implemented.
# No placeholder controls are shown for games that have not been installed.
GAME_ACCESS_REGISTRY = (("roulette", "🎰 Рулетка"), ("slots", "🎰 SCM Казино"), ("bank", "🏦 SCM E Банк"), ("city", "🌆 SCM City"))


def _games_access_keyboard(db):
    rows = []
    for game_key, label in GAME_ACCESS_REGISTRY:
        if game_key == "roulette":
            on = public_enabled(db)
        elif game_key == "slots":
            from slots import public_enabled as slots_enabled
            on = slots_enabled(db)
        elif game_key == "bank":
            from bank import public_enabled as bank_enabled
            on = bank_enabled(db)
        elif game_key == "city":
            from city import public_enabled as city_enabled
            on = city_enabled(db)
        else:
            continue
        rows.append([InlineKeyboardButton(
            text=f"{label} — {'🟢 ВКЛЮЧЕНА' if on else '🔴 ВЫКЛЮЧЕНА'}",
            callback_data=f"games:access:open:{game_key}",
        )])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _toggle_keyboard(enabled):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="🔴 Выключить для пользователей" if enabled else "🟢 Включить для пользователей",
            callback_data="roulette:public:toggle")],
        [InlineKeyboardButton(text="⬅️ Ко всем играм", callback_data="games:access:list")],
    ])


def _roulette_access_message(enabled):
    return (
        "🎰 ДОСТУП К РУЛЕТКЕ — SCM PARTY\n\n"
        "Для администрации: доступна всегда.\n"
        "Для обычных пользователей: "
        + ("🟢 ВКЛЮЧЕНА" if enabled else "🔴 ВЫКЛЮЧЕНА")
        + "\n\nНастройка не меняет балансы, призы и записи в сборы."
    )


def _games_access_message():
    return (
        "👑 🎮 ДОСТУП К ИГРАМ — SCM PARTY\n\n"
        "Выберите игру, чтобы открыть её настройки доступа.\n"
        "Включать и выключать игры могут только суперадминистраторы.\n"
        "Новые игры появятся здесь после их подключения."
    )


@router.message(F.chat.type == "private", F.text == "🎮 Мои игры")
@router.message(F.chat.type == "private", F.text == "🎮 Наши игры")
async def games_selection_menu(message: Message, state: FSMContext):
    """Open Telegram reply keyboard with all games; preserve signed Mini App launches.

    The selection remains visible beneath the input. SCM Clicker and roulette
    have their own existing handlers that send authenticated INLINE WebApp
    launch buttons when tapped. No database or wallet changes occur here.
    """
    from keyboards import Keyboards
    from roulette import allowed
    try:
        # The Clicker must remain accessible even if the optional roulette
        # storage/settings are temporarily unavailable.
        with SessionLocal() as db:
            show_roulette = allowed(db, message.from_user.id)
    except Exception:
        show_roulette = False

    try:
        from slots import allowed as slots_allowed
        with SessionLocal() as db:
            show_slots = slots_allowed(db, message.from_user.id)
    except Exception:
        show_slots = False

    try:
        from city import allowed as city_allowed
        with SessionLocal() as db:
            show_city = city_allowed(db, message.from_user.id)
    except Exception:
        show_city = False

    # Bank moved out of the game catalog into the main SCM Bot menu.
    # Do not query bank permissions when the user only opens games.
    # Do not leave an old registration/admin FSM state active: otherwise
    # a game button could be interpreted as a nickname, amount, or receipt.
    await state.clear()
    await message.answer(
        "🎮 НАШИ ИГРЫ — SCM PARTY\n\n"
        "Выберите игру кнопкой под строкой ввода.\n"
        "После выбора нажмите «Открыть», чтобы запустить её в Telegram.\n\n"
        "⚠️ SCM Clicker и рулетка доступны только с основного игрового "
        "профиля. Со второго профиля играть нельзя. Сменить профиль: "
        "«👤 Профиль» → «Основной профиль».\n\n"
        "Для возврата нажмите «🔙 Главное меню».",
        reply_markup=Keyboards.games_keyboard(is_admin_user=show_roulette, show_slots=show_slots, show_city=show_city),
        parse_mode=None,
    )
    try:
        await message.delete()
    except Exception:
        pass


@router.message(F.chat.type == "private", F.text == "🎰 Рулетка")
async def roulette_open(message: Message):
    uid = message.from_user.id
    with SessionLocal() as db:
        if not allowed(db, uid):
            await message.answer("🎰 Рулетка пока доступна только администрации SCM PARTY.")
            return
    url = _miniapp_url()
    if not url.startswith("https://"):
        await message.answer("Рулетка ещё не настроена: требуется HTTPS-адрес Mini App.")
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎰 Открыть рулетку SCM", web_app=WebAppInfo(url=url))],
    ])
    await message.answer("🎰 SCM PARTY — Колесо удачи\n\nОткрывайте рулетку кнопкой ниже.", reply_markup=keyboard)


@router.message(F.chat.type == "private", F.text == "🎮 Доступ к играм")
@router.message(F.chat.type == "private", F.text == "🎰 Доступ к рулетке")
async def games_super_admin_menu(message: Message):
    # The former roulette menu label is accepted for old Telegram keyboards,
    # but always redirects to the new parent access menu.
    if not message.from_user or message.from_user.id not in ROOT_IDS:
        await message.answer("⛔ Доступ к настройкам игр только для суперадминистраторов.")
        return
    with SessionLocal() as db:
        markup = _games_access_keyboard(db)
    await message.answer(_games_access_message(), reply_markup=markup)


@router.callback_query(F.data == "games:access:list")
async def games_access_list(callback: CallbackQuery):
    if not callback.from_user or callback.from_user.id not in ROOT_IDS:
        await callback.answer("Только для суперадминистраторов", show_alert=True)
        return
    with SessionLocal() as db:
        markup = _games_access_keyboard(db)
    await callback.message.edit_text(_games_access_message(), reply_markup=markup)
    await callback.answer()


@router.callback_query(F.data == "games:access:open:roulette")
async def roulette_access_detail(callback: CallbackQuery):
    if not callback.from_user or callback.from_user.id not in ROOT_IDS:
        await callback.answer("Только для суперадминистраторов", show_alert=True)
        return
    with SessionLocal() as db:
        enabled = public_enabled(db)
    await callback.message.edit_text(
        _roulette_access_message(enabled), reply_markup=_toggle_keyboard(enabled)
    )
    await callback.answer()


@router.callback_query(F.data == "roulette:public:toggle")
async def roulette_toggle(callback: CallbackQuery):
    if not callback.from_user or callback.from_user.id not in ROOT_IDS:
        await callback.answer("Только для суперадминистраторов", show_alert=True)
        return
    enabled = toggle_public()
    await callback.message.edit_text(
        _roulette_access_message(enabled)
        + "\n\nНовый статус появится в разделе «🎮 Наши игры» при его следующем открытии.",
        reply_markup=_toggle_keyboard(enabled),
    )
    await callback.answer("Доступ обновлён")


@router.message(F.chat.type == "private", F.text == "🎟 Мои пропуска")
@router.message(F.chat.type == "private", Command("passes"))
@router.message(F.chat.type == "private", F.text.regexp(r"^/start(?:@\w+)? roulette_pass$"))
async def guest_pass_info(message: Message):
    """Legacy old-keyboard entry: passes are usable ONLY during E-guest signup."""
    await message.answer(
        "🎟 Бесплатный гостевой пропуск хранится в разделе «Мои призы» рулетки.\n\n"
        "Для применения откройте «🎟 УЧАСТВОВАТЬ», выберите сбор №1 или №2, "
        "затем «🎖 Гость за Е». Если пропуск есть, бот предложит применить "
        "его за 0 Е вместо списания е-баллов.\n"
        "Если гости за Е отключены или нет свободных мест, пропуск сохранится.",
        parse_mode=None,
    )


@router.callback_query(F.data.startswith("roulette:pass:choose:"))
@router.callback_query(F.data.startswith("roulette:pass:pick:"))
@router.callback_query(F.data == "roulette:pass:list")
async def guest_pass_old_button(callback: CallbackQuery):
    """Old inline cards are not a parallel shortcut around collection signup."""
    await callback.answer(
        "Пропуск применяется при записи: Участвовать → Сбор → Гость за Е.",
        show_alert=True,
    )


@router.callback_query(F.data == "scm1_eguest:cancel")
async def guest_one_cancel(callback: CallbackQuery):
    if callback.message.chat.type != "private":
        await callback.answer("Только в личном чате.", show_alert=True)
        return
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await callback.answer("Отменено, пропуск и е-баллы сохранены.")


@router.callback_query(F.data.startswith("scm1_eguest:pay:"))
async def guest_one_pay(callback: CallbackQuery, state: FSMContext):
    """Pay for slot #1 after the user declined their prize pass.

    All price/profile/seat checks happen under the regular Database method.
    """
    from database import Database
    from handlers import (check_subscription, get_plus_guest_slot_limit,
                          update_party_slots_message, main_keyboard_for)
    if callback.message.chat.type != "private":
        await callback.answer("Откройте личный чат.", show_alert=True)
        return
    subscribed, reason = await check_subscription(callback.bot, callback.from_user.id)
    if not subscribed:
        await callback.answer(reason[:180], show_alert=True)
        return
    try:
        parts = callback.data.split(":")
        if len(parts) != 4:
            raise ValueError("Некорректная кнопка")
        expected_cost, profile_id = int(parts[2]), int(parts[3])
        if expected_cost <= 0 or abs(profile_id) != callback.from_user.id:
            raise ValueError("Некорректные параметры")
        plus_cap = get_plus_guest_slot_limit()
        with Database() as db:
            current_profile = db.get_effective_user_id(callback.from_user.id)
            if current_profile != profile_id:
                raise ValueError("Игровой профиль изменился. Начните запись заново.")
            chat_id = db.get_guest_wallet_chat_id()
            cost = db._primary_guest_e_cost()
            if cost != expected_cost:
                raise ValueError("Цена участия изменилась. Откройте предложение заново.")
            remaining = db.redeem_primary_guest_slot(
                current_profile, callback.from_user.id, chat_id,
                cost, plus_cap,
            )
    except ValueError as exc:
        await callback.answer(str(exc)[:180], show_alert=True)
        return
    except Exception:
        import logging
        logging.getLogger(__name__).exception("SCM_GUEST_ONE_E_PAY_FAILED")
        await callback.answer("Ошибка оплаты. Проверьте баланс и повторите запись.", show_alert=True)
        return
    await state.clear()
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await callback.message.answer(
        f"🎉 Вы записаны гостем сбора №1!\n"
        f"🪙 Списано: {cost} Е. Остаток: {remaining} Е.\n"
        "🎟 Бесплатный пропуск не использован и сохранён.",
        reply_markup=await main_keyboard_for(callback.from_user.id),
        parse_mode=None,
    )
    try:
        await update_party_slots_message(callback.bot)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("SCM_GUEST_ONE_PAID_BOARD_REFRESH_FAILED")
    await callback.answer("Участие подтверждено")


@router.callback_query(F.data.startswith("roulette:pass:use:"))
async def roulette_pass_use(callback: CallbackQuery, state: FSMContext):
    from roulette_features import apply_guest_pass
    from handlers import (check_subscription, update_party_slots_message,
                          update_collection_two_slots_message,
                          notify_collection_two_superadmins, main_keyboard_for)
    if callback.message.chat.type != "private":
        await callback.answer("Только в личном чате.", show_alert=True)
        return
    try:
        _, _, _, slot_s, pass_s, profile_s = callback.data.split(":")
        slot, pass_id, profile_id = int(slot_s), int(pass_s), int(profile_s)
        if slot not in (1, 2) or pass_id < 1 or abs(profile_id) != callback.from_user.id:
            raise ValueError()
    except (ValueError, IndexError):
        await callback.answer("Некорректная кнопка", show_alert=True)
        return
    subscribed, reason = await check_subscription(callback.bot, callback.from_user.id)
    if not subscribed:
        await callback.answer(reason[:180], show_alert=True)
        return
    try:
        # All capacity and item checks are repeated *under one DB lock*
        # immediately before committing both the guest and used coupon.
        result = await __import__("asyncio").to_thread(
            apply_guest_pass, callback.from_user.id, pass_id, slot,
            expected_profile_id=profile_id,
            display_name=callback.from_user.full_name,
            username=callback.from_user.username or "",
        )
    except ValueError as exc:
        await callback.answer(str(exc)[:180], show_alert=True)
        return
    except Exception:
        import logging
        logging.getLogger(__name__).exception("SCM GUEST_PASS_REDEEM_FAILED")
        await callback.answer("Ошибка применения. Пропуск сохранён, если запись не прошла.", show_alert=True)
        return
    await state.clear()
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        pass
    await callback.message.answer(
        f"🎉 Бесплатный пропуск №{pass_id} применён!\n\n"
        f"✅ Вы записаны гостем на сбор №{slot}.\n"
        "🪙 Списано: 0 Е.\n"
        "🎟 Пропуск использован (одноразовый).\n"
        "Чек и подтверждение оплаты не требуются.",
        reply_markup=await main_keyboard_for(callback.from_user.id),
    )
    try:
        if slot == 1:
            await update_party_slots_message(callback.bot)
        else:
            await update_collection_two_slots_message(callback.bot)
            await notify_collection_two_superadmins(
                callback.bot,
                f"🎟 Пропуск рулетки: гость в сборе №2, профиль "
                f"{result['profile_id']}, Telegram {callback.from_user.id}. Списано 0 Е.",
                "collection_two_guest_candidates",
            )
    except Exception:
        import logging
        logging.getLogger(__name__).exception("SCM GUEST_PASS_BOARD_REFRESH_FAILED")
    await callback.answer("Пропуск использован")




# SCM Slots uses an independent public gate and the same signed Telegram launcher.
@router.message(F.chat.type == "private", F.text.in_({"🎰 SCM Казино", "🎰 SCM Slots"}))
async def slots_open(message: Message):
    from slots import allowed as slots_allowed
    with SessionLocal() as db:
        if not slots_allowed(db, message.from_user.id):
            await message.answer("SCM Казино пока доступно только администрации.")
            return
    base = _miniapp_url()
    if not base:
        await message.answer("Требуется HTTPS-адрес Mini App.")
        return
    parts = urlsplit(base)
    url = parts.scheme + "://" + parts.netloc + "/casino"
    await message.answer(
        "🎰 SCM Казино\n\nВыберите аппарат в каталоге. Единый баланс SCM, общий джекпот и история вращений. "
        "Игра доступна только с основного профиля.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🎰 Открыть SCM Казино", web_app=WebAppInfo(url=url))
        ]]),
    )


def _slots_access_keyboard(enabled):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="🔴 Выключить для всех" if enabled else "🟢 Включить для всех",
            callback_data="slots:public:" + ("off" if enabled else "on"))],
        [InlineKeyboardButton(text="⬅️ Ко всем играм", callback_data="games:access:list")],
    ])


@router.callback_query(F.data == "games:access:open:slots")
@router.callback_query(F.data.in_({"slots:public:on", "slots:public:off"}))
async def slots_access(callback: CallbackQuery):
    if not callback.from_user or callback.from_user.id not in ROOT_IDS:
        await callback.answer("Только для суперадминистраторов", show_alert=True)
        return
    from slots import public_enabled as slots_enabled, set_public
    if callback.data.startswith("slots:public:"):
        set_public(callback.data.endswith(":on"))
    with SessionLocal() as db:
        enabled = slots_enabled(db)
    await callback.message.edit_text(
        "🎰 ДОСТУП К SCM КАЗИНО\n\n"
        "Администраторам и суперадминистраторам доступен всегда.\n"
        "Для остальных игроков: " + ("🟢 ВКЛЮЧЁН" if enabled else "🔴 ВЫКЛЮЧЕН")
        + "\n\nВращения без дневного лимита; ставка выбирается в игре. "
        "Кнопка появится у игроков при повторном открытии меню игр.",
        reply_markup=_slots_access_keyboard(enabled),
    )
    await callback.answer("Доступ обновлён")

@router.message(F.chat.type == "private", F.text.in_({"🎰 Доступ к SCM Казино", "🎰 Доступ к SCM Slots"}))
async def slots_superadmin_entry(message: Message, state: FSMContext):
    if not message.from_user or message.from_user.id not in ROOT_IDS:
        await message.answer("⛔ Только для суперадминистраторов.")
        return
    from slots import public_enabled as slots_enabled
    await state.clear()
    with SessionLocal() as db:
        enabled = slots_enabled(db)
    await message.answer(
        "🎰 SCM КАЗИНО — ДОСТУП ПОЛЬЗОВАТЕЛЯМ\n\n"
        "Текущий статус: " + ("🟢 ВКЛЮЧЁН" if enabled else "🔴 ВЫКЛЮЧЕН")
        + "\nАдминистраторам и суперадминистраторам доступен всегда.",
        reply_markup=_slots_access_keyboard(enabled),
    )




# A group inline WebAppInfo button cannot launch signed Telegram initData:
# Telegram only permits inline web_app buttons in private chats with the bot.
# Therefore group /ebank and /ебанк use a verified private deep link. In the
# private bot chat we present the real signed WebAppInfo bank-launch button.
def _bank_chat_enabled(user_id):
    from bank import public_enabled as bank_enabled, registered_client, staff_ids
    with SessionLocal() as db:
        return (int(user_id) in staff_ids(db)
                or (bank_enabled(db) and registered_client(db, int(user_id))))


async def _bank_chat_cleanup(bot, chat_id, message_id, command_id=None):
    """Public bank entry exists for exactly 10 seconds, when deletion is allowed."""
    await asyncio.sleep(10)
    for item in (message_id, command_id):
        if not item:
            continue
        try:
            await asyncio.wait_for(bot.delete_message(chat_id, item), timeout=5)
        except Exception:
            # In some groups the bot cannot delete other users' messages.
            # Still remove our own bank launcher whenever Telegram permits.
            pass


@router.message(Command(commands=["ebank"]))
@router.message(F.text.regexp(r"^/ебанк(?:@[A-Za-z0-9_]+)?$"))
async def bank_chat_command(message: Message):
    """Ephemeral bank launcher in SCM chats; staff only while public is disabled."""
    if not message.from_user:
        return
    uid = message.from_user.id
    try:
        permitted = await asyncio.to_thread(_bank_chat_enabled, uid)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("SCM_BANK_CHAT_PERMISSION_FAILED")
        if message.chat.type == "private":
            await message.answer("🏦 Банк временно недоступен. Повторите команду позже.")
        return
    if not permitted:
        # Group messages must not leak private account info or publish a
        # public invitation while the SCM E Bank public gate is disabled.
        if message.chat.type == "private":
            await message.answer("🏦 SCM E Банк пока доступен только администраторам. "
                                 "После открытия доступа зарегистрированные игроки смогут войти.")
        return
    if message.chat.type == "private":
        # Real WebAppInfo is allowed here: signed Telegram initData is required
        # by /api/bank/* to identify the current user and protect their E.
        base = _miniapp_url()
        if not base:
            await message.answer("⚠️ Вход в SCM E Банк временно недоступен.")
            return
        from bank import BANK_UI_REVISION
        parts = urlsplit(base)
        url = parts.scheme + "://" + parts.netloc + "/bank?ui=" + BANK_UI_REVISION
        answer = await message.answer(
            "🏦 Вход в ваш личный кабинет SCM E Банка\n\n"
            "Баланс Е, вклады, кредиты и история операций.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="🏦 Войти в SCM E Банк",
                                     web_app=WebAppInfo(url=url))]]))
        asyncio.create_task(_bank_chat_cleanup(message.bot, message.chat.id, answer.message_id))
        return
    username = (os.getenv("BOT_USERNAME") or "").strip().lstrip("@")
    if not username:
        me = await message.bot.get_me()
        username = str(me.username or "").strip().lstrip("@")
    if not username or not username.replace("_", "").isalnum():
        return
    # Owner-bound deep link: other players cannot open this user's short-lived
    # launcher. Even a copied link is checked again against current bank flags.
    link = "https://t.me/" + username + "?start=bank_" + str(uid)
    answer = await private_reply(message,
        "🏦 Вход в ваш личный кабинет SCM E Банка\n"
        "Нажмите кнопку, чтобы открыть банк в личном чате с ботом.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🏦 Войти в SCM E Банк", url=link)]]),
        parse_mode=None)
    asyncio.create_task(cleanup_reply(message.bot, answer, 60))
    asyncio.create_task(cleanup_reply(message.bot, message, 10))


@router.message(F.chat.type == "private",
                F.text.regexp(r"^/start(?:@\w+)? bank_\d+$"))
async def bank_chat_deep_link(message: Message):
    """Owner-bound group launcher becomes a signed private Mini App button."""
    if not message.from_user:
        return
    try:
        bound_id = int((message.text or "").rsplit("bank_", 1)[1])
    except (ValueError, IndexError):
        return
    if bound_id != message.from_user.id:
        await message.answer("⛔ Это приглашение в банк предназначено другому игроку. "
                             "Используйте свою команду /ебанк или /ebank.")
        return
    await bank_chat_command(message)


# Bank is a separate app, never a game inside the casino catalogue.
@router.message(F.chat.type == "private", F.text.in_({"🏦 SCM E Банк", "🏦 SCM Банк"}))
async def bank_open(message: Message, state: FSMContext):
    from bank import allowed as bank_allowed
    from bank_finance import has_obligations
    # PostgreSQL is remote on Bothost: never block aiogram's event loop
    # while reading public access or existing customer obligations.
    def can_enter():
        with SessionLocal() as db:
            return bank_allowed(db, message.from_user.id) or has_obligations(db, message.from_user.id)
    if not await asyncio.to_thread(can_enter):
        await message.answer("SCM E Банк пока закрыт для пользователей.")
        return
    base = _miniapp_url()
    if not base:
        await message.answer("Требуется HTTPS-адрес Mini App.")
        return
    await state.clear()
    parts = urlsplit(base)
    from bank import BANK_UI_REVISION
    url = parts.scheme + "://" + parts.netloc + "/bank?ui=" + BANK_UI_REVISION
    await message.answer("🏦 SCM E Банк\n\nОтдельное приложение банка экосистемы SCM. Единый баланс Е, кредиты, вклады и рабочее место персонала.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🏦 Открыть SCM E Банк", web_app=WebAppInfo(url=url))]]))


def _bank_access_keyboard(enabled):
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔴 Скрыть от пользователей" if enabled else "🟢 Показать пользователям",
            callback_data="bank:public:" + ("off" if enabled else "on"))],
        [InlineKeyboardButton(text="⬅️ Ко всем приложениям", callback_data="games:access:list")]])


@router.callback_query(F.data == "games:access:open:bank")
@router.callback_query(F.data.in_({"bank:public:on", "bank:public:off"}))
async def bank_access(callback: CallbackQuery):
    if not callback.from_user or callback.from_user.id not in ROOT_IDS:
        await callback.answer("Только для суперадминистраторов", show_alert=True)
        return
    from bank import public_enabled as bank_enabled, mutate, roster_version
    if callback.data.startswith("bank:public:"):
        def get_version():
            with SessionLocal() as db:
                return roster_version(db)
        version = await asyncio.to_thread(get_version)
        try:
            await asyncio.to_thread(mutate, callback.from_user.id, {'action': 'visibility',
                'enabled': callback.data.endswith(':on'), 'version': version,
                'request_key': 'bot_' + callback.id})
        except ValueError:
            await callback.answer("Настройки изменились. Откройте раздел заново.", show_alert=True)
            return
    def get_enabled():
        with SessionLocal() as db:
            return bank_enabled(db)
    enabled = await asyncio.to_thread(get_enabled)
    await callback.message.edit_text("🏦 SCM E БАНК — ВИДИМОСТЬ ПОЛЬЗОВАТЕЛЯМ\n\n" +
        ("🟢 Включён" if enabled else "🔴 Скрыт") +
        "\n\nДиректорам и сотрудникам доступен всегда. Кнопка входа находится в главном меню под «🎟 УЧАСТВОВАТЬ». Настройки кредитов, вкладов, комиссий и персонала — внутри SCM E Банка.",
        reply_markup=_bank_access_keyboard(enabled))
    await callback.answer("Настройки банка")


@router.message(F.chat.type == "private", F.text.in_({"🏦 Доступ к SCM E Банку", "🏦 Доступ к SCM Банку"}))
async def bank_superadmin_entry(message: Message, state: FSMContext):
    if not message.from_user or message.from_user.id not in ROOT_IDS:
        await message.answer("⛔ Только для суперадминистраторов.")
        return
    from bank import public_enabled as bank_enabled
    await state.clear()
    def get_enabled():
        with SessionLocal() as db:
            return bank_enabled(db)
    enabled = await asyncio.to_thread(get_enabled)
    await message.answer("🏦 SCM E БАНК — ВИДИМОСТЬ ПОЛЬЗОВАТЕЛЯМ\n\n" +
        ("🟢 Включён" if enabled else "🔴 Скрыт") +
        "\n\nДиректорам и сотрудникам доступен всегда. Кнопка пользователей появится в главном меню под «🎟 УЧАСТВОВАТЬ» при следующем открытии главного меню.",
        reply_markup=_bank_access_keyboard(enabled))

