#!/usr/bin/env python3
"""Run on the AWS host, reading only the encrypted archive across the reverse tunnel."""
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
import os
from pathlib import Path
import shutil
import tempfile
from urllib.request import build_opener, ProxyHandler, Request

base = Path("/var/backups/proteinmind-chat")
now = datetime.now(timezone.utc)
token = os.environ["CHAT_BACKUP_TOKEN"]
req = Request("http://127.0.0.1:9101/v1/backup/latest", headers={"Authorization": "Bearer " + token})
with build_opener(ProxyHandler({})).open(req, timeout=180) as source:
    stamp = parsedate_to_datetime(source.headers["Last-Modified"])
    if now - stamp > timedelta(hours=23) or stamp > now + timedelta(minutes=5):
        raise RuntimeError("Huawei snapshot is stale")
    size = int(source.headers["Content-Length"])
    if source.headers.get_content_type() != "application/octet-stream" or size < 64:
        raise RuntimeError("invalid encrypted snapshot response")
    with tempfile.NamedTemporaryFile(dir=base, delete=False) as dest:
        temp = Path(dest.name)
        try:
            shutil.copyfileobj(source, dest)
            dest.flush()
            os.fsync(dest.fileno())
            if dest.tell() != size:
                raise RuntimeError("incomplete download")
            temp.replace(base / (stamp.strftime("%Y%m%dT%H%M%SZ") + ".cms"))
        finally:
            temp.unlink(missing_ok=True)
for path in base.glob("????????T??????Z.cms"):
    if datetime.strptime(path.name, "%Y%m%dT%H%M%SZ.cms").replace(tzinfo=timezone.utc) < now - timedelta(days=7):
        path.unlink()
