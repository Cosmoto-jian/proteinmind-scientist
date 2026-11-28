from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, Request

from app.db import connect_db


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def generate_access_code() -> str:
    return secrets.token_urlsafe(9)


def hash_access_code(code: str, salt_hex: str) -> str:
    return hashlib.scrypt(
        code.encode(),
        salt=bytes.fromhex(salt_hex),
        n=2**14,
        r=8,
        p=1,
        dklen=32,
    ).hex()


def verify_access_code(code: str, salt_hex: str, expected_hex: str) -> bool:
    if not code or not salt_hex or not expected_hex:
        return False
    try:
        actual = hash_access_code(code, salt_hex)
    except ValueError:
        return False
    return hmac.compare_digest(actual, expected_hex)


def hash_ip(ip: str, salt: str) -> str:
    return hmac.new(salt.encode(), ip.encode(), hashlib.sha256).hexdigest()


def client_ip(request: Request) -> str:
    real_ip = request.headers.get("x-real-ip")
    if real_ip:
        return real_ip.strip()
    return request.client.host if request.client else "unknown"


def enforce_rate_limit(
    conn, kind: str, key_hash: str, limit: int, window_seconds: int
) -> None:
    cutoff = (
        datetime.now(timezone.utc) - timedelta(seconds=window_seconds)
    ).isoformat()
    conn.execute("begin immediate")
    count = conn.execute(
        "select count(*) from rate_events where kind=? and key_hash=? and created_at>=?",
        (kind, key_hash, cutoff),
    ).fetchone()[0]
    if count >= limit:
        raise HTTPException(
            status_code=429,
            detail={"error": "rate_limited", "code": "RATE_LIMITED"},
        )
    conn.execute(
        "insert into rate_events(kind,key_hash,created_at) values(?,?,?)",
        (kind, key_hash, now_iso()),
    )
    conn.commit()


def require_access_code(request: Request) -> None:
    settings = request.app.state.settings
    key = hash_ip(client_ip(request), settings.ip_hash_salt)
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    conn = connect_db(settings.db_path)
    try:
        conn.execute("begin immediate")
        fails = conn.execute(
            "select count(*) from rate_events where kind='unlock_fail' and key_hash=? and created_at>=?",
            (key, cutoff),
        ).fetchone()[0]
        if fails >= 5:
            raise HTTPException(429, detail={"error": "rate_limited", "code": "RATE_LIMITED"})
        if not verify_access_code(request.headers.get("x-access-code", ""),
                                  settings.access_code_salt, settings.access_code_hash):
            conn.execute("insert into rate_events(kind,key_hash,created_at) values('unlock_fail',?,?)",
                         (key, now_iso()))
            conn.commit()
            raise HTTPException(401, detail={"error": "unauthorized", "code": "BAD_ACCESS_CODE"})
    finally:
        conn.close()


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(prog="python -m app.security")
    parser.add_argument("command", choices=["gen-code"])
    parser.parse_args()
    code = generate_access_code()
    salt = secrets.token_hex(16)
    print(f"CODE={code}")
    print(f"HASH={hash_access_code(code, salt)}")
    print(f"SALT={salt}")


if __name__ == "__main__":
    main()