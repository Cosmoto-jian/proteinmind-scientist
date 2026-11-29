import uuid

import pytest
from fastapi.testclient import TestClient

import research
from app import create_app


def test_research_tasks_share_only_their_conversations_alignment(settings, monkeypatch):
    accession = "P69441"
    dataset = "adk-bacterial"
    row = research.get_sequence(dataset, accession)
    points = {"A:1": [0, 0, 0], "A:2": [1, 0, 0], "A:3": [0, 1, 0]}

    async def ppb(operation, _private, timeout=8):
        if operation == "view":
            return None
        assert operation == "pair-4AKE-1ANK"
        return {"inputs": ["4AKE:A", "1ANK:A"], "reference": points, "mobile": points,
                "job_id": "0000000000000001"}

    def msa(actual_dataset, method, selection):
        assert (actual_dataset, method, selection) == (dataset, "mmseqs2", accession)
        return {"kind": "research_msa", "dataset": dataset, "method": method, "selection": selection,
                "alignment_columns": len(row), "rows": [{"accession": accession, "alignment": row}]}

    monkeypatch.setattr("research.run_alignment", msa)
    monkeypatch.setattr("app.ppb_call", ppb)
    sid = str(uuid.uuid4())
    owner = {"Authorization": "Bearer tok", "X-PM-User": "alice", "X-Session-Id": sid}
    other = {**owner, "X-PM-User": "bob"}
    with TestClient(create_app(settings)) as client:
        def run(message, session_id=sid, headers=owner):
            return client.post("/v1/account/stream", headers=headers,
                               json={"session_id": session_id, "message": message})

        assert client.get("/v1/account/research/catalog").status_code == 401
        assert len(client.get("/v1/account/research/catalog", headers=owner).json()["datasets"]) >= 2
        assert run("/msa /tmp/input hmmer external-profile").status_code == 422
        assert run("/pair 4AKE:A 7X7S:A").status_code == 422
        assert '"ok": true' in run(f"/msa {dataset} mmseqs2 {accession}").text
        stored = client.get("/v1/account/results", headers=owner).json()["research"]["alignments"][0]
        pair = f"/pair 4AKE:A 1ANK:A {stored['id']}"
        assert run(pair, headers=other).status_code == 404
        assert run(pair, session_id=str(uuid.uuid4())).status_code == 404
        assert '"ok": true' in run(pair).text
        result = client.get("/v1/account/results", headers=owner).json()["research"]["pair"]
        assert result["alignment_id"] == stored["id"]
        assert result["match_source"] == "msa"
        assert result["matched_residues"] == 3 and result["rmsd_angstrom"] == 0
        assert client.get("/v1/account/results", headers=other).status_code == 404


def test_author_numbered_coordinates_use_reviewed_offsets():
    accession = "P00568"
    sequence = research.get_sequence("ak1-mammals", accession)
    alignment = {"dataset": "ak1-mammals", "rows": [{"accession": accession, "alignment": sequence}]}
    assert research.position_columns(alignment, research.STRUCTURES["1Z83:A"])[0] == "A:1"
    assert research.position_columns(alignment, research.STRUCTURES["7X7S:A"])[0] == "A:6"


@pytest.mark.parametrize(("message", "expected"), [
    ("请比较 4AKE 和 1ANK。", ("research_pair", ("4AKE:A", "1ANK:A", None))),
    ("Compare 1Z83:A and 7X7S:A.", ("research_pair", ("1Z83:A", "7X7S:A", None))),
    ("用 MMseqs2 比对哺乳动物 AK1，参考 P00568。", ("research_msa", ("ak1-mammals", "mmseqs2", "P00568"))),
    ("Use MMseqs2 to align mammalian AK1", ("research_msa", ("ak1-mammals", "mmseqs2", "P00568"))),
    ("请用 HMMER 对齐细菌腺苷酸激酶", ("research_msa", ("adk-bacterial", "hmmer", "adk-bacterial-v1"))),
    ("分析一下 4ake 的MSA", ("research_msa", ("adk-bacterial", "mmseqs2", "P69441"))),
    ("Run MSA for 7X7S:A.", ("research_msa", ("ak1-mammals", "mmseqs2", "P00568"))),
    ("分析一下 6B3R 的 MSA", ("research_msa", ("piezo1-mammals", "mmseqs2", "E2JF22"))),
    ("分析一下 Piezo1 的MSA", ("research_msa", ("piezo1-mammals", "mmseqs2", "E2JF22"))),
    ("比较 6B3R 和 7WLU", ("research_pair", ("6B3R:A", "7WLU:A", None))),
    ("Run MSA for 4AKE:B", None),
    ("不要分析 4AKE 的 MSA", None),
    ('"分析一下 4AKE 的 MSA"', None),
    ("How do I compare 4AKE and 1ANK?", None),
    ("比较 4AKE 和 1ANK需要什么条件？", None),
    ("不要比较 4AKE 和 1ANK", None),
    ("Use MMseqs2 to align mammalİan AK1", None),
    ('"比较 4AKE 和 1ANK"', None),
])
def test_natural_language_tasks_are_explicit(message, expected):
    assert research.parse(message) == expected


