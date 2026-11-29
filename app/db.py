from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

GATEWAY_SCHEMA = """
create table if not exists submissions(
  id integer primary key autoincrement, created_at text not null,
  name text not null, email text not null, organization text,
  role text, interest text, message text, consent integer not null,
  ip_hash text not null, user_agent text, referer text,
  status text not null default 'new');
create table if not exists rate_events(
  id integer primary key autoincrement, kind text not null,
  key_hash text not null, created_at text not null);
create index if not exists idx_rate on rate_events(kind, key_hash, created_at);
"""

MEMBERSHIP_SCHEMA = """
create table if not exists membership_payments(
  provider text not null, transaction_id text not null, user_id text not null,
  amount_minor integer not null check(amount_minor > 0), currency text not null,
  days integer check(days > 0), months integer check(months = 1),
  recorded_at integer not null, expires_at integer,
  check((days is null) != (months is null)),
  primary key(provider, transaction_id));
create index if not exists idx_membership_expiry on membership_payments(user_id, expires_at);
create table if not exists membership_reversals(
  provider text not null, transaction_id text not null, primary key(provider, transaction_id));
create table if not exists paypal_subscriptions(
  reference text primary key, user_id text not null, environment text not null,
  plan_id text not null, subscription_id text, status text not null,
  approval_url text, created_at integer not null, synced_at integer not null default 0,
  remote_updated integer not null default 0, transactions_at integer not null default 0,
  unique(environment, subscription_id));
create unique index if not exists idx_paypal_open on paypal_subscriptions(user_id, environment)
  where status not in ('CANCELLED','EXPIRED');
create index if not exists idx_paypal_user on paypal_subscriptions(user_id, environment, created_at);
"""

WAFFO_SCHEMA = """
create table if not exists waffo_subscriptions(
  reference text primary key, user_id text not null, mode text not null check(mode in ('test','prod')),
  product_id text not null, status text not null, created_at integer not null,
  accepted_terms_version integer not null, order_id text, checkout_expires_at integer not null,
  status_at integer not null default 0, unique(mode, order_id));
create unique index if not exists idx_waffo_open_subscription on waffo_subscriptions(mode, user_id)
  where status not in ('CANCELLED','EXPIRED');
create index if not exists idx_waffo_account on waffo_subscriptions(mode, user_id, created_at desc);
create table if not exists waffo_periods(
  reference text not null references waffo_subscriptions(reference),
  period integer not null, starts_at integer not null, ends_at integer not null,
  primary key(reference, period));
create table if not exists waffo_charges(
  reference text not null references waffo_subscriptions(reference),
  payment_id text not null, period integer not null, amount_minor integer not null,
  primary key(reference, payment_id));
create table if not exists waffo_refunds(
  reference text not null references waffo_subscriptions(reference), refund_id text not null,
  payment_id text not null, amount_minor integer not null, primary key(reference, refund_id));
create index if not exists idx_waffo_refund_payment on waffo_refunds(reference, payment_id);
create table if not exists waffo_events(
  mode text not null, kind text not null, event_id text not null, primary key(mode, kind, event_id));
"""


LEGACY_CHAT_SCHEMA = """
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


def init_db(conn: sqlite3.Connection, *, legacy_chat: bool = True) -> None:
    conn.executescript(GATEWAY_SCHEMA)
    conn.executescript(LEGACY_CHAT_SCHEMA if legacy_chat else MEMBERSHIP_SCHEMA)
    if not legacy_chat:
        conn.executescript(WAFFO_SCHEMA)
    conn.commit()


def cleanup(conn: sqlite3.Connection, *, legacy_chat: bool = True) -> None:
    """Apply retention to rate events and locally managed chat history."""
    now = datetime.now(timezone.utc)
    event_cutoff = (now - timedelta(days=7)).isoformat()
    chat_cutoff = (now - timedelta(days=90)).isoformat()
    with conn:
        conn.execute("delete from rate_events where created_at < ?", (event_cutoff,))
        if not legacy_chat:
            return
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

    settings = Settings.from_env()
    with closing(connect_db(settings.db_path)) as connection:
        cleanup(connection, legacy_chat=settings.chat_auth_mode == "legacy")
    print("Database retention cleanup complete")
