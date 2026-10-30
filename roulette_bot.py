"""Telegram entrypoints for SCM roulette.

Only root superadmins can turn public access on/off.
Admins can preview while the public gate is closed.
"""
import os
from urllib.parse import urlsplit

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo

from models import SessionLocal
from roulette import ROOT_IDS, allowed, public_enabled, toggle_public

router = Router(name="scm_roulette")


def _miniapp_url():
    from config import config
    source = (os.getenv("BOTHOST_PUBLIC_URL") or config.MINIAPP_API_URL or config.MINIAPP_URL).strip()
    # The Clicker may be configured with an index.html path or ?api=...
    # Roulette runs on the same server but at /roulette, not at /index.html/roulette.
    parts = urlsplit(source)
    if parts.scheme != "https" or not parts.netloc:
        return ""
    return parts.scheme + "://" + parts.netloc + "/roulette"


def _toggle_keyboard(enabled):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="🔴 Выключить для пользователей" if enabled else "🟢 Включить для пользователей",
            callback_data="roulette:public:toggle")],
    ])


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

    # Do not leave an old registration/admin FSM state active: otherwise
    # a game button could be interpreted as a nickname, amount, or receipt.
    await state.clear()
    await message.answer(
        "🎮 НАШИ ИГРЫ — SCM PARTY\n\n"
        "Выберите игру кнопкой под строкой ввода.\n"
        "После выбора нажмите «Открыть», чтобы запустить её в Telegram.\n\n"
        "🎟 Ваши выигранные пропуска доступны в «Мои пропуска».\n"
        "Для возврата нажмите «🔙 Главное меню».",
        reply_markup=Keyboards.games_keyboard(is_admin_user=show_roulette),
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
        [InlineKeyboardButton(text="🎟 Мои бесплатные пропуска", callback_data="roulette:pass:list")],
    ])
    await message.answer("🎰 SCM PARTY — Колесо удачи\n\nОткрывайте рулетку кнопкой ниже.", reply_markup=keyboard)


@router.message(F.chat.type == "private", F.text == "🎰 Доступ к рулетке")
async def roulette_super_admin_menu(message: Message):
    uid = message.from_user.id
    if uid not in ROOT_IDS:
        await message.answer("⛔ Только суперадминистратор может включать рулетку для участников.")
        return
    with SessionLocal() as db:
        enabled = public_enabled(db)
    await message.answer(
        "👑 Рулетка SCM PARTY\n\n"
        "Для администрации: доступна всегда.\n"
        "Для остальных пользователей: " + ("🟢 ВКЛЮЧЕНА" if enabled else "🔴 ВЫКЛЮЧЕНА") +
        "\n\nИзменение этой настройки не меняет балансы и не влияет на сборы.",
        reply_markup=_toggle_keyboard(enabled),
    )


@router.callback_query(F.data == "roulette:public:toggle")
async def roulette_toggle(callback: CallbackQuery):
    if callback.from_user.id not in ROOT_IDS:
        await callback.answer("Только для суперадминистраторов", show_alert=True)
        return
    enabled = toggle_public()
    await callback.message.edit_text(
        "👑 Рулетка SCM PARTY\n\n"
        "Для администрации: доступна всегда.\n"
        "Для остальных пользователей: " + ("🟢 ВКЛЮЧЕНА" if enabled else "🔴 ВЫКЛЮЧЕНА") +
        "\n\nКнопка появится в главном меню пользователей при следующем открытии меню.",
        reply_markup=_toggle_keyboard(enabled),
    )
    await callback.answer("Доступ обновлён")


