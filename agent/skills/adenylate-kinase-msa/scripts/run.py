"""Compute a fixed, local AK1 demonstration without user-supplied inputs."""
import json
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


DATASET = Path(__file__).resolve().parents[1] / "references" / "ak1.fasta"
QUERY = "P00568"
SPECIES = {"P00568": "Homo sapiens", "Q9R0Y5": "Mus musculus", "P39069": "Rattus norvegicus"}


def run(mmseqs="/usr/bin/mmseqs"):
    records = {}
    for record in DATASET.read_text(encoding="ascii").strip().split(">")[1:]:
        accession, *lines = record.strip().splitlines()
        records[accession] = "".join(lines)
    if records.keys() != SPECIES.keys() or not all(
        re.fullmatch("[ACDEFGHIKLMNPQRSTVWY]{190,220}", sequence)
        for sequence in records.values()
    ):
        raise ValueError("Invalid AK1 dataset")

    with TemporaryDirectory(prefix="ak1-msa-") as workspace:
        root = Path(workspace)
        (root / "query.fa").write_text(f">{QUERY}\n{records[QUERY]}\n", encoding="ascii")
        (root / "references.fa").write_text("".join(
            f">{key}\n{sequence}\n" for key, sequence in records.items() if key != QUERY
        ), encoding="ascii")
        workflow = (
            ("createdb", "query.fa", "query"),
            ("createdb", "references.fa", "reference"),
            ("search", "query", "reference", "hits", "tmp", "-a", "--threads", "1"),
            ("result2msa", "query", "reference", "hits", "msa.sto",
             "--msa-format-mode", "4", "--filter-msa", "0", "--threads", "1"),
        )
        for args in workflow:
            subprocess.run(
                [mmseqs, *args], cwd=root, check=True, timeout=30,
                env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        rows = {}
        for line in (root / "msa.sto").read_text(encoding="ascii").splitlines():
            if line and not line.startswith(("#", "//")):
                accession, alignment = line.split()
                rows[accession] = rows.get(accession, "") + alignment

    widths = {len(alignment) for alignment in rows.values()}
    if rows.keys() != SPECIES.keys() or len(widths) != 1 or not all(
        re.fullmatch("[ACDEFGHIKLMNPQRSTVWY.\\-]+", alignment) for alignment in rows.values()
    ):
        raise ValueError("Incomplete AK1 alignment")
    return {
        "kind": "mammalian_ak1_msa",
        "method": "MMseqs2",
        "query": QUERY,
        "aligned_sequences": len(rows),
        "alignment_columns": widths.pop(),
        "entries": [
            {
                "accession": accession, "organism": organism,
                "gaps": rows[accession].count("-") + rows[accession].count("."),
                "source": f"https://www.uniprot.org/uniprotkb/{accession}/entry",
            }
            for accession, organism in SPECIES.items()
        ],
    }


if __name__ == "__main__":
    if len(sys.argv) != 1:
        sys.exit("This skill does not take arguments.")
    try:
        print(json.dumps(run()))
    except (OSError, ValueError, subprocess.SubprocessError):
        sys.exit("The AK1 example could not be aligned.")
