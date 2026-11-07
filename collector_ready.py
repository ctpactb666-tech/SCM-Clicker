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
    if db.get_setting(f"collection_ready_invite_claim_{slot}", "") == str(token):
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
                if (db.get_setting("randomizer_triggered", "0") != "1"
                        and len(guests) < max_g):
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



def manual_invite_snapshot(db, slot):
    """Return an OPEN round with confirmed recipients, regardless of limits.

    Unlike ready_invite_snapshot this intentionally permits sending invites
    before all spots fill. It does not admit unpaid players or bypass
    saved-collector/round-token and duplicate-publication safeguards.
    """
    if slot not in (1, 2) or not db.is_collection_roster_open(slot):
        return None
    collector = configured_collector(db, slot)
    token = collector_round_token(db, slot)
    if not collector or not token:
        return None
    if db.get_setting(f"collection_ready_invite_claim_{slot}", "") == str(token):
        return None
    if slot == 1:
        if db.get_setting("collection_1_game_invite_published_token", "") == str(token):
            return None
        is_test = db.get_setting("collection_test_mode", "0") == "1"
        approved = [
            p for p in db.get_current_collection_roster(1)
            if p.role == ParticipantRole.GUEST or (
                p.role in (ParticipantRole.DONAT, ParticipantRole.RUBY)
                and (p.paid or (is_test and p.approved_at is not None)))
        ]
        count = len(approved)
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
        count = len(db.get_collection_two_invite_recipients(None))
    if not count:
        return None
    return {"slot": slot, "token": str(token),
            "collector_nick": collector["nick"], "collector_tag": collector["tag"],
            "participants": count, "filled": ready_invite_snapshot(db, slot) is not None}


def invite_readiness_problems(db, slot):
    """Explain why a full-looking public board has no invitation button.

    Public occupied counts include unconfirmed receipts; readiness must use
    approved participants only. This is read-only and never bypasses checks.
    """
    if slot not in (1, 2):
        return ["Неверный номер сбора."]
    if not db.is_collection_roster_open(slot):
        return [f"Сбор №{slot} закрыт."]
    collector = configured_collector(db, slot)
    if not collector:
        return [f"Не сохранены игровой ник и тег собирателя для сбора №{slot}."]
    token = collector_round_token(db, slot)
    if not token:
        return [f"Не сохранён идентификатор текущего раунда №{slot}."]
    if slot == 1:
        if db.get_setting("collection_1_game_invite_published_token", "") == str(token):
            return ["Приглашение этого сбора уже опубликовано."]
        from config import config
        max_d = int(db.get_setting("max_donat", str(config.MAX_DONAT)))
        max_r = int(db.get_setting("max_ruby", str(config.MAX_RUBY)))
        if max_d <= 0 and max_r <= 0:
            return ["В сборе не заданы места для дилеров или спонсоров."]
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
        issues = []
        if max_d > 0 and len(dealers) < max_d and not (max_t > 0 and tickets >= max_t):
            issues.append(f"Дилеров с подтверждённой оплатой: {len(dealers)}/{max_d}.")
        if max_r > 0 and len(sponsors) < max_r:
            issues.append(f"Спонсоров с подтверждённой оплатой: {len(sponsors)}/{max_r}.")
        pending = db.get_pending_receipts()
        if pending:
            issues.append(f"Есть чеки на проверке: {len(pending)}.")
        guest_mode = db.get_setting("guest_admission_mode", "none")
        max_g = int(db.get_setting("max_guest", "0") or 0)
        if max_g > 0 and max_d > 0:
            if (guest_mode == "random" and db.get_setting("randomizer_triggered", "0") != "1"
                    and len(guests) < max_g):
                issues.append("Рандомайзер гостей ещё не проведён.")
            elif guest_mode not in ("none", "e", "random") and len(guests) < max_g:
                issues.append(f"Гостевых мест: {len(guests)}/{max_g}.")
        if not eligible:
            issues.append("Нет подтверждённых участников.")
        return issues
    record = db.get_collection_slot(2)
    if record is None or record.status != "open":
        return ["Сбор №2 закрыт."]
    try:
        settings = json.loads(record.settings_json or "{}")
    except (TypeError, ValueError):
        return ["Настройки второго сбора не удалось прочитать."]
    if not isinstance(settings, dict):
        return ["Некорректные настройки второго сбора."]
    if settings.get("game_invitation"):
        return ["Приглашение сбора №2 уже запущено."]
    capacity = db.get_collection_two_capacity()
    d, r, t, g = (capacity[key] for key in ("donat", "ruby", "tickets", "guest"))
    issues = []
    if d["limit"] <= 0 and r["limit"] <= 0:
        issues.append("В сборе №2 не настроены роли.")
    if d["limit"] > 0 and d["confirmed"] < d["limit"] and not (
        t["limit"] > 0 and t["confirmed"] >= t["limit"]
    ):
        issues.append(f"Дилеров с подтверждёнными чеками: {d['confirmed']}/{d['limit']}.")
    if r["limit"] > 0 and r["confirmed"] < r["limit"]:
        issues.append(f"Спонсоров с подтверждёнными чеками: {r['confirmed']}/{r['limit']}.")
    if (d["unconfirmed"] or r["unconfirmed"] or
            t.get("pending_registrations") or t.get("pending_topups")):
        issues.append("Остались неподтверждённые чеки или докупки.")
    guest_mode = settings.get("guest_admission_mode", "none")
    if g["limit"] > 0 and d["limit"] > 0:
        if (guest_mode == "random" and not settings.get("randomizer_triggered")
                and g["confirmed"] < g["limit"]):
            issues.append("Рандомайзер гостей не завершён.")
        elif guest_mode not in ("none", "e", "random") and g["confirmed"] < g["limit"]:
            issues.append(f"Гостей подтверждено: {g['confirmed']}/{g['limit']}.")
    if not db.get_collection_two_invite_recipients(None):
        issues.append("Нет подтверждённых получателей приглашений.")
    return issues


