"""Telegram entrypoints for SCM roulette.

Only root superadmins can turn public access on/off.
Admins can preview while the public gate is closed.
"""
import os
from urllib.parse import urlsplit

from aiogram import F, Router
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
        [InlineKeyboardButton(text="🎰 Открыть рулетку SCM", web_app=WebAppInfo(url=url))]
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
