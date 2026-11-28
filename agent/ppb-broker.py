"""Socket-activated ppb adapter. Requests select one predefined operation."""
import base64
import http.client
import json
import os
import re
import socket
from pathlib import Path
from urllib.parse import urlencode

STATE_DIR = Path("/var/lib/pm-ppb")
AUTH = Path(os.environ["CREDENTIALS_DIRECTORY"], "basic").read_bytes().strip()
HEADERS = {"Authorization": "Basic " + base64.b64encode(AUTH).decode()}


def api(path, fields=None):
    conn = http.client.HTTPConnection("127.0.0.1", 8080, timeout=25)
    headers = dict(HEADERS)
    body = None
    if fields is not None:
        body = urlencode(fields)
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    try:
        conn.request("GET" if fields is None else "POST", path, body, headers)
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"ppb HTTP {response.status}")
        return json.loads(response.read(2_000_000))
    finally:
        conn.close()


def key(value):
    if not re.fullmatch("[0-9a-f]{16}", value):
        raise ValueError("invalid ppb identifier")
    return value


def execute(action, session):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", session):
        raise ValueError("invalid session")
    receipt = STATE_DIR / ("receipt-" + session)
    if action == "health":
        data = api("/api/health")
        return {"ok": data["ok"], "version": data["version"], "queue": data["queue"], "http": 200}
    if action == "submit":
        structure = api("/api/structure", {"pdb_id": "4AKE", "chains": "A"})
        job = api("/api/jobs", {"skey": key(structure["skey"]), "id2": "1AKE"})
        job_id = key(job["key"])
        api(f"/api/jobs/{job_id}/run", {})
        stage = STATE_DIR / ".receipt.new"
        stage.write_text(job_id)
        stage.replace(receipt)
        return {"ok": True, "job": job_id, "inputs": ["4AKE:A", "1AKE:A"], "matched": job["n_match"], "rmsd_angstrom": job["rmsd"]}
    if action not in ("status", "result"):
        raise ValueError("unknown operation")
    if not receipt.is_file():
        return {"ok": False, "message": "Submit the adenylate kinase comparison first."}
    job_id = key(receipt.read_text())
    job = api(f"/api/jobs/{job_id}")
    result = {"ok": True, "job": job_id, "inputs": ["4AKE:A", "1AKE:A"], "status": job["mpnn"]["status"]}
    if action == "result":
        result.update(match=job["match"], edges=job["force"]["n_edges"], cutoff_angstrom=job["force"]["cutoff"])
        if result["status"] == "done":
            result["compute_seconds"] = job["mpnn"]["dt"]
    return result


with socket.socket(fileno=3) as listener:
    while True:
        peer, _ = listener.accept()
        with peer:
            peer.settimeout(3)
            try:
                raw = peer.makefile("rb").readline(160)
                answer = execute(*raw.decode("ascii").strip().split(" ", 1))
            except RuntimeError as err:
                answer = {"ok": False, "message": str(err)}
            except (TypeError, ValueError, KeyError, OSError, http.client.HTTPException):
                answer = {"ok": False, "message": "Invalid request or ppb unavailable"}
            try:
                peer.sendall(json.dumps(answer).encode() + b"\n")
            except OSError:
                pass
