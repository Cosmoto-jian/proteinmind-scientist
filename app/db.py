from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = """
create table if not exists submissions(
  id integer primary key autoincrement, created_at text not null,
  name text not null, email text not null, organization text,
  role text, interest text, message text, consent integer not null,
  ip_hash text not null, user_agent text, referer text,
  status text not null default 'new');
create table if not exists chat_sessions(
  id text primary key, created_at text not null, last_active_at text not null,
  ip_hash text not null, turns integer not null default 0,
  input_chars integer not null default 0, status text not null default 'active');
create table if not exists chat_messages(
  id integer primary key autoincrement, session_id text not null,
  role text not null, content text not null, tool_log_json text,
  status text not null, created_at text not null,
  input_tokens integer not null default 0, output_tokens integer not null default 0,
  cost real not null default 0);
create table if not exists rate_events(
  id integer primary key autoincrement, kind text not null,
  key_hash text not null, created_at text not null);
create index if not exists idx_rate on rate_events(kind, key_hash, created_at);
create index if not exists idx_msg_session on chat_messages(session_id, created_at);
"""


def connect_db(path: Path | str) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def cleanup(conn: sqlite3.Connection) -> None:
    """Apply retention to rate events and chat history in one transaction."""
    now = datetime.now(timezone.utc)
    event_cutoff = (now - timedelta(days=7)).isoformat()
    chat_cutoff = (now - timedelta(days=90)).isoformat()
    with conn:
        conn.execute("delete from rate_events where created_at < ?", (event_cutoff,))
        conn.execute(
            "delete from chat_messages where created_at < ? or session_id in "
            "(select id from chat_sessions where last_active_at < ?)",
            (chat_cutoff, chat_cutoff),
        )
        conn.execute("delete from chat_sessions where last_active_at < ?", (chat_cutoff,))


def recover_interrupted(conn: sqlite3.Connection) -> None:
    """Only the single API worker calls this during startup."""
    with conn:
        conn.execute("update chat_messages set status='interrupted' where status='streaming'")


if __name__ == "__main__":
    from contextlib import closing

    from app.config import Settings

    with closing(connect_db(Settings.from_env().db_path)) as connection:
        cleanup(connection)
    print("Database retention cleanup complete")
