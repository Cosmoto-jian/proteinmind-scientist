"""Multiple-sequence alignment of approved, versioned public datasets."""

import re
import subprocess
import time
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory


_DATA = Path(__file__).with_name("research_data")
_MMSEQS = "/usr/bin/mmseqs"
_HMMBUILD = "/usr/bin/hmmbuild"
_HMMALIGN = "/usr/bin/hmmalign"
_ALIGNED = re.compile(r"[-.ACDEFGHIKLMNPQRSTVWY]+", re.ASCII | re.IGNORECASE)


def _entry(accession, label, label_zh):
    return {
        "accession": accession,
        "label": label,
        "label_zh": label_zh,
        "source": f"https://www.uniprot.org/uniprotkb/{accession}/entry",
    }


DATASETS = {
    "ak1-mammals": {
        "id": "ak1-mammals",
        "label": "Mammalian adenylate kinase 1",
        "label_zh": "哺乳动物腺苷酸激酶 1",
        "profile": "ak1-mammals-v1",
        "entries": [
            _entry("P00568", "Human", "人"),
            _entry("Q9R0Y5", "Mouse", "小鼠"),
            _entry("P39069", "Rat", "大鼠"),
        ],
    },
    "adk-bacterial": {
        "id": "adk-bacterial",
        "label": "Bacterial adenylate kinase",
        "label_zh": "细菌腺苷酸激酶",
        "profile": "adk-bacterial-v1",
        "entries": [
            _entry("P69441", "E. coli K-12", "大肠杆菌 K-12"),
            _entry("P16304", "Bacillus subtilis 168", "枯草芽孢杆菌 168"),
            _entry("P27142", "Geobacillus stearothermophilus", "嗜热脂肪地芽孢杆菌"),
        ],
    },
    "piezo1-mammals": {
        "id": "piezo1-mammals",
        "label": "Mammalian Piezo1",
        "label_zh": "哺乳动物 Piezo1",
        "profile": "piezo1-mammals-v1",
        "max_columns": 4096,
        "max_pair_residues": 1500,
        "entries": [
            _entry("E2JF22", "Mouse", "小鼠"),
            _entry("Q0KL00", "Rat", "大鼠"),
            _entry("Q92508", "Human", "人"),
        ],
    },
}


def _stockholm(path, expected, max_columns=512):
    lines = path.read_text(encoding="ascii").strip().splitlines()
    if not lines or lines[0] != "# STOCKHOLM 1.0" or lines[-1] != "//":
        raise ValueError("Invalid Stockholm alignment")
    rows = {}
    for line in lines[1:-1]:
        if not line.strip() or line.startswith("#"):
            continue
        accession, alignment = line.split()
        if accession not in expected or not _ALIGNED.fullmatch(alignment):
            raise ValueError("Invalid Stockholm alignment")
        rows[accession] = rows.get(accession, "") + alignment
    widths = {len(alignment) for alignment in rows.values()}
    if rows.keys() != expected or len(widths) != 1 or not 2 <= next(iter(widths)) <= max_columns:
        raise ValueError("Incomplete Stockholm alignment")
    return rows


def _a3m(path, expected, reference_columns):
    """Expand MMseqs2 insertion slots to columns while keeping A3M letter case."""
    rows = {}
    accession = None
    # MMseqs2 A3M records end in a database NUL separator.
    for line in path.read_text(encoding="ascii").removesuffix("\0").strip().splitlines():
        if not line:
            continue
        if line.startswith(">"):
            fields = line[1:].split()
            if not fields or fields[0] not in expected or fields[0] in rows:
                raise ValueError("Invalid A3M alignment")
            accession = fields[0]
            rows[accession] = ""
        elif accession is not None and _ALIGNED.fullmatch(line):
            rows[accession] += line
        else:
            raise ValueError("Invalid A3M alignment")
    if rows.keys() != expected:
        raise ValueError("Incomplete A3M alignment")
    parts = {accession: re.split(r"([A-Z-])", row) for accession, row in rows.items()}
    if any(len(row) != 2 * reference_columns + 1 for row in parts.values()):
        raise ValueError("Invalid A3M match columns")
    widths = [max(len(row[index]) for row in parts.values()) for index in range(len(next(iter(parts.values()))))]
    return {accession: "".join(value.ljust(width, ".") for value, width in zip(row, widths))
            for accession, row in parts.items()}


