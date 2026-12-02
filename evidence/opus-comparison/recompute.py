import hashlib
import json
import sys
from collections import Counter
from pathlib import Path
from statistics import mean, median

BUILD = "86cb38d56951532b688ea03d395c8833448fc742"
KEYS = ("locked_substantive", "excluding_searches", "instructions", "state_changing")
CASES = {f"D{i:02}" for i in range(1, 7)}
SOURCES = ("final/J1.json", "final/J2.json", "final/packets.json", "sealed/final-key.json",
           "sensitivity.json", "states-harness/L2-calls.json", "results.json")

def read(path):
    return json.loads(path.read_text(encoding="utf-8"))

def projection(root):
    ratings = [read(root / name) for name in SOURCES[:2]]
    packets, key, effort, calls, results = [read(root / name) for name in SOURCES[2:]]
    outcomes = {}
    for packet in packets:
        case = packet["task"]
        for blind, outcome in packet["outcomes"].items():
            if case in {"D05", "D06"}:
                selfie = case == "D05"
                category = "Selfie" if selfie else "Exercise"
                tags = {"mirror selfie", "today's selfie"} if selfie else {"kuaishou sports", "football"}
                removed = {x["item_id"]: x for x in outcome["made_ineligible_items"]}
                if (len(removed) != len(outcome["made_ineligible_items"])
                    or outcome["eligible_before"] - outcome["eligible_after"] != len(removed)
                    or outcome["made_eligible_again_items"]):
                    raise ValueError("Eligibility changes cannot be reconciled")
                anchors = {i for i, x in removed.items() if category in x["categories"]}
                extras = set(removed) - anchors
                tagged = {i for i in extras if tags & {
                    t.strip().casefold().replace("’", "'") for t in removed[i]["tags"]}}
                scoring = dict(core_removals=len(anchors), allowed_tag_removals=len(tagged),
                               other_removals=len(extras - tagged))
                if selfie:
                    wanted = [x["item_id"] for x in packet["start_ranking_1_to_30"][:10]
                              if x["item_id"] != 2894 and x["item_id"] not in removed]
                    top = [x["item_id"] for x in outcome["ranking_after_1_to_30"][:11]]
                    scoring.update(first_position=top[0] == 2894,
                                   retained_order=[i for i in top if i in wanted] == wanted)
                else:
                    scoring["basketball_removals"] = sum(
                        "Basketball" in removed[i]["categories"] for i in anchors)
            else:
                scoring = {"ratings": [[r[case][blind]["fulfilment"], r[case][blind]["unwanted"]]
                                       for r in ratings]}
            outcomes[case, key[case][blind]["operator"]] = scoring
    rows = []
    for r in sorted(effort["rows"], key=lambda r: (r["case"], r["operator"])):
        case, run = r["case"], r["operator"]
        rows.append(dict(case=case, run=run, **{k: r[k] for k in KEYS}, **outcomes[case, run]))
    return dict(measured_build=BUILD, rows=rows, run_windows_s=effort["run_windows_s"],
                model_call_latency_s=[c["latency_s"] for c in calls["calls"]],
                proposal_elapsed_s=[r["model"]["model_elapsed_s"] for r in results["rows"] if r["model"]],
                input_sha256={name: hashlib.sha256((root / name).read_bytes()).hexdigest()
                              for name in SOURCES})

def meets(row):
    case = row["case"]
    if case in {"D05", "D06"}:
        if row["other_removals"]:
            return False
        if case == "D05":
            return row["core_removals"] == 71 and row["first_position"] and row["retained_order"]
        return row["core_removals"] == 112 and row["basketball_removals"] == 59
    return mean(r[0] for r in row["ratings"]) == 2 and mean(r[1] for r in row["ratings"]) <= .5

def summarize(receipt):
    rows = receipt["rows"]
    runs = {"L1", "L2", "M1", "M2"}
    if Counter((r["case"], r["run"]) for r in rows) != Counter(
            (c, s) for c in CASES for s in runs):
        raise ValueError("Expected one row for each case and run")
    by_route = {r: [row for row in rows if row["run"].startswith(r)] for r in "LM"}
    return dict(
        outcomes_met={r: sum(map(meets, seq)) for r, seq in by_route.items()},
        outcomes_each=12,
        lower_language_median={k: sum(
            median(row[k] for row in by_route["L"] if row["case"] == c)
            < median(row[k] for row in by_route["M"] if row["case"] == c) for c in CASES)
            for k in KEYS},
        actions={r: {k: sum(row[k] for row in seq) for k in KEYS} for r, seq in by_route.items()},
        run_windows_s={r: round(sum(s for k, s in receipt["run_windows_s"].items()
                                     if k.startswith(r)), 1) for r in "LM"},
        model_calls=len(receipt["model_call_latency_s"]),
        provider_latency_s=round(sum(receipt["model_call_latency_s"]), 1),
        proposal_elapsed_s=round(sum(receipt["proposal_elapsed_s"]), 1),
    )

def main():
    receipt = read(Path(__file__).with_name("receipt.json"))
    if len(sys.argv) > 1 and projection(Path(sys.argv[1])) != receipt:
        raise SystemExit("Saved input hashes or recomputed receipt differ")
    print(json.dumps(summarize(receipt), indent=2))

if __name__ == "__main__":
    main()
