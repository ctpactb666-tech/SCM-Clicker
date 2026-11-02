"""Restrict SCM Clicker and Roulette to the PRIMARY SCM game profile.

A secondary SCM profile is an alternate game nickname (virtual negative ID),
not a separate Telegram account. This policy checks the selected SCM profile,
not a nickname supplied by the client. All earning/spending endpoints check
the actual BOT Settings row, even when a game was opened before switching.
"""
from __future__ import annotations

from aiohttp import web

from models import SessionLocal as BotSessionLocal, Settings


PRIMARY_ONLY_MESSAGE = (
    "⛔ SCM Clicker и рулетка доступны только с ОСНОВНОГО игрового "
    "профиля SCM Party. Сейчас выбран второй профиль. "
    "Откройте SCM Bot → «👤 Профиль» → «Основной профиль» "
    "и затем заново откройте игру."
)


def secondary_game_profile_selected(telegram_id: int) -> bool:
    """Read live primary/secondary selection using the REAL Telegram ID.

    Deliberately no TTL cache: after switching to profile #2, an existing
    WebView must not be able to sneak in a final tap, purchase or spin.
    """
    uid = int(telegram_id)
    if uid <= 0:
        raise ValueError("Invalid Telegram user ID")
    with BotSessionLocal() as session:
        value = session.query(Settings.value).filter(
            Settings.key == f"active_profile_{uid}"
        ).scalar()
    return value == "2"


def require_unblocked_game_account(telegram_id):
    from account_access import access_reason
    from json import dumps
    with BotSessionLocal() as session:
        reason = access_reason(session, telegram_id, staff=True)
    if reason:
        raise web.HTTPForbidden(text=dumps({'error': reason, 'account_blocked': True}, ensure_ascii=False),
                                content_type='application/json')


def require_primary_game_profile(telegram_id: int):
    """Check live registration, blocklist and selected profile for both games."""
    from account_access import access_reason, REGISTRATION_REQUIRED, SCM_ADMIN_URL
    from utils import is_super_admin
    from json import dumps
    with BotSessionLocal() as session:
        reason = access_reason(session, telegram_id, staff=is_super_admin(int(telegram_id)))
    if reason:
        raise web.HTTPForbidden(text=dumps({'error': reason,
                                          'registration_required': reason == REGISTRATION_REQUIRED,
                                          'account_blocked': reason != REGISTRATION_REQUIRED,
                                          'contact_url': SCM_ADMIN_URL}, ensure_ascii=False),
                                content_type='application/json')
    if secondary_game_profile_selected(telegram_id):
        from json import dumps
        raise web.HTTPForbidden(
            text=dumps({
                "error": PRIMARY_ONLY_MESSAGE,
                "secondary_profile_forbidden": True,
            }, ensure_ascii=False),
            content_type="application/json",
        )
