"""SCM Bot + SCM Clicker read-only, independently consistent ZIP snapshots.

No restore is performed here. A live PostgreSQL transaction and the SQLite
backup API protect each database separately; cross-database atomicity requires
a maintenance window, which this exporter cannot enforce.
"""
from __future__ import annotations

import base64
from datetime import date, datetime, time, timezone
from decimal import Decimal
import enum
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import uuid
import zipfile

from sqlalchemy import MetaData, select
from sqlalchemy.engine import make_url

FORMAT = "SCM_COMBINED_BACKUP_V1"
SQLITE_MEMBER = "clicker/clicker.sqlite3"
MANIFEST_MEMBER = "manifest.json"
MAX_ARCHIVE_BYTES = 48 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 512 * 1024 * 1024


def _to_json(value):
    """Preserve database scalar types needed for a subsequent safe restore."""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"__scm_scalar__": "bytes",
                "value": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, datetime):
        return {"__scm_scalar__": "datetime", "value": value.isoformat()}
    if isinstance(value, date):
        return {"__scm_scalar__": "date", "value": value.isoformat()}
    if isinstance(value, time):
        return {"__scm_scalar__": "time", "value": value.isoformat()}
    if isinstance(value, Decimal):
        return {"__scm_scalar__": "decimal", "value": str(value)}
    if isinstance(value, uuid.UUID):
        return {"__scm_scalar__": "uuid", "value": str(value)}
    if isinstance(value, enum.Enum):
        return value.value
    raise TypeError(f"Unsupported database value type: {type(value).__name__}")


def _clicker_path(sqlite_url):
    url = make_url(sqlite_url)
    if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
        raise ValueError("The combined exporter requires a file-backed SQLite Clicker database")
    path = Path(url.database).expanduser().absolute()
    if not path.is_file():
        raise FileNotFoundError("Clicker SQLite database is missing; refusing to create an empty copy")
    return path


def _sqlite_snapshot(sqlite_url, destination):
    source = _clicker_path(sqlite_url)
    # mode=ro prevents an absent file from silently becoming an empty database.
    uri = source.as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=30) as reader:
        with sqlite3.connect(str(destination), timeout=30) as writer:
            reader.backup(writer, pages=1000, sleep=0.1)
            status = writer.execute("PRAGMA quick_check").fetchone()
            if not status or status[0] != "ok":
                raise ValueError("The Clicker SQLite snapshot failed integrity checking")


