"""Initialize production credentials. Read one bridge token from standard input."""

import hashlib
import hmac
import os
import re
import secrets
import sys
import tempfile
from pathlib import Path

SITE = Path("/srv/proteinmind")
ENV = SITE / ".env"
ACCESS = Path("/root/proteinmind-access-code")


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


def code_hash(code, salt):
    return hashlib.scrypt(code.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1, dklen=32).hex()


def main():
    os.umask(0o077)
    token = sys.stdin.read(200).strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token):
        raise SystemExit("Expected one bridge token on standard input")
    if ENV.exists():
        fields = dict(line.split("=", 1) for line in ENV.read_text().splitlines() if line)
        if not hmac.compare_digest(token, fields.get("BRIDGE_TOKEN", "")):
            raise SystemExit("Existing bridge token differs; use the rotation procedure")
        if not ACCESS.is_file() or not hmac.compare_digest(
            code_hash(ACCESS.read_text().strip(), fields["CHAT_ACCESS_CODE_SALT"]),
            fields["CHAT_ACCESS_CODE_HASH"],
        ):
            raise SystemExit("Saved access code and environment disagree")
        return
    if not ACCESS.exists():
        write_private(ACCESS, secrets.token_urlsafe(18) + "\n")
    code = ACCESS.read_text().strip()
    if not code:
        raise SystemExit("Saved access code file is empty")
    salt = secrets.token_hex(16)
    fields = {
        "DB_PATH": "/srv/proteinmind/data/proteinmind.db",
        "STATIC_DIR": "/srv/proteinmind/static",
        "CHAT_ACCESS_CODE_HASH": code_hash(code, salt),
        "CHAT_ACCESS_CODE_SALT": salt,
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
