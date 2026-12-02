"""Run every offline check and write one summary. No model call, no network.

    python scripts/run_all_tests.py

1. Python tests (pytest tests/)                     2. Front-end tests (node --test web/tests/*.test.mjs)
3. Front-end build (npm run build) and the tracked web/dist matches the fresh build
4. Frozen study and app inputs by SHA-256 (scripts/verify_frozen.py)
Writes runs/all-tests-<UTC>/summary.json. Exit code 0 only if every step passed; a skipped test is listed by name.
"""
from __future__ import annotations

import datetime
import glob
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(name, cmd, cwd=ROOT):
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", shell=isinstance(cmd, str))
    return {"step": name, "command": cmd if isinstance(cmd, str) else " ".join(cmd), "exit": p.returncode,
            "tail": (p.stdout + p.stderr)[-3000:]}


def main():
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = ROOT / "runs" / f"all-tests-{stamp}"
    out.mkdir(parents=True, exist_ok=True)
    steps = [run("python tests", [sys.executable, "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider", "tests"])]
    node = shutil.which("node")
    npm = shutil.which("npm") or shutil.which("npm.cmd")
    tests = sorted(glob.glob(str(ROOT / "web/tests/*.test.mjs")))
    steps.append(run("front-end tests", [node, "--test", *tests]) if node else {"step": "front-end tests", "exit": 1, "tail": "node not found"})
    if npm:
        b = run("front-end build", f'"{npm}" run build', cwd=ROOT / "web")
        # The fresh build must equal the COMMITTED web/dist (not merely what is on disk).
        diff = subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain", "--", "web/dist"], capture_output=True, text=True)
        b["dist_matches_tracked"] = diff.returncode == 0 and diff.stdout.strip() == ""
        if not b["dist_matches_tracked"]:
            b["exit"] = b["exit"] or 1
            b["tail"] += ("\nThe fresh build differs from the committed web/dist (or git is unavailable): " + diff.stdout.strip()[:500])
        steps.append(b)
    else:
        steps.append({"step": "front-end build", "exit": 1, "tail": "npm not found"})
    steps.append(run("frozen study and inputs", [sys.executable, "scripts/verify_frozen.py"]))
    skipped = [l for s in steps[:1] for l in s["tail"].splitlines() if l.startswith("SKIPPED")]
    summary = {"utc": stamp, "passed": all(s["exit"] == 0 for s in steps), "skipped_tests": skipped,
               "steps": [{k: v for k, v in s.items()} for s in steps]}
    (out / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    for s in steps:
        print(f"{'PASS' if s['exit'] == 0 else 'FAIL'}  {s['step']}")
    for l in skipped:
        print("      " + l)
    print(f"Summary: {out / 'summary.json'}")
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
