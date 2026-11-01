"""Regular admin panel: replace the game collector in SCM round #1 or #2.

Only the existing collector nickname/tag are edited. Wizards and receipts are
unaffected; already sent invitations cannot be silently rewritten.
"""
from __future__ import annotations

import logging
from html import escape

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from collector_config import (
    collector_round_token, configured_collector, parse_collector_step,
    replace_round_collector,
)
from database import Database
from keyboards import Keyboards
from utils import is_admin

logger = logging.getLogger(__name__)
router = Router(name="admin_collector_editor")

BUTTON = "✏️ Изменить собирателя"


class CollectorEditStates(StatesGroup):
    waiting_value = State()
    waiting_confirmation = State()


def _choose_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="☀️ Сбор №1", callback_data="admin_collector_edit:1")],
        [InlineKeyboardButton(text="🌙 Сбор №2", callback_data="admin_collector_edit:2")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_collector_cancel")],
    ])


def _confirm_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Сохранить собирателя", callback_data="admin_collector_save")],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="admin_collector_cancel")],
    ])


def _is_private_staff(event):
    return (event.from_user is not None and
            getattr(event.message.chat if isinstance(event, CallbackQuery)
                    else event.chat, "type", None) == "private" and
            is_admin(event.from_user.id))


@router.message(StateFilter(None), F.text == BUTTON)
async def admin_collector_edit_open(message: Message):
    if not _is_private_staff(message):
        return
    await message.answer(
        "✏️ ИЗМЕНИТЬ СОБИРАТЕЛЯ\\n\\n"
        "Выберите сбор. Изменяются только игровой ник и игровой тег "
        "собирателя текущего раунда.",
        reply_markup=_choose_keyboard(), parse_mode=None,
    )


@router.callback_query(F.data.regexp(r"^admin_collector_edit:[12]$"))
async def admin_collector_edit_select(callback: CallbackQuery, state: FSMContext):
    if not _is_private_staff(callback):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    slot = int(callback.data.rsplit(":", 1)[1])
    with Database() as db:
        if not db.is_collection_roster_open(slot):
            await callback.answer(f"Сбор №{slot} закрыт.", show_alert=True)
            return
        token = collector_round_token(db, slot)
        collector = configured_collector(db, slot)
    if not token or not collector:
        await callback.answer("Сначала настройте собирателя при создании сбора.", show_alert=True)
        return
    await state.clear()
    await state.update_data(collector_edit_slot=slot, collector_edit_token=str(token))
    await state.set_state(CollectorEditStates.waiting_value)
    await callback.message.answer(
        f"✏️ Сбор №{slot}\\n\\n"
        f"Сейчас собиратель: {collector['nick']}\\n"
        f"Игровой тег: {collector['tag']}\\n\\n"
        "Отправьте новые данные одним сообщением:\\n"
        "НовыйНик | НовыйТег\\n\\n"
        "Или напишите «Отмена».",
        parse_mode=None,
    )
    await callback.answer()


@router.message(CollectorEditStates.waiting_value)
async def admin_collector_edit_value(message: Message, state: FSMContext):
    if not _is_private_staff(message):
        return
    text = (message.text or "").strip()
    if text.casefold() in ("отмена", "/cancel", "🔙 назад", "⬅️ назад"):
        await state.clear()
        await message.answer("Замена собирателя отменена.",
                             reply_markup=Keyboards.admin_manage_scm_reply(), parse_mode=None)
        return
    try:
        nick, tag = parse_collector_step(text)
    except ValueError as exc:
        await message.answer(f"⚠️ {exc}\\nПример: ИгровойНик | ИгровойТег",
                             parse_mode=None)
        return
    data = await state.get_data()
    slot = data.get("collector_edit_slot")
    if slot not in (1, 2):
        await state.clear()
        await message.answer("Выбор сбора устарел. Откройте изменение заново.", parse_mode=None)
        return
    await state.update_data(collector_edit_nick=nick, collector_edit_tag=tag)
    await state.set_state(CollectorEditStates.waiting_confirmation)
    await message.answer(
        f"✅ Подтвердите замену собирателя сбора №{slot}:\\n\\n"
        f"🎮 Ник: {nick}\\n🏷 Тег: {tag}\\n\\n"
        "Участники, чеки и условия сбора не изменятся.",
        reply_markup=_confirm_keyboard(), parse_mode=None,
    )


@router.message(CollectorEditStates.waiting_confirmation)
async def admin_collector_edit_unexpected(message: Message, state: FSMContext):
    if not _is_private_staff(message):
        return
    if (message.text or "").strip().casefold() in ("отмена", "/cancel", "🔙 назад", "⬅️ назад"):
        await state.clear()
        await message.answer("Замена собирателя отменена.",
                             reply_markup=Keyboards.admin_manage_scm_reply(), parse_mode=None)
    else:
        await message.answer("Нажмите «✅ Сохранить собирателя» или «❌ Отмена» под предыдущим сообщением.",
                             parse_mode=None)


@router.callback_query(F.data == "admin_collector_save")
async def admin_collector_edit_save(callback: CallbackQuery, state: FSMContext):
    if not _is_private_staff(callback):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    if await state.get_state() != CollectorEditStates.waiting_confirmation.state:
        await callback.answer("Подтверждение устарело. Начните заново.", show_alert=True)
        return
    data = await state.get_data()
    slot = data.get("collector_edit_slot")
    nick = data.get("collector_edit_nick")
    tag = data.get("collector_edit_tag")
    token = data.get("collector_edit_token")
    try:
        with Database() as db:
            result = replace_round_collector(db, slot, nick, tag, expected_token=token)
    except ValueError as exc:
        await state.clear()
        await callback.answer(str(exc)[:180], show_alert=True)
        await callback.message.answer("⚠️ Собиратель не изменён. Откройте меню заново.",
                                      reply_markup=Keyboards.admin_manage_scm_reply(),
                                      parse_mode=None)
        return
    except Exception:
        logger.exception("SCM_COLLECTOR_EDIT_FAILED slot=%s admin=%s", slot, callback.from_user.id)
        await callback.answer("Ошибка сохранения собирателя.", show_alert=True)
        return
    await state.clear()
    logger.info("SCM_COLLECTOR_CHANGED slot=%s admin=%s token=%s",
                slot, callback.from_user.id, token)
    await callback.message.answer(
        f"✅ Собиратель сбора №{result['slot']} изменён!\\n\\n"
        f"🎮 Игровой ник: {result['nick']}\\n"
        f"🏷 Игровой тег: {result['tag']}\\n\\n"
        "Новое имя будет использовано при дальнейшей публикации списка и приглашений.",
        reply_markup=Keyboards.admin_manage_scm_reply(), parse_mode=None,
    )
    await callback.answer()


@router.callback_query(F.data == "admin_collector_cancel")
async def admin_collector_edit_cancel(callback: CallbackQuery, state: FSMContext):
    if not _is_private_staff(callback):
        await callback.answer("Недостаточно прав", show_alert=True)
        return
    await state.clear()
    await callback.message.answer("Замена собирателя отменена.",
                                  reply_markup=Keyboards.admin_manage_scm_reply(),
                                  parse_mode=None)
    await callback.answer()
