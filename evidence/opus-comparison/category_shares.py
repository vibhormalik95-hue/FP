"""Count category shares in the locked manual/Opus comparison.
If given the original run directory, also reconstruct the masks from the original ranked lists.
"""
import hashlib
import json
import sys
from pathlib import Path
from statistics import mean

HERE = Path(__file__).resolve().parent
RUNS = ("L1", "L2", "M1", "M2")
TARGETS = (
    ("D01", "TCP", ("Looks/attractiveness",)),
    ("D02", "TCP", ("Looks/attractiveness",)),
    ("D03", "TCP", ("Pets",)),
    ("D03", "Retention", ("Travel / Tourism",)),
    ("D03", "TCER", ("Social incident",)),
    ("D04", "TCP", ("Pets", "Cute kids aged 4 to 12")),
    ("D04", "TCER", ("0 to 3 years cute baby",)),
    ("D05", "TCER", ("Selfie",)),
    ("D06", "TCER", ("Exercise",)),
    ("D06", "TCER", ("Basketball",)),
)
SOURCES = ("final/packets.json", "sealed/final-key.json")
def source(root):
    packets, run_key = (json.loads((root / f).read_text(encoding="utf-8")) for f in SOURCES)
    packets = {packet["task"]: packet for packet in packets}
    rows = []
    for case, metric, groups in TARGETS:
        packet = packets[case]
        def mask(items):
            assert len(items) >= 20
            return "".join("1" if set(groups).intersection(item["categories"]) else "0" for item in items[:20])
        runs = {"start": mask(packet["start_ranking_1_to_30"])}
        for blind, outcome in packet["outcomes"].items():
            run = run_key[case][blind]["operator"]
            runs[run] = mask(outcome["ranking_after_1_to_30"])
        assert set(runs) == {"start", *RUNS}
        rows.append({"task": case, "metric": metric, "target": list(groups), "membership": runs})
    return {"input_sha256": {f:hashlib.sha256((root/f).read_bytes()).hexdigest() for f in SOURCES}, "rows": rows}

def summarize(receipt):
    expected = [(t,m,list(g)) for t,m,g in TARGETS]
    assert [(r["task"],r["metric"],r["target"]) for r in receipt["rows"]] == expected
    result = []
    for r in receipt["rows"]:
        masks = r["membership"]
        assert set(masks) == {"start", *RUNS}
        assert all(len(mask)==20 and set(mask)<=set("01") for mask in masks.values())
        row = {k:r[k] for k in ("task","metric","target")}
        for n in (10,20):
            count = {run:mask[:n].count("1") for run,mask in masks.items()}
            row[f"top{n}"] = {"start":count["start"],"language_mean":mean(count[s] for s in RUNS[:2]),
                              "manual_mean":mean(count[s] for s in RUNS[2:])}
        result.append(row)
    return result

if __name__ == "__main__":
    file = HERE / "category-membership.json"
    if len(sys.argv)==3 and sys.argv[1]=="--write":
        if file.exists():
            raise SystemExit("Refusing to overwrite the receipt")
        file.write_text(json.dumps(source(Path(sys.argv[2])), indent=2)+"\n", encoding="utf-8")
    saved = json.loads(file.read_text(encoding="utf-8"))
    if len(sys.argv)==2 and source(Path(sys.argv[1])) != saved:
        raise SystemExit("Source hashes or masks do not match")
    for r in summarize(saved):
        print(r["task"], r["metric"], " + ".join(r["target"]), r["top10"], r["top20"])
