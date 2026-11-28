#!/usr/bin/python3
"""Run as root. Preserve the inode of the nginx container's htpasswd bind mount."""
import base64
import fcntl
import http.client
import os
from pathlib import Path
import secrets
import subprocess

cred = Path("/etc/pi-bridge/ppb.basic")
passwords = Path("/opt/ppb/htpasswd")
os.umask(0o077)
with passwords.open("r+b") as file:
    fcntl.flock(file, fcntl.LOCK_EX)
    prev = file.read()
    rows = [row for row in prev.splitlines() if row.startswith(b"piagent:")]
    if rows and not cred.is_file():
        raise SystemExit("piagent already exists without the broker credential")
    if not cred.exists():
        with cred.open("x") as new:
            new.write("piagent:" + secrets.token_urlsafe(32))
    if not rows:
        backup = cred.parent / "htpasswd.before-piagent"
        if not backup.exists():
            with backup.open("xb") as snapshot:
                snapshot.write(prev)
                snapshot.flush()
                os.fsync(snapshot.fileno())
        password = cred.read_bytes().strip().split(b":", 1)[1]
        digest = subprocess.check_output(["openssl", "passwd", "-apr1", "-stdin"], input=password+b"\n").strip()
        if prev and not prev.endswith(b"\n"):
            file.write(b"\n")
        file.write(b"piagent:" + digest + b"\n")
        file.flush()
        os.fsync(file.fileno())
    file.seek(0)
    assert file.read().startswith(prev)
subprocess.run(["docker", "exec", "ppb-nginx-1", "nginx", "-t"], check=True)
subprocess.run(["docker", "exec", "ppb-nginx-1", "nginx", "-s", "reload"], check=True)
conn = http.client.HTTPConnection("127.0.0.1", 8080, timeout=10)
conn.request("GET", "/", headers={"Authorization": "Basic "+base64.b64encode(cred.read_bytes().strip()).decode()})
assert conn.getresponse().status == 200, "protected ppb endpoint rejected new account"
subprocess.run(["systemctl", "enable", "--now", "pm-ppb.socket", "pi-cleanup.timer"], check=True)
print("Protected ppb endpoint accepted piagent, prior htpasswd rows preserved")
