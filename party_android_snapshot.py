"""Read-only SCM Party Android home-screen projection.

The future native authentication layer must supply a verified Telegram ID.
This module does not expose HTTP routes or issue credentials.
"""
from datetime import datetime, timezone

SCHEMA_VERSION = 1
REFRESH_SECONDS = 30
ROLES = ("dealer", "sponsor", "guest", "ticket")


def capacity_card(slot, state):
    """Convert the existing Telegram board counters to a stable mobile DTO."""
    if slot not in (1, 2):
        raise ValueError("Unknown collection")
    active = state.get("open") is True
    counters = {}
    for role in ROLES:
        limit = max(0, int(state.get(f"{role}_limit") or 0)) if active else 0
        free = min(limit, max(0, int(state.get(f"{role}_free") or 0))) if active else 0
        counters[role] = {"limit": limit, "free": free, "occupied": limit - free}
    available = []
    if active:
        for role in ("dealer", "sponsor", "guest"):
            if counters[role]["free"] and (role != "dealer" or counters["ticket"]["free"]):
                available.append(role)
    mode = state.get("guest_mode") if active else None
    if mode == "none" and "guest" in available:
        available.remove("guest")
    return {
        "slot": slot, "open": active, "time": state.get("time") or None,
        "capacity": counters, "available_roles": available,
        "guest_mode": mode, "guest_cost_e": max(0, int(state.get("guest_cost") or 0)) if active and mode in ("e", "legacy") else 0,
    }


def home_payload(role, identity, day, evening, *, now=None):
    if role not in ("user", "admin", "superadmin"):
        raise ValueError("Unknown SCM role")
    nickname, tag = identity or (None, None)
    return {
        "schema_version": SCHEMA_VERSION,
        "refresh_seconds": REFRESH_SECONDS,
        "updated_at": (now or datetime.now(timezone.utc)).isoformat(),
        "profile": {"nickname": nickname, "tag": tag, "role": role},
        "collections": [capacity_card(1, day), capacity_card(2, evening)],
    }


def read_home(db, verified_telegram_id):
    """Call only after native session authentication; recheck current SCM access."""
    if type(verified_telegram_id) is not int or not 0 < verified_telegram_id < 2**63:
        raise ValueError("Invalid Telegram ID")
    from account_access import native_access_reason, registered_identity
    from collection_announcements import _day_capacity, _evening_capacity
    from config import config
    root = verified_telegram_id in config.ADMIN_IDS
    dynamic = db._primary_live_setting("dynamic_admin_ids", "")
    staff = root or str(verified_telegram_id) in {v.strip() for v in dynamic.split(",")}
    denied = native_access_reason(db.db, verified_telegram_id)
    if denied:
        raise PermissionError(denied)
    return home_payload(
        "superadmin" if root else "admin" if staff else "user",
        registered_identity(db.db, verified_telegram_id),
        _day_capacity(db), _evening_capacity(db),
    )
