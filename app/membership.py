"""Membership derived from settled payments recorded by a trusted operator."""
import argparse
import calendar
import os
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone

from app.config import Settings
from app.db import connect_db


def time_now() -> int:
    return int(time.time())


def _latest_expiry(db, user_id):
    # Sandbox receipts are isolated from live and manually settled funds.
    sandbox = os.getenv("PAYPAL_ENV") == "sandbox"
    return db.execute("SELECT MAX(expires_at) FROM membership_payments WHERE user_id=? "
                      "AND ((provider='paypal-sandbox') = ? OR provider NOT IN ('paypal-sandbox','paypal-live'))",
                      (user_id, sandbox)).fetchone()[0]


def membership(db, user_id):
    expires = _latest_expiry(db, user_id)
    if expires is None:
        return False, None
    return expires > time_now(), datetime.fromtimestamp(expires, timezone.utc).isoformat()


def production_membership(db, user_id):
    manual = db.execute(
        "SELECT max(expires_at) FROM membership_payments WHERE user_id=? AND provider!='paypal-sandbox'",
        (user_id,),
    ).fetchone()[0]
    return membership_status(max(manual or 0, waffo_expiry(db, user_id, "prod") or 0))


def waffo_expiry(db, user_id, mode):
    now = time_now()
    return db.execute("""
        SELECT MAX(p.ends_at)
          FROM waffo_subscriptions s JOIN waffo_periods p ON p.reference=s.reference
          WHERE s.user_id=? AND s.mode=? AND p.starts_at<=?
            AND EXISTS (
              SELECT 1 FROM waffo_charges c WHERE c.reference=s.reference AND c.period=p.period
                AND c.amount_minor > COALESCE((
                  SELECT SUM(r.amount_minor) FROM waffo_refunds r
                  WHERE r.reference=s.reference AND r.payment_id=c.payment_id
                ), 0)
            )
    """, (user_id, mode, now)).fetchone()[0]


def membership_status(expires):
    if not expires:
        return False, None
    return expires > time_now(), datetime.fromtimestamp(expires, timezone.utc).isoformat()


def checkout_enabled():
    fields = ("PAYPAL_CLIENT_ID", "PAYPAL_CLIENT_SECRET", "PAYPAL_PLAN_ID", "PAYPAL_WEBHOOK_ID")
    return os.getenv("PAYPAL_ENV") == "sandbox" and all(os.getenv(k, "").strip() for k in fields)


@contextmanager
def write_transaction(db):
    if db.in_transaction:
        # The caller owns the enclosing transaction, including rollback on error.
        yield
    else:
        with db:
            db.execute("BEGIN IMMEDIATE")
            yield


def _expiry(start, days, months):
    if months:
        date = datetime.fromtimestamp(start, timezone.utc)
        year, month = date.year + (date.month == 12), date.month % 12 + 1
        day = min(date.day, calendar.monthrange(year, month)[1])
        return int(date.replace(year=year, month=month, day=day).timestamp())
    result = start + days * 86400
    if result > 253402300799:
        raise ValueError("membership expiry exceeds the supported date range")
    return result


def _recalculate(db, user_id, provider):
    # Replays can arrive out of order. Rebuild only this account's non-reversed receipts.
    previous = 0
    rows = db.execute(
        "SELECT p.* FROM membership_payments p WHERE user_id=? AND (provider='paypal-sandbox')=? AND NOT EXISTS "
        "(SELECT 1 FROM membership_reversals r WHERE r.provider=p.provider "
        "AND r.transaction_id=p.transaction_id) ORDER BY recorded_at, p.rowid", (user_id, provider == "paypal-sandbox"),
    ).fetchall()
    for row in rows:
        previous = _expiry(max(previous, row["recorded_at"]), row["days"], row["months"])
        if previous != row["expires_at"]:
            db.execute("UPDATE membership_payments SET expires_at=? WHERE provider=? AND transaction_id=?",
                       (previous, row["provider"], row["transaction_id"]))


