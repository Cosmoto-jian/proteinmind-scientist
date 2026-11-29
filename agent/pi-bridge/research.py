"""The workspace's curated sequence and geometry workflows."""
import re

from research_msa import DATASETS, get_sequence, run_alignment


STRUCTURES = {
    f"{pdb}:A": {"id": f"{pdb}:A", "label": f"{pdb} · A", "dataset": dataset, "accession": accession}
    for dataset, accession, pdbs in (
        ("adk-bacterial", "P69441", ("4AKE", "1AKE", "1ANK")),
        ("ak1-mammals", "P00568", ("1Z83", "7X7S")),
        ("piezo1-mammals", "E2JF22", ("6B3R", "7WLU")),
    )
    for pdb in pdbs
}
# The archive's 7X7S model 1 uses residues 6–199 for canonical P00568 positions 1–194.
_AUTHOR_OFFSETS = {"7X7S:A": 5}
_DATASET_LABELS = {
    label.lower(): key
    for key, dataset in DATASETS.items()
    for label in (key, dataset["label"], dataset["label_zh"])
}
_DATASET_LABELS.update({"哺乳动物 ak1": "ak1-mammals", "mammalian ak1": "ak1-mammals", "细菌 adk": "adk-bacterial",
                        "piezo1": "piezo1-mammals"})
_POLITE = r"(?:(?:please|请(?:帮我)?|帮我)\s*)?"
_STRUCTURE = r"[0-9][A-Z0-9]{3}(?::[A-Z])?"
_MSA_TARGET = rf"(?:{_STRUCTURE}|Piezo1)"
_PAIR_TEXT = re.compile(
    _POLITE + r"(?:(?:用|使用|use)\s*PPB\s*(?:to\s+)?)?"
    r"(?:比较|对比|配对|叠合|compare|pair|superpose)\s*"
    rf"({_STRUCTURE})\s*(?:和|与|及|、|and|with|vs\.?|/|,|，)\s*({_STRUCTURE})[.!。！]?", re.I | re.ASCII,
)
_MSA_TEXT = re.compile(
    _POLITE + r"(?:(?:用|使用|use|run)\s*)?(MMseqs2|HMMER)\s*(?:to\s+)?(?:比对|对齐|align|on)\s*"
    r"(?:the\s+)?(" + "|".join(map(re.escape, _DATASET_LABELS)) + r")"
    r"(?:(?:\s*[,，]\s*|\s+)(?:参考(?:序列)?|reference|with reference)\s*[:：]?\s*([A-Z0-9]{6,10}))?[.!。！]?",
    re.I | re.ASCII,
)
_PDB_MSA_TEXT = re.compile(
    _POLITE + rf"(?:分析(?:一下)?\s*({_MSA_TARGET})\s*的\s*MSA"
    rf"|run\s+MSA\s+for\s+({_MSA_TARGET}))[.!。！]?", re.I | re.ASCII,
)


def catalog():
    return {"datasets": list(DATASETS.values()), "structures": list(STRUCTURES.values())}


def parse(message):
    fields = message.split()
    normalized = " ".join(fields)
    if pair := _PAIR_TEXT.fullmatch(normalized):
        fields = ["/pair", *(item if ":" in item else item + ":A" for item in pair.groups())]
    elif pdb_msa := _PDB_MSA_TEXT.fullmatch(normalized):
        chinese, english = pdb_msa.groups()
        pdb = (chinese or english).upper()
        if pdb == "PIEZO1":
            pdb = "6B3R"
        structure = STRUCTURES.get(pdb if ":" in pdb else pdb + ":A")
        if structure is None:
            return None
        fields = ["/msa", structure["dataset"], "mmseqs2", structure["accession"]]
    elif msa := _MSA_TEXT.fullmatch(normalized):
        method, label, reference = msa.groups()
        method = method.lower()
        key = _DATASET_LABELS[label.lower()]
        dataset = DATASETS[key]
        if method == "hmmer":
            if reference:
                raise ValueError("HMMER mode uses the dataset profile")
            choice = dataset["profile"]
        else:
            choice = reference.upper() if reference else dataset["entries"][0]["accession"]
        fields = ["/msa", key, method, choice]
    if not fields:
        return None
    command = fields[0].lower()
    if command == "/msa":
        if len(fields) == 4:
            _, dataset, method, choice = fields
            entry = DATASETS.get(dataset)
            if entry and (method == "hmmer" and choice == entry["profile"] or
                          method == "mmseqs2" and any(row["accession"] == choice for row in entry["entries"])):
                return "research_msa", (dataset, method, choice)
        raise ValueError("Unknown dataset, method or selection")
    if command == "/pair":
        if len(fields) in (3, 4):
            left, right = (field.upper() for field in fields[1:3])
            if (left in STRUCTURES and right in STRUCTURES and left != right
                    and STRUCTURES[left]["dataset"] == STRUCTURES[right]["dataset"]):
                return "research_pair", (left, right, fields[3] if len(fields) == 4 else None)
        raise ValueError("Unknown or incompatible structure pair")
    return None


def position_columns(alignment, structure):
    if alignment["dataset"] != structure["dataset"]:
        raise ValueError("MSA belongs to a different sequence dataset")
    accession = structure["accession"]
    canonical = get_sequence(structure["dataset"], accession)
    row = next((item["alignment"] for item in alignment["rows"] if item["accession"] == accession), "")
    residues = row.replace("-", "").replace(".", "").upper()
    start = canonical.find(residues)
    if not residues or start < 0 or canonical.find(residues, start + 1) >= 0:
        raise ValueError("MSA row does not map unambiguously to the public accession")
    offset = _AUTHOR_OFFSETS.get(structure["id"], 0)
    columns = {}
    for index, letter in enumerate(row):
        if letter not in "-.":
            start += 1
            columns[index] = f"A:{start + offset}"
    return columns


def pair_columns(alignment, structures):
    a, b = (position_columns(alignment, STRUCTURES[item]) for item in structures)
    if len(a.keys() & b.keys()) < 3:
        raise ValueError("Too few shared MSA columns")
    return a, b


def pair_result(left, right, native, alignment, columns):
    if native["inputs"] != [left, right]:
        raise ValueError("PPB returned a different pair")
    reference, mobile = native["reference"], native["mobile"]
    a, b = columns
    pairs = [(label, b[column]) for column, label in a.items()
             if label in reference and column in b and b[column] in mobile]
    if not 3 <= len(pairs) <= DATASETS[alignment["dataset"]].get("max_pair_residues", 300):
        raise ValueError("Unexpected matched Cα coordinates")

    from Bio.SVDSuperimposer import SVDSuperimposer
    import numpy as np

    fixed = np.asarray([reference[a] for a, _ in pairs], dtype=float)
    moving = np.asarray([mobile[b] for _, b in pairs], dtype=float)
    fit = SVDSuperimposer()
    fit.set(fixed, moving)
    fit.run()
    placed, rmsd = fit.get_transformed(), fit.get_rms()
    return {
        "kind": "research_pair", "status": "complete", "inputs": [left, right],
        "ppb_job": native["job_id"], "matched_residues": len(pairs), "rmsd_angstrom": round(float(rmsd), 3),
        "alignment_id": alignment["id"], "match_source": "msa",
        "correspondence": [{"reference": a, "mobile": b} for a, b in pairs],
        "trace": {"residues": [a for a, _ in pairs], "reference": fixed.round(3).tolist(),
                  "mobile": placed.round(3).tolist()},
    }