def ready_invite_blockers(db, slot):
    """Admin-facing explanation of why a public 'sold out' board is not ready.

    The board counts uploaded but not yet verified receipts as occupied.
    This helper never modifies the round, payments, invitations or balances.
    """
    if slot not in (1, 2):
        return ["Выберите сбор №1 или №2"]
    if not db.is_collection_roster_open(slot):
        return ["Набор в этом сборе закрыт"]
    issues = []
    collector = configured_collector(db, slot)
    token = collector_round_token(db, slot)
    if not collector:
        issues.append("Не сохранены игровой ник и тег собирателя")
    if not token:
        issues.append("Не найден идентификатор текущего раунда")
    if slot == 1:
        from config import config
        people = db.get_current_collection_roster(1)
        is_test = db.get_setting("collection_test_mode", "0") == "1"
        eligible = [
            p for p in people if p.role == ParticipantRole.GUEST or (
                p.role in (ParticipantRole.DONAT, ParticipantRole.RUBY)
                and (p.paid or (is_test and p.approved_at is not None))
            )
        ]
        dealers = [p for p in eligible if p.role == ParticipantRole.DONAT]
        sponsors = [p for p in eligible if p.role == ParticipantRole.RUBY]
        max_d = int(db.get_setting("max_donat", str(config.MAX_DONAT)))
        max_r = int(db.get_setting("max_ruby", str(config.MAX_RUBY)))
        max_t = int(db.get_setting("max_tickets", "0") or 0)
        tickets = sum(max(0, int(p.tickets or 0)) for p in dealers)
        pending = db.get_pending_receipts()
        if max_d <= 0 and max_r <= 0:
            issues.append("Не настроены места дилеров и спонсоров")
        if max_d > 0 and len(dealers) < max_d and not (max_t > 0 and tickets >= max_t):
            issues.append(f"Подтверждено дилеров {len(dealers)}/{max_d}, билетов {tickets}/{max_t}")
        if max_r > 0 and len(sponsors) < max_r:
            issues.append(f"Подтверждено спонсоров {len(sponsors)}/{max_r}")
        if pending:
            issues.append(f"Ожидают проверки чеки: {len(pending)}")
        max_g = int(db.get_setting("max_guest", "0") or 0)
        if max_g > 0 and max_d > 0:
            mode = db.get_setting("guest_admission_mode", "none")
            if (mode == "random" and db.get_setting("randomizer_triggered", "0") != "1"
                    and sum(p.role == ParticipantRole.GUEST for p in eligible) < max_g):
                issues.append("Рандомайзер гостей ещё не завершён")
            elif mode not in ("none", "e", "random"):
                guests = sum(p.role == ParticipantRole.GUEST for p in eligible)
                if guests < max_g:
                    issues.append(f"Гости: {guests}/{max_g}")
        if not eligible:
            issues.append("Нет подтверждённых участников")
        if db.get_setting("collection_1_game_invite_published_token", "") == str(token):
            issues.append("Приглашения текущего раунда уже опубликованы")
    else:
        record = db.get_collection_slot(2)
        if record is None or record.status != "open":
            return ["Сбор №2 закрыт"]
        try:
            settings = json.loads(record.settings_json or "{}")
        except (TypeError, ValueError):
            return ["Настройки сбора №2 повреждены"]
        if not isinstance(settings, dict):
            return ["Некорректные настройки сбора №2"]
        if settings.get("game_invitation"):
            issues.append("Приглашения текущего раунда уже запущены")
        capacity = db.get_collection_two_capacity()
        d, r, t, g = (capacity[key] for key in ("donat", "ruby", "tickets", "guest"))
        if d["limit"] <= 0 and r["limit"] <= 0:
            issues.append("Не настроены места дилеров и спонсоров")
        if d["limit"] > 0 and d["confirmed"] < d["limit"] and not (
                t["limit"] > 0 and t["confirmed"] >= t["limit"]):
            issues.append(f"Подтверждено дилеров {d['confirmed']}/{d['limit']}, билетов {t['confirmed']}/{t['limit']}")
        if r["limit"] > 0 and r["confirmed"] < r["limit"]:
            issues.append(f"Подтверждено спонсоров {r['confirmed']}/{r['limit']}")
        if d["unconfirmed"] or r["unconfirmed"] or t.get("pending_registrations") or t.get("pending_topups"):
            issues.append("Есть чеки или докупки, ожидающие проверки")
        if g["limit"] > 0 and d["limit"] > 0:
            mode = settings.get("guest_admission_mode", "none")
            if mode == "random" and not settings.get("randomizer_triggered") and g["confirmed"] < g["limit"]:
                issues.append("Рандомайзер гостей ещё не завершён")
            elif mode not in ("none", "e", "random") and g["confirmed"] < g["limit"]:
                issues.append(f"Гости: {g['confirmed']}/{g['limit']}")
        if not db.get_collection_two_invite_recipients(None):
            issues.append("Нет подтверждённых участников")
    return issues or ["Повторите проверку готовности: список изменился"]

