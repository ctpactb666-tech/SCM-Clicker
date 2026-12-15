"""Restore a combined backup into an EMPTY, pre-provisioned local rehearsal PostgreSQL schema.
Never run against production. No row contents or credentials are logged.
Schema must be provisioned separately from the matching server revision.
"""
import argparse
import base64
import datetime as dt
import decimal
import hashlib
import json
import os
import sqlite3
import tempfile
import zipfile
import uuid
from pathlib import Path

from sqlalchemy import MetaData, create_engine, func, select, text
from sqlalchemy.engine import make_url


def decode(value):
    if not isinstance(value, dict) or set(value) != {"__scm_scalar__", "value"}:
        return value
    kind, raw = value["__scm_scalar__"], value["value"]
    converters = {"datetime": dt.datetime.fromisoformat, "date": dt.date.fromisoformat,
                  "time": dt.time.fromisoformat, "decimal": decimal.Decimal, "uuid": uuid.UUID,
                  "bytes": lambda x: base64.b64decode(x, validate=True)}
    return converters[kind](raw)


def validate_member(archive, entry):
    digest = hashlib.sha256()
    size = 0
    with archive.open(entry["member"]) as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
    if size != entry["size"] or digest.hexdigest() != entry["sha256"]:
        raise ValueError("backup_integrity_failure")


def restore(archive_path, database_url, clicker_output, *, allow_empty_extra_tables=False):
    url = make_url(database_url)
    if (url.get_backend_name() != "postgresql" or url.host not in ("localhost", "127.0.0.1", "::1")
            or not (url.database or "").startswith("scm_rehearsal_") or url.query):
        raise ValueError("isolated_postgresql_required")
    output = Path(clicker_output).resolve()
    if any(p.exists() or p.is_symlink() for p in (output, output.with_name(output.name+"-wal"), output.with_name(output.name+"-shm"), output.with_name(output.name+"-journal"))):
        raise ValueError("output_already_exists")
    engine = create_engine(url)
    temp = None
    try:
        with zipfile.ZipFile(archive_path) as archive:
            if len(set(archive.namelist())) != len(archive.namelist()):
                raise ValueError("duplicate_archive_members")
            from combined_backup import validate_combined_backup
            manifest = validate_combined_backup(archive_path)
            if manifest["format"] != "SCM_COMBINED_BACKUP_V1" or manifest["bot"]["dialect"] != "postgresql":
                raise ValueError("unsupported_backup")
            entries = manifest["bot"]["tables"]
            by_name = {e["name"]: e for e in entries}
            if len(by_name) != len(entries) or any(e.get("schema") not in (None, "public") for e in entries):
                raise ValueError("unsupported_table_manifest")
            for entry in entries + [manifest["clicker"]]:
                validate_member(archive, entry)
            with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as file:
                temp = Path(file.name)
                with archive.open(manifest["clicker"]["member"]) as source:
                    for chunk in iter(lambda: source.read(1024 * 1024), b""):
                        file.write(chunk)
            with sqlite3.connect(temp.as_uri() + "?mode=ro", uri=True) as db:
                if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or db.execute("PRAGMA foreign_key_check").fetchone():
                    raise ValueError("sqlite_integrity_failure")
            with engine.begin() as conn:
                actual_database = conn.scalar(text("SELECT current_database()"))
                if actual_database != url.database or not actual_database.startswith("scm_rehearsal_"):
                    raise ValueError("isolated_postgresql_required")
                conn.execute(text("SET LOCAL search_path TO public"))
                conn.execute(text("SET LOCAL lock_timeout TO '5s'"))
                metadata = MetaData()
                metadata.reflect(bind=conn)
                if not set(by_name).issubset(metadata.tables) or (not allow_empty_extra_tables and set(metadata.tables) != set(by_name)):
                    raise ValueError("schema_table_mismatch")
                quote = conn.dialect.identifier_preparer.quote
                for table in sorted(metadata.tables.values(), key=lambda t: t.name):
                    conn.exec_driver_sql("LOCK TABLE " + quote(table.name) + " IN ACCESS EXCLUSIVE MODE")
                    if conn.scalar(select(func.count()).select_from(table)):
                        raise ValueError("destination_not_empty")
                    if table.name in by_name and set(table.columns.keys()) != set(by_name[table.name]["columns"]):
                        raise ValueError("schema_column_mismatch")
                conn.exec_driver_sql("SET CONSTRAINTS ALL DEFERRED")
                total = 0
                for table in metadata.sorted_tables:
                    if table.name not in by_name:
                        continue
                    entry = by_name[table.name]
                    count = 0
                    batch = []
                    with archive.open(entry["member"]) as stream:
                        for line in stream:
                            row = json.loads(line)
                            if set(row) != set(entry["columns"]):
                                raise ValueError("row_column_mismatch")
                            batch.append({k: decode(v) for k, v in row.items()})
                            count += 1
                            if len(batch) >= 100:
                                conn.execute(table.insert(), batch)
                                batch.clear()
                    if batch:
                        conn.execute(table.insert(), batch)
                    if count != entry["rows"] or conn.scalar(select(func.count()).select_from(table)) != count:
                        raise ValueError("row_count_mismatch")
                    total += count
                conn.exec_driver_sql("SET CONSTRAINTS ALL IMMEDIATE")
                from party_android_rehearsal_reconcile import reconcile_table
                for table in metadata.sorted_tables:
                    if table.name not in by_name:
                        if conn.scalar(select(func.count()).select_from(table)):
                            raise ValueError("unexpected_extra_table_rows")
                        continue
                    report = reconcile_table(conn, table, archive, by_name[table.name])
                    if not report["matches"]:
                        raise ValueError("restored_content_mismatch")
                # ALTER SEQUENCE RESTART is transactional, unlike setval().
                for table in metadata.tables.values():
                    for column in table.columns:
                        seq = conn.scalar(text("SELECT pg_get_serial_sequence(:t,:c)"),
                                          {"t": "public." + quote(table.name), "c": column.name})
                        if seq:
                            maximum = conn.scalar(select(func.max(column)))
                            if maximum is not None:
                                parts = conn.execute(text("SELECT n.nspname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE c.oid=CAST(:s AS regclass)"), {"s": seq}).one()
                                conn.exec_driver_sql("ALTER SEQUENCE " + ".".join(quote(p) for p in parts) + " RESTART WITH " + str(int(maximum)+1))
            # Publish only after PostgreSQL commits; the two stores are not atomic.
            # A publication failure requires discarding the rehearsal database.
            os.link(temp, output)
            return {"tables": len(entries), "rows": total, "release_allowed": False}
    finally:
        engine.dispose()
        if temp is not None:
            temp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive")
    parser.add_argument("clicker_output")
    parser.add_argument("--allow-empty-extra-tables", action="store_true",
                        help="Allow additional empty tables in the isolated rehearsal schema")
    args = parser.parse_args()
    try:
        print(json.dumps(restore(args.archive, os.environ["SCM_REHEARSAL_PRIMARY_URL"], args.clicker_output,
                                 allow_empty_extra_tables=args.allow_empty_extra_tables)))
    except Exception as exc:
        parser.exit(1, "Restore failed: " + type(exc).__name__ + ". Discard rehearsal destination before retry.\n")


if __name__ == "__main__":
    main()