@pytest.mark.parametrize("message", ["比较 4AKE 和 7X7S", "比较 4AKE:B 和 1ANK:A",
                                    "用 MMseqs2 比对哺乳动物 AK1，参考 P69441"])
def test_natural_language_tasks_reuse_catalog_validation(message):
    with pytest.raises(ValueError):
        research.parse(message)


def test_piezo1_overlay_uses_shared_archive_coordinates():
    import gzip
    from pathlib import Path

    from Bio.PDB import PDBParser

    data = Path(research.__file__).parent / "research_data"
    left, right = "6B3R:A", "7WLU:A"
    traces = []
    for accession in (left[:4], right[:4]):
        with gzip.open(data / f"piezo1-{accession}-A.pdb.gz", "rt") as atoms:
            structure = PDBParser(QUIET=True).get_structure(accession, atoms)
        traces.append({f"A:{residue.id[1]}": residue["CA"].coord
                       for residue in structure[0]["A"]})
    sequence = research.get_sequence("piezo1-mammals", "E2JF22")
    assert len(sequence) == 2547
    alignment = {"id": "fixture", "dataset": "piezo1-mammals",
                 "rows": [{"accession": "E2JF22", "alignment": sequence}]}
    bounds = research.pair_columns(alignment, (left, right))
    result = research.pair_result(left, right, {"inputs": [left, right], "job_id": "fixture",
                                               "reference": traces[0], "mobile": traces[1]}, alignment, bounds)
    assert result["matched_residues"] == 1386
    assert result["rmsd_angstrom"] == pytest.approx(11.154, abs=0.001)


def test_pair_without_msa_computes_and_then_reuses_compatible_alignment(settings, monkeypatch):
    seen = []
    positions = {"A:1": [0, 0, 0], "A:2": [1, 0, 0], "A:3": [0, 1, 0]}

    def msa(dataset, method, accession):
        seen.append((dataset, method, accession))
        sequence = research.get_sequence(dataset, accession)
        return {"kind": "research_msa", "dataset": dataset, "method": method, "selection": accession,
                "alignment_columns": len(sequence), "rows": [{"accession": accession, "alignment": sequence}]}

    async def ppb(operation, _private, timeout=8):
        if operation == "view":
            return None
        seen.append(operation)
        return {"job_id": "0000000000000001", "inputs": ["4AKE:A", "1ANK:A"],
                "reference": positions, "mobile": positions}

    monkeypatch.setattr("research.run_alignment", msa)
    monkeypatch.setattr("app.ppb_call", ppb)
    sid = str(uuid.uuid4())
    owner = {"Authorization": "Bearer tok", "X-PM-User": "alice", "X-Session-Id": sid}
    payload = {"session_id": sid, "message": "请比较 4AKE 和 1ANK。"}
    with TestClient(create_app(settings)) as client:
        computed = client.post("/v1/account/stream", headers=owner, json=payload)
        assert computed.text.index('"name": "research_msa"') < computed.text.index('"name": "research_pair"')
        output = client.get("/v1/account/results", headers=owner).json()["research"]
        alignment = output["alignments"][0]
        assert output["pair"]["alignment_id"] == alignment["id"]
        assert output["pair"]["alignment_selection"] == "computed"
        reused = client.post("/v1/account/stream", headers=owner, json=payload)
        assert '"name": "research_msa"' not in reused.text and '"ok": true' in reused.text
        output = client.get("/v1/account/results", headers=owner).json()["research"]
        assert [item["id"] for item in output["alignments"]] == [alignment["id"]]
        assert output["pair"]["alignment_selection"] == "reused"
        assert output["pair"]["alignment_id"] == alignment["id"]
    assert seen == [("adk-bacterial", "mmseqs2", "P69441"), "pair-4AKE-1ANK", "pair-4AKE-1ANK"]


def test_failed_automatic_msa_never_submits_ppb(settings, monkeypatch):
    def msa(*_):
        raise RuntimeError("unavailable")

    async def ppb(*_, **kwargs):
        raise AssertionError("PPB started after MSA failure")

    monkeypatch.setattr("research.run_alignment", msa)
    monkeypatch.setattr("app.ppb_call", ppb)
    with TestClient(create_app(settings)) as client:
        response = client.post("/v1/account/stream", headers={"Authorization": "Bearer tok", "X-PM-User": "alice"},
                               json={"session_id": str(uuid.uuid4()), "message": "/pair 4AKE:A 1ANK:A"})
        assert '"code": "RESEARCH_FAILED"' in response.text and '"name": "research_pair"' not in response.text
