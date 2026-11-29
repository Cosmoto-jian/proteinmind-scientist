#!/usr/bin/env python3
"""Check the decrypted archive from stdin; restore SQLite copies in memory only."""
import sqlite3
import sys
import tarfile
from contextlib import closing

seen = set()
with tarfile.open(fileobj=sys.stdin.buffer, mode="r|gz") as archive:
    for member in archive:
        parts = member.name.split("/")
        if len(parts) != 2 or parts[0] not in {"sessions", "receipts", "accounts", "legacy"} or \
                parts[1] in {"", ".", ".."} or not member.isfile() or member.name in seen:
            raise ValueError("invalid backup entry")
        seen.add(member.name)
        if member.name not in {"accounts/chat.db", "legacy/chat.db"}:
            continue
        with closing(sqlite3.connect(":memory:")) as db:
            data = bytearray(archive.extractfile(member).read())
            # Online backup can preserve WAL mode; an in-memory restore uses rollback journaling.
            if data[:16] != b"SQLite format 3\x00":
                raise ValueError("invalid database header")
            data[18:20] = b"\x01\x01"
            db.deserialize(bytes(data))
            assert db.execute("pragma integrity_check").fetchone()[0] == "ok"
            assert not db.execute("pragma foreign_key_check").fetchall()
            tables = ("sessions", "messages") if parts[0] == "accounts" else ("chat_sessions", "chat_messages")
            for table in tables:
                print(parts[0], table, db.execute(f"select count(*) from {table}").fetchone()[0])
if "accounts/chat.db" not in seen:
    raise ValueError("missing account chat database")
print("Recovery archive verified", len(seen), "files")
