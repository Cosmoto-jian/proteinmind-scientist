from contextlib import closing
from datetime import datetime, timedelta, timezone
import fcntl
import os
from pathlib import Path
import pwd
import sqlite3
import sys
import time

sys.path.insert(0, "/opt/pi-bridge")
from account_store import cleanup

root = Path("/var/lib/pi-bridge")
with (root / "accounts/runs.lock").open("rb") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    # SQLite journals must have the same owner as the service that may recover them.
    os.seteuid(pwd.getpwnam("pibridge").pw_uid)
    try:
        cleanup(root / "accounts/chat.db")
    finally:
        os.seteuid(0)
    legacy = root / "legacy/chat.db"
    if legacy.is_file():
        cutoff = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
        with closing(sqlite3.connect(legacy)) as db, db:
            db.execute("delete from chat_messages where created_at < ? or session_id in "
                       "(select id from chat_sessions where last_active_at < ?)", (cutoff, cutoff))
            db.execute("delete from chat_sessions where last_active_at < ?", (cutoff,))
    for receipt in Path("/var/lib/pm-ppb").glob("receipt-*"):
        if receipt.lstat().st_mtime < time.time() - 90*86400:
            receipt.unlink()