def _write_bot_snapshot(archive, engine):
    tables_report = []
    # PostgreSQL repeatable-read makes all SCM Bot tables one consistent snapshot.
    with engine.connect() as raw_conn:
        conn = (raw_conn.execution_options(isolation_level="REPEATABLE READ")
                if engine.dialect.name == "postgresql" else raw_conn)
        with conn.begin():
            if engine.dialect.name == "postgresql":
                conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            elif engine.dialect.name == "sqlite":
                # sqlite3 legacy transaction mode does not BEGIN on SELECT.
                if not conn.connection.driver_connection.in_transaction:
                    conn.exec_driver_sql("BEGIN")
            metadata = MetaData()
            metadata.reflect(bind=conn)
            tables = sorted(metadata.tables.values(), key=lambda table: table.fullname)
            for position, table in enumerate(tables):
                member = f"bot/tables/{position:04d}.jsonl"
                digest = hashlib.sha256()
                size, count = 0, 0
                with archive.open(member, "w", force_zip64=True) as target:
                    for row in conn.execute(select(table)).mappings():
                        line = (json.dumps(dict(row), ensure_ascii=False, default=_to_json,
                                           separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
                        size += len(line)
                        if size > MAX_UNCOMPRESSED_BYTES:
                            raise ValueError("A single SCM Bot table exceeds the export safety limit")
                        target.write(line)
                        digest.update(line)
                        count += 1
                tables_report.append({
                    "name": table.name, "schema": table.schema,
                    "member": member, "columns": [column.name for column in table.columns],
                    "rows": count, "size": size, "sha256": digest.hexdigest(),
                })
    if not tables_report:
        raise ValueError("SCM Bot database has no tables; refusing an empty backup")
    return tables_report


def create_combined_backup(engine, clicker_database_url, destination_path):
    """Create a self-describing ZIP without mutating either source database.

    Returns the manifest. A partial ZIP is never left at destination_path.
    The caller must deliver it only to an authorized super-admin in private.
    """
    destination = Path(destination_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise FileExistsError("The requested backup destination already exists")
    with tempfile.TemporaryDirectory(prefix=".scm_bundle_", dir=destination.parent) as tmp:
        clicker_copy = Path(tmp) / "clicker.sqlite3"
        partial = Path(tmp) / "bundle.zip"
        _sqlite_snapshot(clicker_database_url, clicker_copy)
        clicker_digest = hashlib.sha256()
        with clicker_copy.open("rb") as fileobj:
            for chunk in iter(lambda: fileobj.read(1024 * 1024), b""):
                clicker_digest.update(chunk)
        with zipfile.ZipFile(partial, "w", compression=zipfile.ZIP_DEFLATED,
                             compresslevel=6, allowZip64=True) as archive:
            tables = _write_bot_snapshot(archive, engine)
            archive.write(clicker_copy, SQLITE_MEMBER)
            manifest = {
                "format": FORMAT,
                "created_at_utc": datetime.now(timezone.utc).isoformat(),
                "consistency": "Per-database snapshots, NOT a cross-database atomic transaction",
                "bot": {"dialect": engine.dialect.name, "tables": tables},
                "clicker": {
                    "member": SQLITE_MEMBER,
                    "size": clicker_copy.stat().st_size,
                    "sha256": clicker_digest.hexdigest(),
                },
            }
            archive.writestr(MANIFEST_MEMBER,
                             json.dumps(manifest, ensure_ascii=False, indent=2))
        if partial.stat().st_size > MAX_ARCHIVE_BYTES:
            raise ValueError("Backup ZIP is too large to send safely through the Telegram bot")
        validate_combined_backup(partial)
        # Same-volume atomic create-if-absent; never overwrite a competing export.
        with partial.open("rb") as backup:
            os.fsync(backup.fileno())
        os.link(partial, destination)
    return manifest


def validate_combined_backup(archive_path):
    """Verify structure, checksums, counts and Clicker SQLite integrity, read only."""
    with zipfile.ZipFile(archive_path, "r") as archive:
        entries = archive.infolist()
        names = [info.filename for info in entries]
        if len(set(names)) != len(names):
            raise ValueError("Backup has duplicate ZIP members")
        if MANIFEST_MEMBER not in names:
            raise ValueError("Backup manifest is missing")
        info = archive.getinfo(MANIFEST_MEMBER)
        if info.file_size > 1024 * 1024:
            raise ValueError("Backup manifest is too large")
        manifest = json.loads(archive.read(MANIFEST_MEMBER))
        if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
            raise ValueError("Unsupported SCM backup format")
        bot = manifest.get("bot", {})
        clicker = manifest.get("clicker", {})
        tables = bot.get("tables") if isinstance(bot, dict) else None
        if not isinstance(tables, list) or not tables or not isinstance(clicker, dict):
            raise ValueError("Backup is missing required database sections")
        if clicker.get("member") != SQLITE_MEMBER:
            raise ValueError("Invalid Clicker backup member")
        if any(not isinstance(table, dict) or
               not isinstance(table.get("member"), str) or
               not table["member"].startswith("bot/tables/") for table in tables):
            raise ValueError("Invalid SCM Bot backup member")
        records = tables + [clicker]
        expected = {MANIFEST_MEMBER}
        uncompressed = 0
        for record in records:
            if not isinstance(record, dict):
                raise ValueError("Invalid backup member metadata")
            member = record.get("member")
            if (not isinstance(member, str) or
                    (not member.startswith("bot/tables/") and member != SQLITE_MEMBER) or
                    member in expected):
                raise ValueError("Invalid or duplicate database member")
            expected.add(member)
            if member not in names:
                raise ValueError("Backup database member is missing")
            entry = archive.getinfo(member)
            uncompressed += entry.file_size
            if uncompressed > MAX_UNCOMPRESSED_BYTES:
                raise ValueError("Backup expands beyond its safety limit")
            if entry.file_size != record.get("size"):
                raise ValueError("Backup member size mismatch")
            digest = hashlib.sha256()
            count = 0
            with archive.open(member, "r") as source:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    digest.update(chunk)
                    if member != SQLITE_MEMBER:
                        count += chunk.count(b"\n")
            if digest.hexdigest() != record.get("sha256"):
                raise ValueError("Backup checksum mismatch")
            if member != SQLITE_MEMBER and count != record.get("rows"):
                raise ValueError("Backup row count mismatch")
        if set(names) != expected:
            raise ValueError("Backup contains unexpected ZIP members")
        with tempfile.TemporaryDirectory(prefix="scm_verify_") as tmp:
            copy_path = Path(tmp) / "clicker.sqlite3"
            with archive.open(SQLITE_MEMBER, "r") as src, copy_path.open("wb") as dest:
                for chunk in iter(lambda: src.read(1024 * 1024), b""):
                    dest.write(chunk)
            with sqlite3.connect(copy_path.as_uri() + "?mode=ro", uri=True) as conn:
                status = conn.execute("PRAGMA quick_check").fetchone()
                if not status or status[0] != "ok":
                    raise ValueError("Clicker snapshot is corrupt")
        return manifest


def _from_json(value):
    """Recover SQL scalar types from the conservative tagged JSONL format."""
    if not isinstance(value, dict) or set(value) != {"__scm_scalar__", "value"}:
        return value
    kind, raw = value["__scm_scalar__"], value["value"]
    if not isinstance(raw, str):
        raise ValueError("Malformed tagged database scalar")
    if kind == "bytes":
        return base64.b64decode(raw, validate=True)
    if kind == "datetime":
        return datetime.fromisoformat(raw)
    if kind == "date":
        return date.fromisoformat(raw)
    if kind == "time":
        return time.fromisoformat(raw)
    if kind == "decimal":
        return Decimal(raw)
    if kind == "uuid":
        return uuid.UUID(raw)
    raise ValueError("Unrecognized tagged database scalar")


def _reset_postgresql_sequences(conn, metadata):
    """Explicit primary-key inserts must not leave PostgreSQL sequences behind."""
    from sqlalchemy import func, text
    if conn.dialect.name != "postgresql":
        return
    for table in metadata.sorted_tables:
        qualified = ".".join(
            '"' + part.replace('"', '""') + '"'
            for part in ([table.schema] if table.schema else []) + [table.name]
        )
        for column in table.primary_key.columns:
            if not column.autoincrement:
                continue
            sequence = conn.execute(
                text("SELECT pg_get_serial_sequence(:table_ref, :column_name)"),
                {"table_ref": qualified, "column_name": column.name},
            ).scalar()
            if not sequence:
                continue
            max_value = conn.execute(select(func.max(column))).scalar()
            conn.execute(
                text("SELECT setval(CAST(:sequence AS regclass), :value, :called)"),
                {"sequence": sequence, "value": int(max_value or 1),
                 "called": max_value is not None},
            )


def restore_combined_backup_to_empty(engine, archive_path, clicker_destination_path):
    """Restore a verified ZIP ONLY into empty, OFFLINE prepared databases.

    SAFETY CONTRACT:
      * Caller must stop SCM Bot and Clicker before using this function.
      * The destination SCM Bot schema must already exist, match exactly and
        contain zero rows; the destination Clicker SQLite file must not exist.
      * Never use this to overwrite a live PostgreSQL DB or Clicker SQLite file.
      * A failure rolls back the SQL transaction and removes a newly installed
        Clicker file. Cross-database atomicity is NOT guaranteed on power loss.
    """
    from sqlalchemy import insert

    manifest = validate_combined_backup(archive_path)
    if engine.dialect.name not in ("sqlite", "postgresql"):
        raise ValueError("Unsupported SCM Bot database dialect")
    target = Path(clicker_destination_path).expanduser().absolute()
    if target.exists() or target.with_name(target.name + "-wal").exists() or target.with_name(target.name + "-shm").exists():
        raise FileExistsError("Destination Clicker database or WAL files already exist")
    bot_sqlite_path = engine.url.database if engine.dialect.name == "sqlite" else None
    if bot_sqlite_path and bot_sqlite_path != ":memory:" and Path(bot_sqlite_path).absolute() == target:
        raise ValueError("SCM Bot and Clicker must use separate database destinations")
    target.parent.mkdir(parents=True, exist_ok=True)

    # Extract the validated Clicker file into a staging file on the same volume.
    # os.link is create-if-absent, so a concurrent file cannot be overwritten.
    staged_fd, staged_name = tempfile.mkstemp(prefix=".scm_clicker_stage_", dir=target.parent)
    staged = Path(staged_name)
    installed = False
    try:
        with os.fdopen(staged_fd, "wb") as writer:
            with zipfile.ZipFile(archive_path) as archive:
                with archive.open(SQLITE_MEMBER) as reader:
                    for chunk in iter(lambda: reader.read(1024 * 1024), b""):
                        writer.write(chunk)
            writer.flush()
            os.fsync(writer.fileno())

        with engine.begin() as conn, zipfile.ZipFile(archive_path) as archive:
            metadata = MetaData()
            metadata.reflect(bind=conn)
            expected = {(item.get("schema"), item["name"]): item
                        for item in manifest["bot"]["tables"]}
            actual = {(table.schema, table.name): table for table in metadata.tables.values()}
            if not expected or set(expected) != set(actual):
                raise ValueError("Destination SCM Bot schema does not match the backup")
            for key, table in actual.items():
                columns = [column.name for column in table.columns]
                if columns != expected[key].get("columns"):
                    raise ValueError("Destination SCM Bot columns do not match the backup")
                if conn.execute(select(table).limit(1)).first() is not None:
                    raise ValueError("Destination SCM Bot database must be completely empty")

            for table in metadata.sorted_tables:
                info = expected[(table.schema, table.name)]
                batch = []
                counted = 0
                with archive.open(info["member"]) as reader:
                    for line in reader:
                        if len(line) > 8 * 1024 * 1024:
                            raise ValueError("Oversized SCM Bot row")
                        row = json.loads(line)
                        if not isinstance(row, dict) or set(row) != set(info["columns"]):
                            raise ValueError("Invalid SCM Bot row format")
                        batch.append({field: _from_json(value) for field, value in row.items()})
                        counted += 1
                        if len(batch) >= 500:
                            conn.execute(insert(table), batch)
                            batch.clear()
                    if batch:
                        conn.execute(insert(table), batch)
                if counted != info["rows"]:
                    raise ValueError("Backup row count differs during restore")

            _reset_postgresql_sequences(conn, metadata)
            # Install the staged, validated SQLite snapshot only when SQL
            # inserts succeeded; link() never replaces an existing file.
            os.link(staged, target)
            installed = True
        return manifest
    except BaseException:
        if installed:
            # Only a newly created file is ever eligible for cleanup.
            try:
                target.unlink()
            except OSError:
                pass
        raise
    finally:
        try:
            staged.unlink()
        except FileNotFoundError:
            pass
