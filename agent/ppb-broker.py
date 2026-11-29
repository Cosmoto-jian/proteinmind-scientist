"""Socket-activated ppb adapter. Requests select one predefined operation."""
import base64
import gzip
import http.client
from io import StringIO
import json
import math
import os
import re
import secrets
import socket
from pathlib import Path
from functools import lru_cache
from urllib.parse import urlencode

STATE_DIR = Path("/var/lib/pm-ppb")
RESEARCH_DATA = Path("/opt/pi-bridge/research_data")
AUTH = Path(os.environ["CREDENTIALS_DIRECTORY"], "basic").read_bytes().strip()
HEADERS = {"Authorization": "Basic " + base64.b64encode(AUTH).decode()}
PIEZO1_PAIR = frozenset(("6B3R", "7WLU"))
PAIR_GROUPS = (frozenset(("4AKE", "1AKE", "1ANK")), frozenset(("1Z83", "7X7S")), PIEZO1_PAIR)


def request(path, fields=None, *, upload=None, timeout=25, limit=2_000_000):
    conn = http.client.HTTPConnection("127.0.0.1", 8080, timeout=timeout)
    headers = dict(HEADERS)
    body = None
    if upload is not None:
        field, filename, contents = upload
        boundary = secrets.token_hex(16)
        parts = [
            f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode("ascii")
            for key, value in fields.items()
        ]
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
                     'Content-Type: application/octet-stream\r\n\r\n'.encode("ascii"))
        body = b"".join([*parts, contents, f"\r\n--{boundary}--\r\n".encode("ascii")])
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    elif fields is not None:
        body = urlencode(fields)
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    try:
        conn.request("GET" if fields is None else "POST", path, body, headers)
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"ppb HTTP {response.status}")
        payload = response.read(limit + 1)
        if len(payload) > limit:
            raise ValueError("ppb response too large")
        return payload, {name.lower(): value for name, value in response.getheaders()}
    finally:
        conn.close()


def api(path, fields=None, *, timeout=25, upload=None):
    payload, _ = request(path, fields, timeout=timeout, upload=upload)
    return json.loads(payload)


def key(value):
    if not re.fullmatch("[0-9a-f]{16}", value):
        raise ValueError("invalid ppb identifier")
    return value


def triplet(values):
    if len(values) != 3 or not all(type(v) in (float, int) and math.isfinite(v) for v in values):
        raise ValueError("invalid PPB coordinates")
    return values


def alpha_carbons(payload):
    points = {}
    for atom in payload.decode("ascii").splitlines():
        if (len(atom) >= 54 and atom.startswith("ATOM  ") and atom[12:16].strip() == "CA"
                and atom[16] in " A" and atom[21] == "A"):
            label = f"A:{atom[22:27].strip()}"
            point = triplet([float(atom[i:i+8]) for i in (30, 38, 46)])
            points.setdefault(label, point)
    return points


def model_trace(payload, format):
    if format == "pdb":
        return alpha_carbons(payload)
    if format not in ("cif", "mmcif"):
        raise ValueError("unexpected PPB structure format")

    from Bio.PDB import FastMMCIFParser
    from Bio.PDB.PDBExceptions import PDBConstructionException

    try:
        structure = FastMMCIFParser(QUIET=True).get_structure("ppb", StringIO(payload.decode("utf-8")))
        model = next(structure.get_models())
    except (PDBConstructionException, StopIteration):
        raise ValueError("invalid PPB mmCIF model") from None
    points = {}
    for residue in model["A"]:
        kind, position, insertion = residue.id
        if kind == " " and "CA" in residue:
            label = f"A:{position}{insertion.strip()}"
            points[label] = triplet([float(value) for value in residue["CA"].coord])
    return points


def pair_models(job_id):
    points = []
    for number in (1, 2):
        model, headers = request(f"/api/jobs/{job_id}/model/{number}", timeout=4, limit=1_000_000)
        points.append(model_trace(model, headers.get("x-format")))
    fit = json.loads(headers["x-transform"])
    rotation = [triplet(row) for row in fit["R"]]
    translation = triplet(fit["t"])
    if len(rotation) != 3:
        raise ValueError("invalid PPB alignment")
    reference, mobile = points
    return reference, mobile, rotation, translation


@lru_cache(maxsize=8)
def aligned_trace(job_id, matched):
    reference, mobile, rotation, translation = pair_models(job_id)
    residues = [label for label in reference if label in mobile]
    if len(residues) != matched or not 2 <= matched <= 214:
        raise ValueError("unexpected correspondence in PPB alignment")
    return {
        "residues": residues, "reference": [reference[label] for label in residues],
        "mobile": [[round(sum(c * v for c, v in zip(row, mobile[label])) + offset, 3)
                    for row, offset in zip(rotation, translation)] for label in residues],
    }


