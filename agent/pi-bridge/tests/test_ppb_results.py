import importlib.util
import json
from pathlib import Path

import pytest


@pytest.fixture
def broker(tmp_path, monkeypatch):
    (tmp_path / "basic").write_text("example-only")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    script = Path(__file__).resolve().parents[2] / "ppb-broker.py"
    spec = importlib.util.spec_from_file_location("ppb_broker_test", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "STATE_DIR", tmp_path)
    return module


def test_view_without_receipt_does_not_call_ppb(broker, monkeypatch):
    monkeypatch.setattr(broker, "api", lambda *_: pytest.fail("unexpected upstream request"))
    assert broker.execute("view", "session") == {"ok": True, "result": None}


def test_accepts_mmcif_with_author_residue_number(broker):
    payload = b"""data_model
loop_
_atom_site.group_PDB
_atom_site.id
_atom_site.type_symbol
_atom_site.label_atom_id
_atom_site.label_alt_id
_atom_site.label_comp_id
_atom_site.label_asym_id
_atom_site.auth_asym_id
_atom_site.label_seq_id
_atom_site.auth_seq_id
_atom_site.pdbx_PDB_ins_code
_atom_site.Cartn_x
_atom_site.Cartn_y
_atom_site.Cartn_z
_atom_site.occupancy
_atom_site.B_iso_or_equiv
_atom_site.pdbx_PDB_model_num
ATOM 1 C CA . GLY X A 1 6 ? 1.0 2.0 3.0 1.0 20.0 1
#
"""
    assert broker.model_trace(payload, "cif") == {"A:6": [1.0, 2.0, 3.0]}


def test_view_returns_only_allowed_metrics_and_aligned_trace(broker, tmp_path, monkeypatch):
    job_id = "0000000000000001"
    (tmp_path / "receipt-session").write_text(job_id)
    job = {"key": job_id, "name1": "4AKE", "name2": "1AKE", "chains": "A",
           "match": {"n_match": 2, "rmsd": 7.131}, "force": {"n_edges": 2693, "cutoff": 12},
           "mpnn": {"status": "done", "dt": 41.2, "modes": {"forbidden": "private"}}}
    monkeypatch.setattr(broker, "api", lambda path, **kwargs: job)

    def pdb(points):
        return "\n".join(
            f"ATOM  {i:5d}  CA  ALA A{i:4d}    {x:8.3f}{y:8.3f}{z:8.3f}"
            for i, (x, y, z) in enumerate(points, 1)
        ).encode()

    def request(path, **kwargs):
        transform = {"R": [[0, -1, 0], [1, 0, 0], [0, 0, 1]], "t": [4, 5, 6]}
        if path.endswith("/1"):
            return pdb([(1, 2, 3), (4, 5, 6)]), {"x-format": "pdb"}
        assert path.endswith("/2")
        return pdb([(1, 2, 3), (4, 5, 6)]), {"x-format": "pdb", "x-transform": json.dumps(transform)}

    monkeypatch.setattr(broker, "request", request)
    result = broker.execute("view", "session")["result"]
    assert result == {
        "kind": "ppb_adenylate_kinase", "job_id": job_id, "inputs": ["4AKE:A", "1AKE:A"],
        "status": "complete", "matched_residues": 2, "rmsd_angstrom": 7.131, "edge_count": 2693,
        "cutoff_angstrom": 12, "compute_seconds": 41.2,
        "trace": {"residues": ["A:1", "A:2"], "reference": [[1, 2, 3], [4, 5, 6]],
                  "mobile": [[2, 6, 9], [-1, 9, 12]]},
    }
    for source, status in (("queued", "pending"), ("running", "running"), ("error", "failed"), ("idle", "unknown")):
        job["mpnn"]["status"] = source
        update = broker.execute("view", "session")["result"]
        assert update["status"] == status and "trace" not in update
    job["name1"] = "unrelated"
    with pytest.raises(ValueError):
        broker.execute("view", "session")


@pytest.mark.parametrize(("reference", "mobile"), (("4AKE", "1ANK"), ("1Z83", "7X7S")))
def test_pair_submits_only_structural_matching(broker, monkeypatch, reference, mobile):
    job_id, skey = "0000000000000001", "0000000000000002"
    calls = []

    def api(path, fields):
        calls.append((path, fields))
        if path == "/api/structure":
            return {"skey": skey, "name": reference, "chains": "A"}
        assert path == "/api/jobs"
        return {"key": job_id, "name2": mobile, "n_match": 3, "rmsd": 1.25, "mode": "numbering",
                "mpnn_done": "irrelevant"}

    def request(path, **_kwargs):
        assert path in (f"/api/jobs/{job_id}/model/1", f"/api/jobs/{job_id}/model/2")
        mobile_side = path.endswith("/2")
        offset = 5 if mobile_side else 0
        pdb = "\n".join(
            f"ATOM  {i:5d}  CA  ALA A{i+offset:4d}    {float(i):8.3f}{2.0:8.3f}{3.0:8.3f}"
            for i in range(1, 4)
        ).encode()
        headers = {"x-format": "pdb"}
        if mobile_side:
            headers["x-transform"] = json.dumps({"R": [[1, 0, 0], [0, 1, 0], [0, 0, 1]], "t": [0, 0, 0]})
        calls.append((path, None))
        return pdb, headers

    monkeypatch.setattr(broker, "api", api)
    monkeypatch.setattr(broker, "request", request)
    response = broker.execute(f"pair-{reference}-{mobile}", "session")
    assert calls == [
        ("/api/structure", {"pdb_id": reference, "chains": "A"}),
        ("/api/jobs", {"skey": skey, "id2": mobile}),
        (f"/api/jobs/{job_id}/model/1", None),
        (f"/api/jobs/{job_id}/model/2", None),
    ]
    result = response["result"]
    assert response["ok"] and result["status"] == "complete"
    assert result["inputs"] == [f"{reference}:A", f"{mobile}:A"]
    assert result["reference"]["A:1"] == result["mobile"]["A:6"] == [1, 2, 3]
    assert result["matched_residues"] == 3 and result["rmsd_angstrom"] == 1.25
    assert "mpnn_done" not in result


@pytest.mark.parametrize("action", ("pair-4AKE-1Z83", "pair-4AKE-4AKE", "pair-4AKE-6B3R", "pair-/run"))
def test_pair_rejects_unapproved_inputs_before_upstream_request(broker, monkeypatch, action):
    monkeypatch.setattr(broker, "api", lambda *_: pytest.fail("unexpected upstream request"))
    with pytest.raises(ValueError):
        broker.execute(action, "session")
