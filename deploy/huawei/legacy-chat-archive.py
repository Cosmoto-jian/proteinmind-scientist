#!/usr/bin/env python3
"""Stream a consistent chat-only SQLite snapshot between operator-authenticated SSH hosts."""
import argparse
from contextlib import closing
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile

TABLES = ("chat_sessions", "chat_messages")


def describe(db):
    names = {r[0] for r in db.execute("select name from sqlite_master where type='table'")}
    if names - set(TABLES) - {"sqlite_sequence"} or not set(TABLES) <= names:
        raise ValueError("unexpected tables")
    if db.execute("pragma integrity_check").fetchone()[0] != "ok":
        raise ValueError("SQLite integrity check failed")
    if db.execute("select 1 from chat_messages m left join chat_sessions s on s.id=m.session_id "
                  "where s.id is null limit 1").fetchone():
        raise ValueError("orphan messages")
    print("Legacy archive:", *(f"{table}={db.execute('select count(*) from '+table).fetchone()[0]}"
                               for table in TABLES), file=sys.stderr)


def export(path):
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as source, \
            closing(sqlite3.connect(":memory:")) as target:
        source.execute("BEGIN")
        for table in TABLES:
            schema = source.execute("select sql from sqlite_master where name=?", (table,)).fetchone()[0]
            target.execute(schema)
            rows = source.execute("select * from "+table)
            marks = ",".join("?"*len(rows.description))
            target.executemany(f"insert into {table} values ({marks})", rows)
        target.commit()
        describe(target)
        sys.stdout.buffer.write(target.serialize())


def receive(path):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        stage = Path(f.name)
    try:
        with stage.open("wb") as dest:
            shutil.copyfileobj(sys.stdin.buffer, dest)
            dest.flush()
            os.fsync(dest.fileno())
        with closing(sqlite3.connect(stage.resolve().as_uri()+"?mode=ro", uri=True)) as db:
            describe(db)
        os.replace(stage, path)
    finally:
        stage.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("export", "receive"))
    parser.add_argument("database", type=Path)
    args = parser.parse_args()
    (export if args.action == "export" else receive)(args.database)
