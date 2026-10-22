"""Read-only reconciliation report of tap earnings across SCM Clicker and SCM Bot.

Does NOT alter balances or award points. Differences can include legacy data,
manual repairs and fractional carry; they require operator review.

Usage:
    python audit_clicker_taps.py
    python audit_clicker_taps.py --limit 500 --tolerance 1
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from sqlalchemy import func

from clicker_api import SessionLocal as ClickerSession, ClickerTap
from models import SessionLocal as BotSession, PlusPoint


def audit_tap_earnings(*, limit: int = 500, tolerance: int = 1,
                       clicker_session_factory=ClickerSession,
                       bot_session_factory=BotSession) -> dict:
    if type(limit) is not int or not 1 <= limit <= 10000:
        raise ValueError("limit must be from 1 to 10000")
    if type(tolerance) is not int or not 0 <= tolerance <= 1000:
        raise ValueError("tolerance must be from 0 to 1000")
    report = {"users_checked": 0, "suspected_mismatches": 0,
              "total_local_gain": 0.0, "total_bot_tap_credits": 0,
              "examples": []}
    with clicker_session_factory() as local, bot_session_factory() as bot:
        # Fetch individual users in deterministic batches. No balance mutation.
        users = (local.query(ClickerTap.user_id)
                 .distinct()
                 .order_by(ClickerTap.user_id)
                 .limit(limit).all())
        user_ids = [int(row[0]) for row in users]
        if not user_ids:
            return report
        gains = dict(
            (int(uid), float(value or 0.0))
            for uid, value in (
                local.query(ClickerTap.user_id, func.sum(ClickerTap.gain))
                .filter(ClickerTap.user_id.in_(user_ids))
                .group_by(ClickerTap.user_id).all()
            )
        )
        credits = defaultdict(int)
        for uid, value in (
            bot.query(PlusPoint.receiver_id, func.sum(PlusPoint.amount))
            .filter(PlusPoint.receiver_id.in_(user_ids),
                    PlusPoint.reason == "clicker_tap")
            .group_by(PlusPoint.receiver_id).all()
        ):
            credits[int(uid)] = int(value or 0)
        for user_id in user_ids:
            local_gain = gains.get(user_id, 0.0)
            bot_credit = credits[user_id]
            report["users_checked"] += 1
            report["total_local_gain"] += local_gain
            report["total_bot_tap_credits"] += bot_credit
            # Rounding of fractional taps may cause a difference below 1 E.
            # This is only a diagnostic; never auto-credit on these values.
            if abs(local_gain - bot_credit) > tolerance:
                report["suspected_mismatches"] += 1
                if len(report["examples"]) < 20:
                    report["examples"].append({
                        "user_id": user_id,
                        "clicker_gain": round(local_gain, 4),
                        "bot_tap_credits": bot_credit,
                        "difference": round(local_gain - bot_credit, 4),
                    })
    report["total_local_gain"] = round(report["total_local_gain"], 4)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=500)
    parser.add_argument("--tolerance", type=int, default=1)
    args = parser.parse_args()
    import json
    print(json.dumps(audit_tap_earnings(limit=args.limit, tolerance=args.tolerance),
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
