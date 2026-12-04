"""Read-only SCM Party Android home-screen projection.

The future native authentication layer must supply a verified Telegram ID.
This module does not expose HTTP routes or issue credentials.
"""
from datetime import datetime, timezone
import os
import re
from giveaway_naming import event_title, event_button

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
        if active and role != "ticket" and f"{role}_confirmed" in state and f"{role}_pending" in state:
            confirmed = max(0, int(state[f"{role}_confirmed"]))
            pending = max(0, int(state[f"{role}_pending"]))
            counters[role].update(confirmed=confirmed, pending=pending, occupied=confirmed+pending)
    available = []
    if active:
        for role in ("dealer", "sponsor", "guest"):
            if counters[role]["free"] and (role != "dealer" or counters["ticket"]["free"]):
                available.append(role)
    mode = state.get("guest_mode") if active else None
    if mode == "none" and "guest" in available:
        available.remove("guest")
    diamonds_only = bool(active and counters["sponsor"]["limit"] > 0 and counters["dealer"]["limit"] == 0 and (counters["guest"]["limit"] == 0 or mode == "none"))
    return {
        "slot": slot, "open": active, "time": state.get("time") or None,
        "diamonds_only": diamonds_only,
        "min_diamonds": max(1, int(state["min_diamonds"])) if active and state.get("min_diamonds") is not None else None,
        "capacity": counters, "available_roles": available,
        "guest_mode": mode, "guest_cost_e": max(0, int(state.get("guest_cost") or 0)) if active and mode in ("e", "legacy") else 0,
    }


def round_details(db, slot):
    """Live configuration and quotas, without payment credentials or personal data."""
    from collection_announcements import _day_capacity, _evening_capacity
    from config import config
    card=capacity_card(slot, _day_capacity(db) if slot==1 else _evening_capacity(db))
    if not card['open']:
        return card
    if slot==1:
        minimum=int(db._primary_live_setting('min_tickets_override','3'))
        diamonds=int(db._primary_live_setting('min_ruby_override','200'))
        price=int(db._primary_live_setting('price_per_ticket',str(config.PRICE_PER_TICKET)))
        # The payment guard reserves dealer top-ups with a submitted proof too.
        from models import Participant, ParticipantRole
        pending_topups=db.db.query(Participant).filter(
            Participant.role==ParticipantRole.DONAT, Participant.pending_role==ParticipantRole.DONAT,
            Participant.receipt_status=='pending', Participant.receipt_file_id.is_not(None)).all()
        reserved=sum(max(0,int(p.pending_tickets or 0)) for p in pending_topups if p.receipt_file_id.strip())
        tickets=card['capacity']['ticket']
        tickets['free']=max(0,tickets['free']-reserved)
        tickets['occupied']=tickets['limit']-tickets['free']
    else:
        limits=db.get_collection_two_thresholds()
        minimum=limits['min_tickets']; diamonds=limits['min_ruby']
        tariffs=db.get_collection_two_tariffs()
        price=tariffs[0] if tariffs else None
    card['min_diamonds']=max(1,diamonds)
    card['terms']={'min_tickets':max(1,minimum),'min_diamonds':max(1,diamonds),
                   'ticket_price':price if price is not None and price>0 else None,
                   'guest_cost_e':card['guest_cost_e']}
    if card['capacity']['ticket']['free']<card['terms']['min_tickets']:
        card['available_roles']=[r for r in card['available_roles'] if r!='dealer']
    return card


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


def public_giveaway(db):
    """Project the existing published Telegram giveaway; never expose payment details."""
    giveaway = db.get_active_giveaway()
    if giveaway is None or not giveaway.is_active:
        return None
    participants = db.get_giveaway_participants(giveaway.id, status="paid")
    grouped = {}
    for p in participants:
        grouped[p.user_id] = grouped.get(p.user_id, 0) + max(0, int(p.tickets or 0))
    threshold = max(1, int(giveaway.raffle_threshold or 1))
    username = os.getenv("BOT_USERNAME", "")
    return {
        "id": giveaway.id, "title": event_title(giveaway.description),
        "button": event_button(giveaway.description), "description": str(giveaway.description or ""),
        "media": None,  # Native artwork is fetched separately; never expose Telegram media.
        "day": giveaway.event_day, "month": giveaway.event_month,
        "year": giveaway.event_year, "time": giveaway.event_time or "",
        "total_tickets": max(0, int(giveaway.total_tickets or 0)),
        "min_tickets": max(1, int(giveaway.min_tickets or 1)),
        "raffle_threshold": threshold, "confirmed_tickets": sum(grouped.values()),
        "participants": len(grouped), "eligible": sum(v >= threshold for v in grouped.values()),
        "bot_username": username if re.fullmatch(r"[A-Za-z0-9_]{5,32}", username) else None,
    }


def read_home(db, verified_telegram_id):
    """Call only after native session authentication; recheck current SCM access."""
    if type(verified_telegram_id) is not int or not 0 < verified_telegram_id < 2**63:
        raise ValueError("Invalid Telegram ID")
    from account_access import native_access_reason
    from party_android_game_profiles import profile_list
    from collection_announcements import _day_capacity, _evening_capacity
    from config import config
    root = verified_telegram_id in config.ADMIN_IDS
    dynamic = db._primary_live_setting("dynamic_admin_ids", "")
    staff = root or str(verified_telegram_id) in {v.strip() for v in dynamic.split(",")}
    denied = native_access_reason(db.db, verified_telegram_id)
    if denied:
        raise PermissionError(denied)
    day, evening = _day_capacity(db), _evening_capacity(db)
    if day["open"]: day["min_diamonds"] = int(db._primary_live_setting("min_ruby_override", "200"))
    if evening["open"]: evening["min_diamonds"] = db.get_collection_two_thresholds()["min_ruby"]
    profiles=profile_list(db,verified_telegram_id)
    identities={p['slot']:(p['nickname'],p['tag']) for p in profiles['profiles']}
    result = home_payload(
        "superadmin" if root else "admin" if staff else "user",
        identities.get(profiles['active']) or identities.get(1),
        day, evening,
    )
    username = os.getenv("BOT_USERNAME", "")
    # Private, authenticated home response: the client need not await a second
    # profile request just to learn its own actor ID for notification routing.
    result["profile"]["uid"] = verified_telegram_id
    result["events"] = {"giveaway": public_giveaway(db), "bot_username": username if re.fullmatch(r"[A-Za-z0-9_]{5,32}", username) else None}
    return result
