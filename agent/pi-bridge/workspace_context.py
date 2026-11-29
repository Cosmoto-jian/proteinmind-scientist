"""Bounded, account-owned summaries of completed workspace results."""
import json

import account_store as store
from public_structure import ACCESSIONS
from research import DATASETS, STRUCTURES


_TOOL_NAMES = ("public_structure", "research_msa", "research_pair")
_RECENT_TURNS = 12
_RESULT_LIMIT = 6


def _decoded(value, expected):
    try:
        value = json.loads(value)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, expected) else None


def _completions(tools):
    starts = {}
    completed = []
    for tool in tools:
        if not isinstance(tool, dict) or tool.get("name") not in _TOOL_NAMES:
            continue
        name = tool["name"]
        if tool.get("phase") == "start":
            starts[name] = tool.get("summary")
        elif tool.get("phase") == "end":
            start = starts.pop(name, None)
            if tool.get("ok") is True:
                completed.append((tool, start))
    return reversed(completed)


def _result_details(kind, payload):
    if not payload or payload.get("kind") != kind:
        return None
    if kind == "research_msa":
        dataset_id, method = payload.get("dataset"), payload.get("method")
        dataset = DATASETS.get(dataset_id) if isinstance(dataset_id, str) else None
        selection = payload.get("selection")
        columns, rows = payload.get("alignment_columns"), payload.get("rows")
        if not dataset or type(columns) is not int or not 2 <= columns <= dataset.get("max_columns", 512):
            return None
        if not isinstance(rows, list) or not 1 <= len(rows) <= len(dataset["entries"]):
            return None
        if method == "mmseqs2" and any(row["accession"] == selection for row in dataset["entries"]):
            alignment = f"MMseqs2 reference {selection}"
        elif method == "hmmer" and selection == dataset["profile"]:
            alignment = f"HMMER profile {selection}"
        else:
            return None
        return (f"{dataset_id} · {method}",
                f"MSA {dataset_id} ({dataset['label']}), {alignment}: {len(rows)} sequences, {columns} columns.")
    if kind == "research_pair":
        inputs = payload.get("inputs")
        if (payload.get("status") != "complete" or not isinstance(inputs, list) or len(inputs) != 2
                or not all(isinstance(item, str) and item in STRUCTURES for item in inputs)):
            return None
        left, right = inputs
        dataset = DATASETS[STRUCTURES[left]["dataset"]]
        matched, deviation = payload.get("matched_residues"), payload.get("rmsd_angstrom")
        if (left == right or STRUCTURES[left]["dataset"] != STRUCTURES[right]["dataset"]
                or type(matched) is not int or not 3 <= matched <= dataset.get("max_pair_residues", 300)
                or type(deviation) not in (int, float) or not 0 <= deviation <= 100_000):
            return None
        method = " using the recorded MSA correspondence" if payload.get("match_source") == "msa" else ""
        return (f"{left} · {right}",
                f"PPB comparison {left} vs {right}{method}: {matched} matched residues, RMSD {deviation:.3f} Å.")
    return None


def summary(path, owner, sid):
    """Return result data for this session without replaying user text or raw artifacts."""
    with store.database(path) as db:
        db.execute("BEGIN")
        store.owned(db, owner, sid)
        turns = db.execute(
            "SELECT created_at, status, tools FROM messages WHERE session_id=? AND role='assistant' "
            "ORDER BY id DESC LIMIT ?", (sid, _RECENT_TURNS)).fetchall()
        records = {
            row["id"]: (row["kind"], row["created_at"], details)
            for row in db.execute(
                "SELECT id, kind, created_at, content FROM research_results WHERE session_id=? "
                "ORDER BY rowid DESC LIMIT ?", (sid, 2 * _RECENT_TURNS))
            if (details := _result_details(row["kind"], _decoded(row["content"], dict)))
        }

    lines = []
    seen = set()
    next_turn = None
    for turn in turns:
        created = turn["created_at"]
        tools = _decoded(turn["tools"], list) if turn["status"] != "streaming" else None
        for tool, start in _completions(tools or []):
            kind = tool["name"]
            if kind == "public_structure":
                receipt = next((f"{value}:A" for value in ACCESSIONS
                                if tool.get("accession", "") == value or
                                ("accession" not in tool and start == f"{value}:A")), None)
                if receipt is not None and receipt not in seen:
                    lines.append(f"Public structure preview: {receipt} (RCSB PDB).")
                    seen.add(receipt)
            else:
                # Old successful events predate result IDs. Match within their turn.
                for key, (record_kind, saved, (label, text)) in records.items():
                    if key in seen or record_kind != kind or saved < created or (next_turn and saved >= next_turn):
                        continue
                    if ("result_id" in tool and tool["result_id"] == key) or ("result_id" not in tool and start == label):
                        lines.append(text)
                        seen.add(key)
                        break
            if len(lines) >= _RESULT_LIMIT:
                break
        if len(lines) >= _RESULT_LIMIT:
            break
        next_turn = created

    return "\n".join(f"- {line}" for line in lines)