async def _send_passes(message, telegram_id):
    from roulette_features import available_guest_passes
    from models import Participant
    with SessionLocal() as db:
        registered = bool(db.query(Participant.user_id).filter_by(user_id=telegram_id).first())
    if not registered:
        await message.answer("Сначала зарегистрируйтесь в SCM Bot. Пропуск сохраняется в рулетке.")
        return
    passes = available_guest_passes(telegram_id)
    if not passes:
        await message.answer(
            "🎟 У вас пока нет неиспользованных пропусков.\n"
            "Они выпадают в рулетке SCM PARTY и отображаются в «Моих призах»."
        )
        return
    rows = [[InlineKeyboardButton(
        text=f"🎟 {p['title']} · №{p['id']}",
        callback_data=f"roulette:pass:choose:{p['id']}"
    )] for p in passes[:20]]
    await message.answer(
        f"🎟 Ваши бесплатные пропуска: {len(passes)}\n\n"
        "Один пропуск заменяет оплату ОДНОГО гостевого места за Е "
        "в открытом сборе №1 или №2. Е-баллы при применении не списываются.\n"
        "Пропуск не расходуется, если мест нет или гости за Е отключены.\n\n"
        "Выберите пропуск, затем сбор:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.message(F.chat.type == "private", F.text == "🎟 Мои пропуска")
@router.message(F.chat.type == "private", Command("passes"))
@router.message(F.chat.type == "private", F.text.regexp(r"^/start(?:@\w+)? roulette_pass$"))
async def roulette_my_passes(message: Message):
    await _send_passes(message, message.from_user.id)


@router.callback_query(F.data == "roulette:pass:list")
async def roulette_passes_list(callback: CallbackQuery):
    if callback.message.chat.type != "private":
        await callback.answer("Откройте личный чат с ботом.", show_alert=True)
        return
    await _send_passes(callback.message, callback.from_user.id)
    await callback.answer()


@router.callback_query(F.data.startswith("roulette:pass:choose:"))
async def roulette_pass_choose(callback: CallbackQuery):
    from roulette_features import available_guest_passes
    if callback.message.chat.type != "private":
        await callback.answer("Только в личном чате.", show_alert=True)
        return
    try:
        pass_id = int(callback.data.rsplit(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Некорректный пропуск", show_alert=True)
        return
    if not any(p["id"] == pass_id for p in available_guest_passes(callback.from_user.id)):
        await callback.answer("Пропуск уже использован или недоступен", show_alert=True)
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="☀️ Применить к сбору №1",
                              callback_data=f"roulette:pass:pick:1:{pass_id}")],
        [InlineKeyboardButton(text="🌙 Применить к сбору №2",
                              callback_data=f"roulette:pass:pick:2:{pass_id}")],
        [InlineKeyboardButton(text="⬅️ Назад к пропускам", callback_data="roulette:pass:list")]
    ])
    await callback.message.answer(
        "🎟 Выберите сбор для бесплатного гостевого пропуска.\n"
        "Должен быть открыт набор гостей именно за Е-баллы. "
        "В режиме рандомайзера и «Без гостей» пропуск неприменим.",
        reply_markup=keyboard,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("roulette:pass:pick:"))
async def roulette_pass_pick(callback: CallbackQuery):
    from database import Database
    from roulette_features import available_guest_passes
    from handlers import check_subscription
    if callback.message.chat.type != "private":
        await callback.answer("Только в личном чате.", show_alert=True)
        return
    try:
        _, _, _, slot_s, pass_s = callback.data.split(":")
        slot, pass_id = int(slot_s), int(pass_s)
        if slot not in (1, 2) or pass_id < 1:
            raise ValueError()
    except (ValueError, IndexError):
        await callback.answer("Неверные данные", show_alert=True)
        return
    subscribed, reason = await check_subscription(callback.bot, callback.from_user.id)
    if not subscribed:
        await callback.answer(reason[:180], show_alert=True)
        return
    if not any(p["id"] == pass_id for p in available_guest_passes(callback.from_user.id)):
        await callback.answer("Этот пропуск уже недоступен", show_alert=True)
        return
    with Database() as db:
        profile_id = db.get_effective_user_id(callback.from_user.id)
        if not db._valid_collection_profile_id(profile_id):
            await callback.answer("Сначала зарегистрируйте игровой профиль", show_alert=True)
            return
        if slot == 1:
            opened = db._primary_live_setting("collection_open", "0") == "1"
            mode = db._primary_guest_mode()
            seats = db._primary_capacity_limits()["guest"]
            info = f"Режим гостей: {mode}; максимум мест: {seats}"
            possible = opened and mode in ("e", "legacy") and seats > 0
        else:
            item = db.get_collection_slot(2)
            offer = db.get_collection_two_e_guest_availability()
            possible = bool(item and item.status == "open" and offer["available"] > 0)
            info = f"Свободных мест за Е: {offer['available']}"
    if not possible:
        await callback.answer("В этом сборе нет доступных гостевых мест за Е. Пропуск сохранён.", show_alert=True)
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text=f"✅ Стать гостем сбора №{slot} за пропуск (0 Е)",
            callback_data=f"roulette:pass:use:{slot}:{pass_id}:{profile_id}")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data=f"roulette:pass:choose:{pass_id}")],
    ])
    await callback.message.answer(
        f"🎟 Пропуск №{pass_id} · сбор №{slot}\n"
        f"Игровой профиль: {profile_id}\n"
        f"{info}\n\n"
        "Стоимость: 0 Е. Пропуск расходуется только после подтверждённой записи.\n"
        "После нажатия откройте профиль бота для проверки участия.",
        reply_markup=keyboard,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("roulette:pass:use:"))
async def roulette_pass_use(callback: CallbackQuery):
    from roulette_features import apply_guest_pass
    from handlers import (check_subscription, update_party_slots_message,
                          update_collection_two_slots_message,
                          notify_collection_two_superadmins)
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


