"""Read approved public structures and publish only their Cα traces."""
import gzip
import json
import sys
from functools import lru_cache
from pathlib import Path


ACCESSIONS = ("4AKE", "1AKE", "6B3R")
_PIEZO = Path("/etc/pi-bridge/structures/6B3R.cif.gz")


@lru_cache(maxsize=len(ACCESSIONS))
def trace(accession):
    if accession not in ACCESSIONS:
        raise ValueError("Unsupported public structure")
    if accession != "6B3R":
        return json.loads(Path(__file__).with_name("public-structures.json").read_text())[accession]

    from Bio.PDB import FastMMCIFParser

    with gzip.open(_PIEZO, "rt", encoding="utf-8") as source:
        structure = FastMMCIFParser(QUIET=True).get_structure(accession, source)
    labels, points = [], []
    for residue in structure[0]["A"]:
        kind, number, insertion = residue.id
        if kind != " " or "CA" not in residue:
            continue
        labels.append(f"A:{number}{insertion.strip()}")
        points.append([round(float(axis), 3) for axis in residue["CA"].coord])
    if not 2 <= len(points) <= 2500:
        raise ValueError("Invalid public structure")
    return {"residues": labels, "reference": points}


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Expected one approved PDB accession")
    accession = sys.argv[1]
    try:
        count = len(trace(accession)["reference"])
    except (OSError, LookupError, ValueError):
        sys.exit("Public structure unavailable")
    print(json.dumps({"pdb_id": accession, "chain": "A", "resolved_ca_atoms": count,
                      "source": f"https://www.rcsb.org/structure/{accession}"}))
