"""Snapshot the live SQLite database and store the related site configuration."""

import os
import pwd
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path("/srv/proteinmind")
BACKUPS = ROOT / "backups"


def snapshot_database(target_path):
    db = ROOT / "data/proteinmind.db"
    with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)) as source:
        with closing(sqlite3.connect(target_path)) as target:
            # The parent directory can only be modified by root.
            target.execute("PRAGMA journal_mode=MEMORY")
            source.backup(target)


def main():
    os.umask(0o077)
    now = datetime.now(timezone.utc)
    filename = f"proteinmind-{now:%Y%m%dT%H%M%S%fZ}.tar.gz"
    with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory(dir=BACKUPS) as out:
        workspace = Path(directory)
        staging = Path(out)
        account = pwd.getpwnam("proteinmind")
        snapshot = workspace / "proteinmind.db"
        snapshot.touch(mode=0o600)
        os.chown(snapshot, account.pw_uid, account.pw_gid)
        workspace.chmod(0o711)
        # SQLite can create WAL sidecar files even on a read-only connection.
        # Do that as the database owner while keeping configuration and archives private.
        subprocess.run(
            [sys.executable, __file__, "--snapshot", str(snapshot)],
            user=account.pw_uid, group=account.pw_gid, extra_groups=[], check=True,
        )
        os.chown(snapshot, 0, 0)
        # The completed snapshot is immutable and has no WAL sidecar.
        with closing(sqlite3.connect(f"{snapshot.as_uri()}?immutable=1", uri=True)) as check:
            if check.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError("Backup database failed SQLite integrity check")
        with tarfile.open(staging / filename, "w:gz") as archive:
            archive.add(snapshot, arcname="proteinmind.db")
            archive.add(ROOT / ".env", arcname=".env")
            archive.add("/etc/nginx/sites-available/proteinmind.cn", arcname="proteinmind.cn.nginx")
        (staging / filename).replace(BACKUPS / filename)

    cutoff = (now - timedelta(days=7)).timestamp()
    for path in BACKUPS.glob("proteinmind-*.tar.gz"):
        if path.is_file() and path.stat().st_mtime < cutoff:
            path.unlink()
    print(f"Saved {filename}")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--snapshot":
        snapshot_database(sys.argv[2])
    else:
        main()
