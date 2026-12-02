"""Check the frozen study files and the app inputs by SHA-256. Reads files only; runs nothing.

    python scripts/verify_frozen.py

* study/FROZEN-SHA256.txt lists every file under study/ (Experiment 1 summary, Experiment 2 and 3 evidence and
  protocols). Each file must exist with that hash, and no other file may be under study/.
* Exception: the files named in study/REDACTIONS.json are published as redacted copies (a personal or machine detail
  replaced by a placeholder). Such a file passes only if its manifest entry gives the frozen hash as the original hash
  and the file matches the entry's public hash; it is counted separately as "redacted". The originals are kept
  privately by the author.
* The Experiment 1 summary must hold the reported means: boost TCP@10 11.615% (A) vs 79.222% (C), mute TCER@10
  6.112% vs 0, boost NDCG@10 0.03012 vs 0.01637.
* The app inputs (data/, results/models/) are checked against the hashes of scripts/fetch_assets.py when present.
Exit code 0 only when everything matches.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def check(root=ROOT):
    problems, checked = [], 0
    manifest = root / "study" / "FROZEN-SHA256.txt"
    listed = {}
    for line in manifest.read_text(encoding="utf-8").splitlines():
        if line.strip():
            h, path = line.split("  ", 1)
            listed[path] = h
    redactions_file = root / "study" / "REDACTIONS.json"
    redactions = json.loads(redactions_file.read_text(encoding="utf-8"))["files"] if redactions_file.is_file() else {}
    for path in redactions:
        if path not in listed:
            problems.append(f"redaction entry for a file not in the frozen list: {path}")
    redacted = 0
    for path, h in listed.items():
        p = root / path
        if not p.is_file():
            problems.append(f"missing: {path}")
        elif path in redactions:
            r = redactions[path]
            if r["original_sha256"] != h:
                problems.append(f"redaction entry does not name the frozen hash: {path}")
            elif sha(p) != r["public_sha256"]:
                problems.append(f"hash differs from the redacted copy: {path}")
            else:
                redacted += 1
        elif sha(p) != h:
            problems.append(f"hash differs: {path}")
        checked += 1
    extra = sorted(p.relative_to(root).as_posix() for p in (root / "study").rglob("*")
                   if p.is_file() and p.name not in ("FROZEN-SHA256.txt", "REDACTIONS.json")
                   and p.relative_to(root).as_posix() not in listed)
    problems += [f"not listed: {e}" for e in extra]
    e1 = json.loads((root / "study/e1/combined-summary.json").read_text(encoding="utf-8"))["descriptive"]
    want = {("A", "boost", "target_proportion"): 0.11615, ("C", "boost", "target_proportion"): 0.79222,
            ("A", "mute", "target_proportion"): 0.06112, ("C", "mute", "target_proportion"): 0.0,
            ("A", "boost", "ndcg_at_k"): 0.03012, ("C", "boost", "ndcg_at_k"): 0.01637}
    for (cond, op, metric), v in want.items():
        got = e1[cond][op][metric]
        if abs(got - v) > 5e-6:
            problems.append(f"E1 {cond} {op} {metric}: {got} (reported {v})")
    inputs = {}
    try:
        from scripts.fetch_assets import ENGLISH_FILES, FILES
        inputs = {**FILES, **ENGLISH_FILES}
    except ImportError:
        problems.append("scripts/fetch_assets.py could not be read")
    present = 0
    for path, h in inputs.items():
        p = root / path
        if p.is_file():
            present += 1
            if sha(p) != h:
                problems.append(f"input hash differs: {path}")
    return {"study_files": checked, "redacted": redacted, "inputs_present": present, "inputs_listed": len(inputs), "problems": problems}


if __name__ == "__main__":
    r = check()
    print(json.dumps(r, indent=1))
    sys.exit(1 if r["problems"] else 0)