def result_view(job_id):
    job = api(f"/api/jobs/{job_id}", timeout=2)
    if (job["key"], job["name1"], job["name2"], job["chains"]) != (job_id, "4AKE", "1AKE", "A"):
        raise ValueError("unexpected PPB inputs")
    match, force, run = job["match"], job["force"], job["mpnn"]
    state = {"queued": "pending", "running": "running", "done": "complete", "error": "failed"}
    result = {"kind": "ppb_adenylate_kinase", "job_id": job_id, "inputs": ["4AKE:A", "1AKE:A"],
              "status": state.get(run["status"], "unknown"), "matched_residues": match["n_match"],
              "rmsd_angstrom": match["rmsd"], "edge_count": force["n_edges"], "cutoff_angstrom": force["cutoff"]}
    if result["status"] == "complete":
        result["compute_seconds"] = run["dt"]
        try:
            result["trace"] = aligned_trace(job_id, match["n_match"])
        except (TypeError, ValueError, KeyError, OSError, RuntimeError, http.client.HTTPException):
            # Keep summary metrics usable if PPB cannot return a valid structure preview.
            pass
    return {"ok": True, "result": result}


def piezo1_upload(field, accession):
    # The fixed snapshots contain only chain-A Cα positions resolved in both deposits.
    with gzip.open(RESEARCH_DATA / f"piezo1-{accession}-A.pdb.gz", "rb") as snapshot:
        payload = snapshot.read(150_001)
    if len(payload) > 150_000:
        raise ValueError("PPB pair asset exceeds size limit")
    return field, f"{accession}.pdb", payload


def submit_pair(reference, mobile):
    if reference == mobile or not any({reference, mobile} <= group for group in PAIR_GROUPS):
        raise ValueError("unsupported structure pair")
    piezo1 = {reference, mobile} == PIEZO1_PAIR
    if piezo1:
        structure = api("/api/structure", {"chains": "A"}, upload=piezo1_upload("file", reference))
    else:
        structure = api("/api/structure", {"pdb_id": reference, "chains": "A"})
    if (structure["name"], structure["chains"]) != (reference, "A"):
        raise ValueError("unexpected structure entry")
    skey = key(structure["skey"])
    if piezo1:
        job = api("/api/jobs", {"skey": skey}, upload=piezo1_upload("file2", mobile))
    else:
        job = api("/api/jobs", {"skey": skey, "id2": mobile})
    job_id = key(job["key"])
    expected_name = f"{mobile}.pdb" if piezo1 else mobile
    if job["name2"] != expected_name or job["mode"] not in ("numbering", "sequence"):
        raise ValueError("unexpected pair entry")
    ref_points, mobile_points, rotation, translation = pair_models(job_id)
    matched, rmsd = job["n_match"], job["rmsd"]
    if (type(matched) is not int or not 3 <= matched <= min(len(ref_points), len(mobile_points))
            or type(rmsd) not in (int, float) or not math.isfinite(rmsd) or rmsd < 0):
        raise ValueError("invalid PPB pair metrics")
    if piezo1 and (matched != len(ref_points) or ref_points.keys() != mobile_points.keys()):
        raise ValueError("PPB did not match the shared Piezo1 residues")
    max_residues = 1500 if piezo1 else 214
    for points in (ref_points, mobile_points):
        if len(points) > max_residues or not all(re.fullmatch(r"A:-?\d{1,4}[A-Z]?", label) for label in points):
            raise ValueError("unexpected PPB residue labels")
    return {"ok": True, "result": {
        "kind": "ppb_pair", "status": "complete", "job_id": job_id,
        "inputs": [f"{reference}:A", f"{mobile}:A"], "matched_residues": matched,
        "rmsd_angstrom": rmsd, "match_mode": job["mode"],
        "reference": ref_points, "mobile": mobile_points,
        "rotation": rotation, "translation": translation,
    }}


def execute(action, session):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", session):
        raise ValueError("invalid session")
    receipt = STATE_DIR / ("receipt-" + session)
    if action == "health":
        data = api("/api/health")
        return {"ok": data["ok"], "version": data["version"], "queue": data["queue"], "http": 200}
    if pair := re.fullmatch(r"pair-([A-Z0-9]{4})-([A-Z0-9]{4})", action):
        return submit_pair(*pair.groups())
    if action == "submit":
        structure = api("/api/structure", {"pdb_id": "4AKE", "chains": "A"})
        job = api("/api/jobs", {"skey": key(structure["skey"]), "id2": "1AKE"})
        job_id = key(job["key"])
        api(f"/api/jobs/{job_id}/run", {})
        stage = STATE_DIR / ".receipt.new"
        stage.write_text(job_id)
        stage.replace(receipt)
        return {"ok": True, "job": job_id, "inputs": ["4AKE:A", "1AKE:A"], "matched": job["n_match"], "rmsd_angstrom": job["rmsd"]}
    if action not in ("status", "result", "view"):
        raise ValueError("unknown operation")
    if not receipt.is_file():
        if action == "view":
            return {"ok": True, "result": None}
        return {"ok": False, "message": "Submit the adenylate kinase comparison first."}
    job_id = key(receipt.read_text())
    if action == "view":
        return result_view(job_id)
    job = api(f"/api/jobs/{job_id}")
    result = {"ok": True, "job": job_id, "inputs": ["4AKE:A", "1AKE:A"], "status": job["mpnn"]["status"]}
    if action == "result":
        result.update(match=job["match"], edges=job["force"]["n_edges"], cutoff_angstrom=job["force"]["cutoff"])
        if result["status"] == "done":
            result["compute_seconds"] = job["mpnn"]["dt"]
    return result


if __name__ == "__main__":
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
