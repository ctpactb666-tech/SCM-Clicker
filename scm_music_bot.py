"""SCM MUSIC Telegram controls and launcher, separate from both games.

Only SCM root superadmins may toggle public visibility. SCM administrators
and superadmins can preview while public access is switched off.
"""
import os
from urllib.parse import urlsplit

from aiogram import F, Router
from aiogram.types import (Message, CallbackQuery, InlineKeyboardMarkup,
                           InlineKeyboardButton, WebAppInfo)

from scm_music import ROOT_IDS, public_enabled, toggle_public, check_access
from models import SessionLocal

router = Router(name="scm_music")


def _music_url() -> str:
    from config import config
    source = (os.getenv("BOTHOST_PUBLIC_URL") or config.MINIAPP_API_URL
              or config.MINIAPP_URL or "").strip()
    parsed = urlsplit(source)
    if parsed.scheme != "https" or not parsed.netloc:
        return ""
    return parsed.scheme + "://" + parsed.netloc + "/music"


def _music_control_markup(enabled: bool):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="🔴 Выключить для пользователей" if enabled
                 else "🟢 Включить для пользователей",
            callback_data="music:public:toggle")],
        [InlineKeyboardButton(text="🎧 Предпросмотр плеера",
                              callback_data="music:preview")],
    ])


def _music_control_text(enabled: bool) -> str:
    return (
        "🎵 SCM MUSIC — УПРАВЛЕНИЕ\n\n"
        "Доступ обычных участников: " +
        ("🟢 ВКЛЮЧЁН" if enabled else "🔴 ВЫКЛЮЧЕН") +
        "\n\nАдминистраторы и суперадминистраторы всегда видят SCM MUSIC "
        "в главном меню и могут открыть плеер для проверки. "
        "Переключатель влияет только на обычных пользователей.\n\n"
        "Сейчас подключён только макет интерфейса. "
        "Музыкальные каталоги, импорт и воспроизведение подключим отдельно.\n"
        "Изменение не затрагивает SCM Clicker, рулетку и сборы."
    )


@router.message(F.chat.type == "private", F.text == "🎵 Доступ к SCM MUSIC")
async def music_control_menu(message: Message):
    if not message.from_user or message.from_user.id not in ROOT_IDS:
        await message.answer("⛔ Только для суперадминистраторов SCM.")
        return
    with SessionLocal() as db:
        enabled = public_enabled(db)
    await message.answer(_music_control_text(enabled),
                         reply_markup=_music_control_markup(enabled))


@router.callback_query(F.data == "music:public:toggle")
async def music_control_toggle(callback: CallbackQuery):
    if not callback.from_user or callback.from_user.id not in ROOT_IDS:
        await callback.answer("Только для суперадминистраторов", show_alert=True)
        return
    enabled = toggle_public()
    await callback.message.edit_text(
        _music_control_text(enabled) +
        "\n\nЧтобы увидеть изменение, обновите главное меню бота.",
        reply_markup=_music_control_markup(enabled),
    )
    await callback.answer("Доступ к SCM MUSIC обновлён")


@router.callback_query(F.data == "music:preview")
async def music_preview(callback: CallbackQuery):
    if not callback.from_user or callback.from_user.id not in ROOT_IDS:
        await callback.answer("Только для суперадминистраторов", show_alert=True)
        return
    url = _music_url()
    if not url:
        await callback.answer("HTTPS-адрес Mini App не настроен", show_alert=True)
        return
    await callback.message.answer(
        "🎵 SCM MUSIC — предпросмотр оформления для администрации.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🎧 Открыть SCM MUSIC",
                                 web_app=WebAppInfo(url=url))
        ]]),
    )
    await callback.answer()


@router.message(F.chat.type == "private", F.text == "🎵 SCM MUSIC")
async def music_launch(message: Message):
    if not message.from_user:
        return
    result = await check_access(message.from_user.id)
    if not result["allowed"]:
        await message.answer(result["reason"])
        return
    url = _music_url()
    if not url:
        await message.answer("SCM MUSIC пока не настроен: требуется HTTPS Mini App.")
        return
    await message.answer(
        "🎵 SCM MUSIC\n\nЛичный музыкальный плеер SCM PARTY. "
        "Пока доступен предварительный интерфейс; каталоги подключим позднее.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🎧 Открыть SCM MUSIC",
                                 web_app=WebAppInfo(url=url))
        ]]),
    )
