"""Audit or retry locally committed SCM Clicker tap awards.

DRY RUN (default): python reconcile_tap_outbox.py
REPAIR:            python reconcile_tap_outbox.py --apply

Only previously earned awards in the Clicker outbox are sent. The BOT
ledger enforces event-key uniqueness, preventing double credit on retries.
"""
from __future__ import annotations

import argparse
import logging

from clicker_api import (
    ClickerTapOutbox, SessionLocal, dispatch_pending_tap_credits
)

log = logging.getLogger(__name__)


def reconcile_tap_outbox(*, apply=False, batch_size=100):
    if type(batch_size) is not int or not 1 <= batch_size <= 1000:
        raise ValueError("batch_size must be 1..1000")
    report = {"pending": 0, "users": 0, "delivered": 0, "errors": 0}
    with SessionLocal() as db:
        users = (db.query(ClickerTapOutbox.user_id)
                 .filter(ClickerTapOutbox.delivered_at.is_(None))
                 .distinct().order_by(ClickerTapOutbox.user_id).all())
        report["users"] = len(users)
        report["pending"] = (
            db.query(ClickerTapOutbox)
            .filter(ClickerTapOutbox.delivered_at.is_(None)).count()
        )
        if not apply:
            return report
        for (user_id,) in users:
            try:
                # One user may have more than batch_size pending entries.
                while True:
                    result = dispatch_pending_tap_credits(
                        db, int(user_id), max_events=batch_size
                    )
                    report["delivered"] += result["delivered"]
                    if not result["remaining"]:
                        break
                    if result["delivered"] == 0:
                        raise RuntimeError("Outbox dispatcher made no progress")
            except Exception:
                db.rollback()
                report["errors"] += 1
                log.exception("Could not sync pending tap credits for uid=%s", user_id)
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--batch-size", type=int, default=100)
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO)
    report = reconcile_tap_outbox(apply=args.apply, batch_size=args.batch_size)
    print(("APPLY" if args.apply else "DRY RUN") + ": " +
          ", ".join(f"{key}={value}" for key, value in report.items()))
    if report["errors"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
