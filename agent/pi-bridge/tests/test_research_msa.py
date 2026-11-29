import pytest

import research_msa


def test_reference_centered_rows_preserve_insertions_and_padding(tmp_path):
    path = tmp_path / "runs.a3m"
    path.write_text(">P69441\nAC-D\n>P16304\nAcgC-D\n>P27142\nAaC-D\n\0", encoding="ascii")
    rows = research_msa._a3m(path, {"P69441", "P16304", "P27142"}, 4)
    assert rows == {"P69441": "A..C-D", "P16304": "AcgC-D", "P27142": "Aa.C-D"}


def test_stockholm_retains_lowercase_and_multiple_blocks(tmp_path):
    path = tmp_path / "runs.sto"
    path.write_text("# STOCKHOLM 1.0\nP69441 A.\nP16304 Ag\n\nP69441 CD\nP16304 C-\n//\n",
                    encoding="ascii")
    rows = research_msa._stockholm(path, {"P69441", "P16304"})
    assert rows == {"P69441": "A.CD", "P16304": "AgC-"}


@pytest.mark.parametrize("args", [
    ("../../tmp", "mmseqs2", "P69441"),
    ("adk-bacterial", "shell", "P69441"),
    ("adk-bacterial", "mmseqs2", "P00568"),
    ("ak1-mammals", "hmmer", "adk-bacterial-v1"),
])
def test_execution_rejects_unapproved_selections(monkeypatch, args):
    def unexpected(*args, **kwargs):
        pytest.fail("Unapproved selection reached process execution")

    monkeypatch.setattr(research_msa.subprocess, "run", unexpected)
    with pytest.raises(ValueError):
        research_msa.run_alignment(*args)


def test_canonical_sequences_match_reviewed_entry_lengths():
    assert len(research_msa.get_sequence("adk-bacterial", "P69441")) == 214
    assert len(research_msa.get_sequence("ak1-mammals", "P00568")) == 194
    with pytest.raises(ValueError):
        research_msa.get_sequence("ak1-mammals", "P69441")