@lru_cache(maxsize=len(DATASETS))
def _dataset_sequences(dataset_id):
    dataset = DATASETS.get(dataset_id)
    if dataset is None:
        raise ValueError("Unknown sequence set")
    accessions = {entry["accession"] for entry in dataset["entries"]}
    seed = _DATA / f"{dataset['profile']}.sto"
    rows = _stockholm(seed, accessions, dataset.get("max_columns", 512))
    return {accession: row.replace("-", "").replace(".", "").upper() for accession, row in rows.items()}


def get_sequence(dataset_id, accession):
    sequence = _dataset_sequences(dataset_id).get(accession)
    if sequence is None:
        raise ValueError("Sequence is outside the approved set")
    return sequence


def _write_fasta(path, sequences):
    path.write_text("".join(f">{accession}\n{sequence}\n" for accession, sequence in sequences.items()),
                    encoding="ascii")


def run_alignment(dataset_id, method, selection):
    """Return a bounded alignment of one approved set using the selected mode."""
    dataset = DATASETS.get(dataset_id)
    if dataset is None:
        raise ValueError("Unknown sequence set")
    accessions = {entry["accession"] for entry in dataset["entries"]}
    max_columns = dataset.get("max_columns", 512)
    if not ((method == "mmseqs2" and selection in accessions) or
            (method == "hmmer" and selection == dataset["profile"])):
        raise ValueError("Unknown alignment method or selection")

    try:
        sequences = _dataset_sequences(dataset_id)
        with TemporaryDirectory(prefix="proteinmind-msa-") as directory:
            work = Path(directory)
            if method == "mmseqs2":
                _write_fasta(work / "query.fa", {selection: sequences[selection]})
                _write_fasta(work / "target.fa", {key: value for key, value in sequences.items()
                                                 if key != selection})
                commands = (
                    (_MMSEQS, "createdb", "query.fa", "query"),
                    (_MMSEQS, "createdb", "target.fa", "target"),
                    (_MMSEQS, "search", "query", "target", "hits", "tmp", "-a", "--threads", "1"),
                    (_MMSEQS, "result2msa", "query", "target", "hits", "result.a3m", "--msa-format-mode",
                     "5", "--filter-msa", "0", "--threads", "1"),
                )
            else:
                _write_fasta(work / "input.fa", sequences)
                seed = str(_DATA / f"{dataset['profile']}.sto")
                commands = (
                    (_HMMBUILD, "--amino", "--cpu", "1", "profile.hmm", seed),
                    (_HMMALIGN, "-o", "result.sto", "profile.hmm", "input.fa"),
                )
            deadline = time.monotonic() + 25
            for argv in commands:
                subprocess.run(argv, cwd=work, check=True, timeout=max(0.1, deadline - time.monotonic()),
                               env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if method == "mmseqs2":
                rows = _a3m(work / "result.a3m", accessions, len(sequences[selection]))
            else:
                rows = _stockholm(work / "result.sto", accessions, max_columns)
            if not 2 <= len(next(iter(rows.values()))) <= max_columns:
                raise ValueError("Alignment width exceeds the approved set's limit")
            if any(not (ungapped := row.replace("-", "").replace(".", "").upper()) or
                   ungapped not in sequences[accession] for accession, row in rows.items()):
                raise ValueError("Alignment row does not match its approved sequence")
    except (OSError, ValueError, subprocess.SubprocessError):
        raise RuntimeError("The selected alignment could not be completed") from None

    return {
        "kind": "research_msa",
        "dataset": dataset_id,
        "method": method,
        "selection": selection,
        "alignment_columns": len(next(iter(rows.values()))),
        "aligned_sequences": len(rows),
        "rows": [{**entry, "alignment": rows[entry["accession"]]} for entry in dataset["entries"]],
    }
