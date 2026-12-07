"""Read-only reconciliation helpers for isolated restoration rehearsals."""
import hashlib
import json
from collections import Counter

from sqlalchemy import select
from party_android_rehearsal_restore import decode


def canonical(value):
    # Preserve types; never compare monetary values through float conversion.
    if isinstance(value, dict):
        return ["object", sorted((k, canonical(v)) for k, v in value.items())]
    if isinstance(value, (list, tuple)):
        return ["array", [canonical(v) for v in value]]
    if isinstance(value, bytes):
        return ["bytes", value.hex()]
    if hasattr(value, "isoformat"):
        return [type(value).__name__, value.isoformat()]
    return [type(value).__name__, str(value)]


def fingerprint(row):
    return hashlib.sha256(json.dumps(canonical(dict(row)), ensure_ascii=False,
                                     separators=(",", ":")).encode()).digest()


def reconcile_table(conn, table, archive, entry):
    """Compare every row including duplicates, without logging any row values."""
    expected = Counter()
    with archive.open(entry["member"]) as stream:
        for line in stream:
            expected[fingerprint({k: decode(v) for k, v in json.loads(line).items()})] += 1
    actual = Counter()
    for row in conn.execute(select(table).execution_options(stream_results=True)).mappings():
        actual[fingerprint(row)] += 1
    return {"table": table.name, "expected_rows": sum(expected.values()),
            "actual_rows": sum(actual.values()),
            "missing_rows": sum((expected - actual).values()),
            "unexpected_rows": sum((actual - expected).values()),
            "matches": expected == actual}