def _validate_key(provider, transaction_id):
    if not re.fullmatch(r"[a-z0-9_-]{1,64}", provider):
        raise ValueError("use a lowercase payment provider identifier")
    if not transaction_id or len(transaction_id) > 255 or transaction_id.strip() != transaction_id:
        raise ValueError("invalid provider transaction ID")


def record_payment(db, *, provider, transaction_id, user_id, amount_minor, currency,
                   days=None, months=None, paid_at=None):
    """Apply a settled receipt once. A reversed receipt returns None."""
    _validate_key(provider, transaction_id)
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:@-]{0,255}", user_id):
        raise ValueError("invalid Neon account ID")
    if type(amount_minor) is not int or not 0 < amount_minor < 2**63:
        raise ValueError("paid amount must be a positive integer in minor currency units")
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("use a three-letter uppercase currency code")
    if (days is None) == (months is None):
        raise ValueError("choose a duration in days or one calendar month")
    if days is not None and (type(days) is not int or not 0 < days <= 3652059):
        raise ValueError("membership duration must be a positive number of supported days")
    if months is not None and (type(months) is not int or months != 1):
        raise ValueError("monthly payments purchase one calendar month")
    paid_at = time_now() if paid_at is None else paid_at
    if type(paid_at) is not int or not 0 <= paid_at <= time_now() + 300:
        raise ValueError("invalid settlement time")

    with write_transaction(db):
        key = (provider, transaction_id)
        terms = (user_id, amount_minor, currency, days, months)
        receipt = db.execute(
            "SELECT user_id, amount_minor, currency, days, months, expires_at FROM membership_payments "
            "WHERE provider=? AND transaction_id=?", key,
        ).fetchone()
        if receipt:
            if tuple(receipt[:5]) != terms:
                raise ValueError("transaction already recorded with different payment details")
            return receipt["expires_at"]
        db.execute(
            "INSERT INTO membership_payments(provider, transaction_id, user_id, amount_minor, "
            "currency, days, months, recorded_at) VALUES(?,?,?,?,?,?,?,?)",
            (*key, *terms, paid_at),
        )
        _recalculate(db, user_id, provider)
        return db.execute("SELECT expires_at FROM membership_payments WHERE provider=? AND transaction_id=?",
                          key).fetchone()[0]


def revoke_payment(db, *, provider, transaction_id):
    """Tombstone a sale even when the verified reversal arrives before settlement."""
    _validate_key(provider, transaction_id)
    key = (provider, transaction_id)
    with write_transaction(db):
        if not db.execute("INSERT OR IGNORE INTO membership_reversals VALUES(?,?)", key).rowcount:
            return False
        row = db.execute("SELECT user_id FROM membership_payments WHERE provider=? AND transaction_id=?",
                         key).fetchone()
        if row:
            db.execute("UPDATE membership_payments SET expires_at=NULL WHERE provider=? AND transaction_id=?", key)
            _recalculate(db, row["user_id"], provider)
        return True


def main():
    parser = argparse.ArgumentParser(description="Record a provider-confirmed settled membership payment.")
    parser.add_argument("--user-id", required=True, help="Verified Neon account ID")
    parser.add_argument("--provider", required=True)
    parser.add_argument("--transaction-id", required=True, help="Unique ID from the provider's settlement record")
    parser.add_argument("--amount-minor", required=True, type=int, help="Settled amount in currency minor units")
    parser.add_argument("--currency", required=True, help="Three-letter currency code")
    duration = parser.add_mutually_exclusive_group(required=True)
    duration.add_argument("--days", type=int, help="Purchased duration")
    duration.add_argument("--months", type=int, choices=[1], help="One UTC calendar month")
    payment = parser.parse_args()
    settings = Settings.from_env()
    if settings.chat_auth_mode != "neon" or not settings.db_path.is_file():
        parser.error("set DB_PATH to the initialized account gateway database and CHAT_AUTH_MODE to neon")
    try:
        with closing(connect_db(settings.db_path)) as db:
            expires = record_payment(db, **vars(payment))
    except (ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"Could not record payment: {exc}\n")
    print("Receipt membership expiry:", datetime.fromtimestamp(expires, timezone.utc).isoformat() if expires else "reversed")


if __name__ == "__main__":
    main()
