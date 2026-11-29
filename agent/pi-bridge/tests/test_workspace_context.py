import uuid

import pytest
from fastapi import HTTPException

import account_store as store
from workspace_context import summary


def session(path, owner, text="user-only-private-input"):
    sid = str(uuid.uuid4())
    _, mid, _ = store.reserve(path, owner, sid, text)
    return sid, store.Reply(path, mid)


def alignment(path, sid, *, columns=214):
    result = {
        "kind": "research_msa", "dataset": "adk-bacterial", "method": "mmseqs2",
        "selection": "P69441", "alignment_columns": columns,
        "rows": [{"accession": "P69441", "alignment": "sequence-not-for-the-model"}],
    }
    store.save_research_result(path, sid, result)
    return result


def tool(reply, name, text, **end):
    reply.apply("tool", {"name": name, "phase": "start", "summary": text})
    reply.apply("tool", {"name": name, "phase": "end", "ok": True, **end})


def test_workspace_summary_uses_saved_fields_and_session_scope(tmp_path):
    path = tmp_path / "context.db"
    store.initialize(path)
    sid, reply = session(path, "alice")
    result = alignment(path, sid)
    tool(reply, "research_msa", "adk-bacterial · mmseqs2", result_id=result["id"])
    pair = {"kind": "research_pair", "status": "complete", "inputs": ["4AKE:A", "1ANK:A"],
            "matched_residues": 214, "rmsd_angstrom": 2.125, "match_source": "msa",
            "trace": {"reference": ["coords-not-for-the-model"]}}
    store.save_research_result(path, sid, pair)
    tool(reply, "research_pair", "4AKE:A · 1ANK:A", result_id=pair["id"])
    tool(reply, "public_structure", "6B3R:A", accession="6B3R")
    reply.apply("text", {"delta": "assistant-only-private-output"})
    reply.apply("done", {"ok": True})

    text = summary(path, "alice", sid)
    for detail in ("6B3R:A", "4AKE:A", "1ANK:A", "2.125", "adk-bacterial", "P69441", "214"):
        assert detail in text
    for detail in ("user-only-private-input", "assistant-only-private-output",
                   "sequence-not-for-the-model", "coords-not-for-the-model", result["id"]):
        assert detail not in text
    unrelated, _ = session(path, "alice")
    assert summary(path, "alice", unrelated) == ""
    with pytest.raises(HTTPException) as error:
        summary(path, "bob", sid)
    assert error.value.status_code == 404


def test_legacy_successful_tool_logs_resolve_only_their_artifacts(tmp_path):
    path = tmp_path / "context.db"
    store.initialize(path)
    sid, reply = session(path, "alice")
    alignment(path, sid, columns=214)
    tool(reply, "research_msa", "adk-bacterial · mmseqs2")
    tool(reply, "public_structure", "4AKE:A")
    reply.apply("done", {"ok": True})

    _, mid, _ = store.reserve(path, "alice", sid, "later task")
    later = store.Reply(path, mid)
    alignment(path, sid, columns=212)
    later.apply("tool", {"name": "research_msa", "phase": "start", "summary": "adk-bacterial · mmseqs2"})
    later.apply("tool", {"name": "research_msa", "phase": "end", "ok": False})
    later.apply("done", {"ok": False})

    text = summary(path, "alice", sid)
    assert "4AKE:A" in text and "214 columns" in text
    assert "212 columns" not in text


def test_exact_result_reference_cannot_read_another_session(tmp_path):
    path = tmp_path / "context.db"
    store.initialize(path)
    other, _ = session(path, "bob")
    foreign_id = alignment(path, other)["id"]
    sid, reply = session(path, "alice")
    tool(reply, "research_msa", "adk-bacterial · mmseqs2", result_id=foreign_id)
    reply.apply("done", {"ok": True})
    assert summary(path, "alice", sid) == ""
