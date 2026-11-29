"""Initialize production credentials. Read one bridge token from standard input."""

import hmac
import os
import re
import secrets
import sys
import tempfile
from pathlib import Path

SITE = Path("/srv/proteinmind")
ENV = SITE / ".env"


def write_private(path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
            os.link(tmp, path)  # Never replace an existing credential file.
        finally:
            tmp.unlink(missing_ok=True)


def main():
    os.umask(0o077)
    token = sys.stdin.read(200).strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token):
        raise SystemExit("Expected one bridge token on standard input")
    if ENV.exists():
        fields = dict(line.split("=", 1) for line in ENV.read_text().splitlines() if line)
        if not hmac.compare_digest(token, fields.get("BRIDGE_TOKEN", "")):
            raise SystemExit("Existing bridge token differs; use the rotation procedure")
        return
    auth_base = os.environ.get("NEON_AUTH_BASE_URL", "").strip().rstrip("/")
    if not re.fullmatch(r"https://[a-zA-Z0-9.-]+/[a-zA-Z0-9_-]+/auth", auth_base):
        raise SystemExit("Set NEON_AUTH_BASE_URL to the project's managed auth URL")
    fields = {
        "DB_PATH": "/srv/proteinmind/data/proteinmind.db",
        "STATIC_DIR": "/srv/proteinmind/static",
        "CHAT_AUTH_MODE": "neon",
        "NEON_AUTH_BASE_URL": auth_base,
        "PROTEINMIND_PUBLIC_ORIGIN": "https://proteinmind.cn",
        "ADMIN_TOKEN": secrets.token_urlsafe(32),
        "BRIDGE_URL": "http://127.0.0.1:9101",
        "BRIDGE_TOKEN": token,
        "IP_HASH_SALT": secrets.token_hex(32),
        "ALLOWED_ORIGINS": "https://proteinmind.cn,https://www.proteinmind.cn",
        "SERVE_STATIC": "0",
    }
    write_private(ENV, "".join(f"{key}={value}\n" for key, value in fields.items()))


if __name__ == "__main__":
    main()
