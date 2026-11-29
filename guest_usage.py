"""Superadmin audit: E wallet debits and guest pass usage.

The existing E ledger is authoritative for paid admissions. Pass history is
stored separately in Settings, atomically with applying/returning a pass.
Old pass inventory may not identify its collection; never guess.
"""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import json
from sqlalchemy import DateTime, String, cast, inspect, text
from sqlalchemy.orm import aliased
from models import Settings, PlusPoint, Participant, NicknameRegistry, BotUserBlock
from config import config

PREFIX = "guest_pass_usage:"


def utc_naive(dt):
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


def display_time(dt):
    return utc_naive(dt).replace(tzinfo=timezone.utc).astimezone(ZoneInfo(config.BOT_TIMEZONE))


def pass_key(item):
    return PREFIX + utc_naive(item.activated_at).isoformat(timespec="microseconds") + ":" + str(item.id)


def record_pass(db, item, slot, profile, *, returned=False):
    if item.activated_at is None:
        return
    key = pass_key(item)
    row = db.db.query(Settings).filter_by(key=key).first()
    if row is None:
        person = db.get_participant(profile)
        data = {"id": item.id, "uid": int(item.user_id), "profile": profile,
                "slot": slot, "at": utc_naive(item.activated_at).isoformat(),
                "name": (person.game_nickname or person.name or "") if person else "",
                "tag": (person.game_tag or "") if person else ""}
        row = Settings(key=key, value="")
        db.db.add(row)
    else:
        data = json.loads(row.value)
    data["returned"] = returned
    if returned:
        data["returned_at"] = datetime.utcnow().isoformat()
    row.value = json.dumps(data, ensure_ascii=False)


def collect_usage(db, days=7, offset=0, slot=0, method=0, *, now=None):
    """Net successful admissions and separately displayed refunded operations."""
    if days not in (7, 14, 30) or not 0 <= offset <= 12 or slot not in (0, 1, 2) or method not in (0, 1, 2):
        raise ValueError("Недопустимый фильтр")
    end = utc_naive(now or datetime.utcnow()) - timedelta(days=days * offset)
    start = end - timedelta(days=days)
    items = []
    if method != 2:
        refund = aliased(PlusPoint)
        refunded = db.db.query(refund.id).filter(
            refund.reason == "e_refund:" + cast(PlusPoint.id, String),
            refund.receiver_id == PlusPoint.receiver_id, refund.amount > 0).exists()
        # The existing E ledger uses datetime.now(), i.e. server-local time.
        lo = start.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
        hi = end.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
        reasons = ("redeem_guest", "redeem_guest2") if not slot else (
            "redeem_guest" if slot == 1 else "redeem_guest2",)
        for p, returned in db.db.query(PlusPoint, refunded.label("returned")).filter(
                PlusPoint.reason.in_(reasons), PlusPoint.amount < 0,
                PlusPoint.created_at >= lo, PlusPoint.created_at < hi).all():
            items.append({"uid": abs(p.receiver_id), "slot": 1 if p.reason == "redeem_guest" else 2,
                          "at": p.created_at.astimezone(timezone.utc).replace(tzinfo=None),
                          "kind": "e", "amount": -p.amount, "id": p.id, "returned": bool(returned)})
    if method != 1:
        seen = set()
        low = PREFIX + start.isoformat(timespec="microseconds")
        high = PREFIX + end.isoformat(timespec="microseconds")
        for row in db.db.query(Settings).filter(Settings.key >= low, Settings.key < high).all():
            if not row.key.startswith(PREFIX):
                continue
            v = json.loads(row.value)
            when = utc_naive(datetime.fromisoformat(v["at"]))
            if not start <= when < end:
                continue
            seen.add((v["id"], when))
            if slot and v["slot"] != slot:
                continue
            items.append({**v, "at": when, "kind": "pass", "amount": 0})
        if inspect(db.db.connection()).has_table("scm_roulette_inventory"):
            links = defaultdict(set)
            for row in db.db.query(Settings).filter(Settings.key.like("guest_e_payment:%")).all():
                try:
                    _, s, profile = row.key.split(":")
                    if row.value.startswith("pass:"):
                        links[(int(row.value.split(":")[1]), abs(int(profile)))].add(int(s))
                except (ValueError, AttributeError, IndexError):
                    continue
            sql = text("SELECT id,user_id,activated_at FROM scm_roulette_inventory "
                       "WHERE kind='pass' AND status='used' AND activated_at>=:start AND activated_at<:end"
                       ).columns(activated_at=DateTime())
            for pid, uid, when in db.db.execute(sql, {"start": start, "end": end}):
                when = utc_naive(when)
                if (pid, when) in seen:
                    continue
                matches = links[(pid, uid)]
                exact = next(iter(matches)) if len(matches) == 1 else 0
                if slot and exact != slot:
                    continue
                items.append({"uid": uid, "slot": exact, "at": when, "kind": "pass",
                              "amount": 0, "id": pid, "returned": False, "legacy": True})
    grouped = defaultdict(list)
    for item in sorted(items, key=lambda x: (x["at"], x["id"]), reverse=True):
        grouped[item["uid"]].append(item)
    labels = {}
    blocked = set()
    ids = list(grouped)
    for index in range(0, len(ids), 400):
        batch = ids[index:index+400]
        blocked.update(uid for uid, in db.db.query(BotUserBlock.user_id).filter(BotUserBlock.user_id.in_(batch)).all())
        for p in db.db.query(Participant).filter(Participant.user_id.in_(
                batch + [-uid for uid in batch])).all():
            uid = abs(p.user_id)
            label = labels.setdefault(uid, {"name": "", "tag": "", "search": []})
            label["search"].extend([p.game_nickname or "", p.game_tag or "", p.name or "", p.username or ""])
            if p.user_id > 0 or not label["name"]:
                label["name"] = p.game_nickname or p.name or ""
                label["tag"] = p.game_tag or ""
        for p in db.db.query(NicknameRegistry).filter(NicknameRegistry.user_id.in_(batch)).all():
            label = labels.setdefault(p.user_id, {"name": "", "tag": "", "search": []})
            label["search"].extend([p.game_nickname or "", p.game_tag or ""])
            label["name"] = p.game_nickname or label["name"]
            label["tag"] = p.game_tag or label["tag"]
    rows = []
    for uid, history in grouped.items():
        label = labels.get(uid, {"name": "", "tag": "", "search": []})
        for v in history:
            label["search"].extend([v.get("name", ""), v.get("tag", "")])
            if not label["name"] and v.get("name"):
                label["name"], label["tag"] = v["name"], v.get("tag", "")
        net = [v for v in history if not v["returned"]]
        rows.append({"uid": uid, "name": label["name"] or f"ID {uid}", "tag": label["tag"], "blocked":uid in blocked,
                     "search": " ".join([str(uid)] + label["search"]).casefold(),
                     "history": history, "e": sum(v["kind"] == "e" for v in net),
                     "pass": sum(v["kind"] == "pass" for v in net),
                     "days": len({display_time(v["at"]).date() for v in net}),
                     "returned": len(history)-len(net)})
    rows.sort(key=lambda x: (-(x["e"]+x["pass"]), -len(x["history"]), x["uid"]))
    return {"start": start, "end": end, "rows": rows}
