"""Copy a consistent SQLite snapshot into a migrated, empty PostgreSQL database."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import URL

from . import models
from .db import Base, engine


def _value(value):
    if isinstance(value, bytes):
        return {"sha256": hashlib.sha256(value).hexdigest(), "bytes": len(value)}
    if isinstance(value, datetime):
        timezone_aware = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return timezone_aware.astimezone(timezone.utc).isoformat()
    return value


def _signature(rows):
    digest = hashlib.sha256()
    for row in rows:
        data = {key: _value(value) for key, value in row.items()}
        encoded = json.dumps(data, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
        digest.update(encoded + b"\n")
    return {"rows": len(rows), "sha256": digest.hexdigest()}


def _ordered(table):
    return select(table).order_by(*table.primary_key.columns)


def transfer(source, snapshot, target=engine):
    if target.dialect.name != "postgresql":
        raise ValueError("KB_DATABASE_URL must refer to the dedicated PostgreSQL destination")
    if snapshot.exists():
        raise FileExistsError(snapshot)
    with sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True) as current:
        with sqlite3.connect(snapshot) as backup:
            current.backup(backup)
    snapshot_engine = create_engine(URL.create("sqlite", database=str(snapshot.resolve())))
    try:
        summary = {}
        with snapshot_engine.connect() as frozen, target.begin() as destination:
            src_tables = set(inspect(frozen).get_table_names())
            known_tables = set(Base.metadata.tables)
            if unknown := src_tables - known_tables - {"alembic_version"}:
                raise ValueError(f"Unmapped SQLite tables: {sorted(unknown)}")
            for table in Base.metadata.sorted_tables:
                existing = destination.execute(_ordered(table)).mappings().all()
                incoming = frozen.execute(_ordered(table)).mappings().all() if table.name in src_tables else []
                expected = _signature(incoming)
                if not existing and incoming:
                    destination.execute(table.insert(), [dict(row) for row in incoming])
                    for column in table.primary_key:
                        if column.type.python_type is int and len(table.primary_key.columns) == 1:
                            destination.execute(text("SELECT setval(pg_get_serial_sequence(:table, :column), :last)"),
                                                {"table": table.name, "column": column.name,
                                                 "last": max(row[column.name] for row in incoming)})
                    existing = destination.execute(_ordered(table)).mappings().all()
                if _signature(existing) != expected:
                    raise ValueError(f"Row or digest mismatch in destination table {table.name}")
                summary[table.name] = expected
        return summary
    finally:
        snapshot_engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--snapshot", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(transfer(args.source, args.snapshot), sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
