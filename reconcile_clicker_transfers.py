"""Audit and optionally repair Clicker transfer history from authoritative SCM Bot receipts.

Usage (from the project root):
    python reconcile_clicker_transfers.py
    python reconcile_clicker_transfers.py --apply

Read-only by default. This never adds or subtracts E: it only repairs
ClickerTransfer and ClickerTransferAudit in the CLICKER database. Transfers
without request_id predate the ledger and cannot be reconciled this way.
"""
from __future__ import annotations

import argparse
import logging

from clicker_api import (
    BotSessionLocal,
    SessionLocal,
    ClickerTransferAudit,
    mirror_committed_transfer,
)
from models import ClickerTransferReceipt

log = logging.getLogger(__name__)


def reconcile_transfers(*, apply: bool = False, batch_size: int = 200) -> dict:
    if type(batch_size) is not int or not 1 <= batch_size <= 1000:
        raise ValueError("batch_size must be between 1 and 1000")
    report = {"scanned": 0, "missing": 0, "repaired": 0, "conflicts": 0, "errors": 0}
    last_id = 0
    with BotSessionLocal() as source, SessionLocal() as destination:
        while True:
            receipts = (source.query(ClickerTransferReceipt)
                        .filter(ClickerTransferReceipt.id > last_id)
                        .order_by(ClickerTransferReceipt.id)
                        .limit(batch_size).all())
            if not receipts:
                break
            for receipt in receipts:
                last_id = receipt.id
                report["scanned"] += 1
                try:
                    existing = destination.query(ClickerTransferAudit).filter_by(
                        sender_id=receipt.sender_id,
                        request_key=receipt.request_key,
                    ).first()
                    if existing:
                        if (existing.receiver_id != receipt.receiver_id or
                                existing.amount != receipt.credited_amount or
                                existing.commission != receipt.commission_amount):
                            report["conflicts"] += 1
                            log.error("Transfer audit mismatch for receipt id=%s", receipt.id)
                        continue
                    report["missing"] += 1
                    if apply:
                        if mirror_committed_transfer(
                            destination, receipt.sender_id,
                            receipt.request_key, receipt,
                        ):
                            report["repaired"] += 1
                except Exception:
                    destination.rollback()
                    report["errors"] += 1
                    log.exception("Failed to reconcile receipt id=%s", receipt.id)
            source.expunge_all()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true",
                        help="Repair Clicker history; default performs a read-only audit")
    parser.add_argument("--batch-size", type=int, default=200)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    report = reconcile_transfers(apply=args.apply, batch_size=args.batch_size)
    print(("APPLY" if args.apply else "DRY RUN") + ": " +
          ", ".join(f"{name}={value}" for name, value in report.items()))
    if report["conflicts"] or report["errors"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
