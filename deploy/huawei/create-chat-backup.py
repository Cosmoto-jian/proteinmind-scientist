#!/usr/bin/env python3
"""Encrypt a consistent chat recovery set with the operator's public certificate."""
import fcntl
import grp
import os
from pathlib import Path
import sqlite3
import subprocess
import tarfile
import tempfile
from contextlib import closing

ROOT = Path("/var/lib/pi-bridge")
DEST = ROOT / "backup"
DB = ROOT / "accounts/chat.db"
CERT = "/etc/pi-bridge/backup-recipient.pem"


def main():
    os.umask(0o077)
    # Both legacy and account turns hold shared locks for their entire Pi run.
    with (DB.parent / "runs.lock").open("rb") as lock, tempfile.TemporaryDirectory(dir="/run") as temp:
        fcntl.flock(lock, fcntl.LOCK_EX)
        snapshot = Path(temp) / "chat.db"
        with closing(sqlite3.connect(DB.as_uri()+"?mode=ro", uri=True)) as source, \
                closing(sqlite3.connect(snapshot)) as target:
            source.backup(target)
            if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("SQLite check failed")
        current = DEST / ".building.cms"
        try:
            with subprocess.Popen(["openssl", "cms", "-encrypt", "-aes-256-gcm", "-binary", "-stream",
                                   "-outform", "DER", "-out", str(current), CERT],
                                  stdin=subprocess.PIPE) as encrypt:
                with encrypt.stdin, tarfile.open(fileobj=encrypt.stdin, mode="w|gz") as archive:
                    archive.add(snapshot, "accounts/chat.db")
                    legacy = ROOT / "legacy/chat.db"
                    if legacy.is_file():
                        archive.add(legacy, "legacy/chat.db")
                    for path, prefix in [(ROOT/"sessions", "sessions"), (Path("/var/lib/pm-ppb"), "receipts")]:
                        for item in sorted(path.glob("*")):
                            if item.is_file() and not item.is_symlink():
                                archive.add(item, prefix + "/" + item.name)
                if encrypt.wait() != 0:
                    raise RuntimeError("snapshot encryption failed")
            os.chown(current, 0, grp.getgrnam("pibridge").gr_gid)
            current.chmod(0o640)
            current.replace(DEST/"latest.cms")
        finally:
            current.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
