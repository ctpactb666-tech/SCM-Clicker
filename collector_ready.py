"""Ready-round check for one-tap invitations, without cross-slot fallbacks."""
import json
from collector_config import configured_collector, collector_round_token
from models import ParticipantRole


def ready_invite_snapshot(db, slot):
    if slot not in (1, 2) or not db.is_collection_roster_open(slot):
        return None
    collector = configured_collector(db, slot)
    token = collector_round_token(db, slot)
    if not collector or not token:
        return None
    if slot == 1:
        if db.get_setting("collection_1_game_invite_published_token", "") == str(token):
            return None
        from config import config
        max_d = int(db.get_setting("max_donat", str(config.MAX_DONAT)))
        max_r = int(db.get_setting("max_ruby", str(config.MAX_RUBY)))
        if max_d <= 0 and max_r <= 0:
            return None
        is_test = db.get_setting("collection_test_mode", "0") == "1"
        people = db.get_current_collection_roster(1)
        eligible = [p for p in people if p.role == ParticipantRole.GUEST or (
            p.role in (ParticipantRole.DONAT, ParticipantRole.RUBY)
            and (p.paid or (is_test and p.approved_at is not None)))]
        dealers = [p for p in eligible if p.role == ParticipantRole.DONAT]
        sponsors = [p for p in eligible if p.role == ParticipantRole.RUBY]
        guests = [p for p in eligible if p.role == ParticipantRole.GUEST]
        max_t = int(db.get_setting("max_tickets", "0") or 0)
        tickets = sum(max(0, int(p.tickets or 0)) for p in dealers)
        if max_d > 0 and len(dealers) < max_d and not (max_t > 0 and tickets >= max_t):
            return None
        if max_r > 0 and len(sponsors) < max_r:
            return None
        if db.get_pending_receipts():
            return None
        guest_mode = db.get_setting("guest_admission_mode", "none")
        max_g = int(db.get_setting("max_guest", "0") or 0)
        if max_g > 0 and max_d > 0:
            if guest_mode == "random":
                if db.get_setting("randomizer_triggered", "0") != "1":
                    return None
            elif guest_mode not in ("none", "e") and len(guests) < max_g:
                return None
        count = len(eligible)
    else:
        record = db.get_collection_slot(2)
        if record is None or record.status != "open":
            return None
        try:
            settings = json.loads(record.settings_json or "{}")
        except (TypeError, ValueError):
            return None
        if not isinstance(settings, dict) or settings.get("game_invitation"):
            return None
        capacity = db.get_collection_two_capacity()
        d, r, t, g = (capacity[key] for key in ("donat", "ruby", "tickets", "guest"))
        if d["limit"] <= 0 and r["limit"] <= 0:
            return None
        if (d["limit"] > 0 and d["confirmed"] < d["limit"]
                and not (t["limit"] > 0 and t["confirmed"] >= t["limit"])):
            return None
        if r["limit"] > 0 and r["confirmed"] < r["limit"]:
            return None
        if (d["unconfirmed"] or r["unconfirmed"]
                or t.get("pending_registrations") or t.get("pending_topups")):
            return None
        guest_mode = settings.get("guest_admission_mode", "none")
        if g["limit"] > 0 and d["limit"] > 0:
            if guest_mode == "random":
                if not settings.get("randomizer_triggered") and g["confirmed"] < g["limit"]:
                    return None
            elif guest_mode not in ("none", "e") and g["confirmed"] < g["limit"]:
                return None
        count = len(db.get_collection_two_invite_recipients(None))
    if count == 0:
        return None
    return {"slot": slot, "token": str(token),
            "collector_nick": collector["nick"], "collector_tag": collector["tag"],
            "participants": count}
