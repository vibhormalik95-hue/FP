"""Manual vs model on the same tasks: same starting feed, catalogue, ranker and change set.

Warning: paid model calls (one or more per task). --max-calls N stops the script before call N+1 (default 30 for OpenAI or Anthropic API, with a notice); the results written so far are kept. --only runs named tasks.

    python scripts/compare_manual_llm.py --provider claude-cli --model claude-opus-5-5 --effort medium --only T01

For each task (fixed below, written before any run; not tuned on results) the script builds the manual reference
draft (the changes a person makes by hand) and the model draft (one request), on a fresh state for the same user,
and records: the changes of each, whether they are equivalent, the top ten and the Experiment 1 metrics of both,
manual steps (each change added by hand, plus Apply) and model steps (one request, plus the corrections needed to
reach the reference, plus Apply). Corrections are counted change by change (edit, remove, add), separately from steps.
Contextual-value tasks have no single right value: the model's value is recorded, not scored as equivalent.
The memory part applies one corrected proposal and then compares fresh and learned memory on held-out requests.
Output: evidence/manual-vs-llm/<UTC>/ (tasks.json, summary.json read by the Results tab).
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
import time
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.run_app import receipt_revision as revision

C = lambda v: {"kind": "category", "value": v}
I = lambda v: {"kind": "item", "value": v}
TASKS = [
    {"id": "T01", "kind": "simple", "user": 5340, "request": "Hide the cosplay videos.",
     "manual": [{"op": "hide", "target": C("Cosplay")}]},
    {"id": "T02", "kind": "explicit value", "user": 14, "request": "Show more health videos by exactly 0.12345.",
     "manual": [{"op": "adjust", "target": C("Health"), "value": "0.12345"}]},
    {"id": "T03", "kind": "compound", "user": 5340, "request": "Pets up by 0.3, livelihood news down by 0.2, and hide football.",
     "manual": [{"op": "adjust", "target": C("Pets"), "value": "0.3"}, {"op": "adjust", "target": C("Livelihood news"), "value": "-0.2"},
                {"op": "hide", "target": C("Football")}]},
    {"id": "T04", "kind": "exception", "user": 5340, "request": "Hide social incident news, except item 1116.",
     "manual": [{"op": "hide", "target": C("Social incident"), "except": [I(1116)]}]},
    {"id": "T05", "kind": "placement", "user": 14, "request": "Put item 918 at #1 and item 7383 at #3.",
     "manual": [{"op": "place", "item_id": 918, "position": 1}, {"op": "place", "item_id": 7383, "position": 3}]},
    {"id": "T06", "kind": "count", "user": 14, "request": "I want at least 3 food tutorial videos in my top 10.",
     "manual": [{"op": "count", "target": C("Food tutorial"), "within": 10, "min": 3}]},
    {"id": "T07", "kind": "contextual value", "user": 5340, "request": "A tiny bit more travel videos, barely noticeable.",
     "manual": [{"op": "adjust", "target": C("Travel / Tourism"), "value": "0.05"}], "contextual": True},
    {"id": "T08", "kind": "exception", "user": 14, "request": "Only pet videos, but keep item 8958 too.",
     "manual": [{"op": "only", "targets": [C("Pets")], "except": [I(8958)]}]},
    {"id": "T09", "kind": "compound", "user": 5340, "request": "Thumbs down item 8958 with weight 0.5 and thumbs up item 918.",
     "manual": [{"op": "item", "item_id": 8958, "direction": "down", "weight": "0.5"}, {"op": "item", "item_id": 918, "direction": "up"}]},
    {"id": "T10", "kind": "contextual value", "user": 14, "request": "Way more football, it's basically all I watch.",
     "manual": [{"op": "adjust", "target": C("Football"), "value": "0.6"}], "contextual": True},
]
MEMORY = {"user": 129, "train": "More cooking videos.", "preferred": "0.60000",
          "held_out": ["Show me more baking videos.", "More street food please.", "I'd like more home cooking clips."],
          # Control: an unrelated request. A learned value should not carry over to it.
          "control": ["Show me more football."]}


def norm(c):
    c = {k: v for k, v in c.items() if k in ("op", "target", "targets", "except", "value", "item_id", "direction", "weight", "position", "within", "min", "max", "by", "label")}
    for k in ("targets", "except"):
        if k in c:
            c[k] = sorted(json.dumps(x, sort_keys=True) for x in c[k])
            if not c[k]:
                c.pop(k)
    return json.dumps(c, sort_keys=True)


def corrections(model, manual, contextual):
    m, r = [norm(c) for c in model], [norm(c) for c in manual]
    if contextual:   # values are judgement: compare without the value
        strip = lambda s: json.dumps({k: v for k, v in json.loads(s).items() if k != "value"}, sort_keys=True)
        m, r = [strip(x) for x in m], [strip(x) for x in r]
    extra = [x for x in m if x not in r]
    missing = [x for x in r if x not in m]
    edits = min(len(extra), len(missing))
    return {"edit": edits, "remove": len(extra) - edits, "add": len(missing) - edits, "total": max(len(extra), len(missing))}


def parse_args(argv=None):
    from scripts.run_app import default_cap
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--provider", required=True)
    ap.add_argument("--model")
    ap.add_argument("--effort", default="medium")
    ap.add_argument("--only", default="")
    ap.add_argument("--max-calls", type=int, default=None, help="no model call starts after this many (default 30 with OpenAI or Anthropic API)")
    args = ap.parse_args(argv)
    args.cap_notice = default_cap(args)
    return args


def cap_reached(ledger):
    return ledger.max_calls is not None and ledger.started() >= ledger.max_calls


def main(argv=None):
    args = parse_args(argv)
    if args.cap_notice:
        print(args.cap_notice, flush=True)
    from feedctrl import feed as F
    from feedctrl import feed_llm as L
    from feedctrl import results as R
    from feedctrl.app import load
    from feedctrl.llm_providers import Ledger, build_provider
    catalog, users, scorer, tests, prov, trained = load(ROOT / "data/processed.json", ROOT / "data/kuairec_text_en-v1.json", ROOT / "results/models/seed_42")
    llm = build_provider(args.provider, model=args.model, effort=args.effort, timeout=900)
    ledger = Ledger(max_calls=args.max_calls)
    stopped = None
    fresh = lambda: F.FeedStore(catalog, scorer=scorer, users=users, test_items=tests)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = ROOT / "evidence" / "manual-vs-llm" / stamp
    out.mkdir(parents=True, exist_ok=True)
    rows, records = [], []
    for t in [t for t in TASKS if not args.only or t["id"] in args.only.split(",")]:
        if cap_reached(ledger):
            stopped = f"stopped before task {t['id']}: the call cap ({ledger.max_calls}) was reached"
            print(stopped, flush=True)
            break
        rec = {**t}
        s = fresh()
        md = s.new_draft(t["user"], t["manual"], source="manual")
        rec["manual_changes"] = [c["text"] for c in md["changes"]]
        man_metrics = R.summarize(s, t["user"], [c for c in md["changes"] if c["op"] not in ("define", "add_item", "watch")])
        s2 = fresh()
        started = time.time()
        try:
            changes, info = L.propose(s2, llm, ledger, t["user"], t["request"])
            rec["model_status"] = info["status"]
            rec["model_message"] = info.get("message")
            if changes:
                d = s2.new_draft(t["user"], changes, source="model", request=t["request"])
                rec["model_changes"] = [c["text"] for c in d["changes"]]
                rec["assumptions"] = info["assumptions"]
                mod_metrics = R.summarize(s2, t["user"], [c for c in d["changes"] if c["op"] not in ("define", "add_item", "watch")])
                corr = corrections(d["changes"], md["changes"], t.get("contextual"))
                rec["equivalent_changes"] = corr["total"] == 0 and not t.get("contextual")
                rec["same_top10"] = d["after"]["items"] == md["after"]["items"]
                rec["same_full_ranking"] = s2.compute(t["user"], s2.user(t["user"]), [c for c in d["changes"]])["ranked_ids"] == \
                    s.compute(t["user"], s.user(t["user"]), [c for c in md["changes"]])["ranked_ids"]
            else:
                corr = {"edit": 0, "remove": 0, "add": len(t["manual"]), "total": len(t["manual"])}
                mod_metrics, rec["equivalent_changes"], rec["same_top10"] = None, False, False
        except F.FeedError as exc:
            rec["model_error"] = str(exc)
            corr = {"edit": 0, "remove": 0, "add": len(t["manual"]), "total": len(t["manual"])}
            mod_metrics, rec["equivalent_changes"], rec["same_top10"] = None, False, False
        rec["seconds"] = round(time.time() - started, 1)
        rec["corrections"] = corr
        rec["manual_steps"] = len(t["manual"]) + 1
        rec["model_steps"] = 1 + corr["total"] + 1
        rec["metrics"] = {"manual": man_metrics, "model": mod_metrics}
        records.append(rec)
        tcp = lambda m: next((l["value"] for l in (m or {}).get("labels", [])), None)
        rows.append([t["id"], t["kind"], t["request"], " | ".join(rec["manual_changes"]), " | ".join(rec.get("model_changes", [])) or rec.get("model_error") or rec.get("model_message"),
                     "n/a (judgement)" if t.get("contextual") else ("yes" if rec["equivalent_changes"] else "no"), "yes" if rec["same_top10"] else "no",
                     rec["manual_steps"], rec["model_steps"], corr["total"],
                     tcp(man_metrics), tcp(mod_metrics), (man_metrics or {}).get("ndcg10"), (mod_metrics or {}).get("ndcg10")])
        print(t["id"], rec.get("model_changes") or rec.get("model_error") or rec.get("model_message"), corr, flush=True)
        (out / "tasks.json").write_text(json.dumps(records, indent=1, default=str), encoding="utf-8")
    # memory: fresh vs learned on held-out requests
    mem = {"train": MEMORY["train"], "preferred": MEMORY["preferred"], "held_out": []}
    if (not args.only or "MEM" in args.only) and cap_reached(ledger):
        stopped = stopped or f"memory part skipped: the call cap ({ledger.max_calls}) was reached"
        print(stopped, flush=True)
    elif not args.only or "MEM" in args.only:
      try:
        s = fresh()
        changes, info = L.propose(s, llm, ledger, MEMORY["user"], MEMORY["train"])
        d = s.new_draft(MEMORY["user"], changes, source="model", request=MEMORY["train"])
        mem["train_proposed"] = [c["text"] for c in d["changes"]]
        for c in d["changes"]:
            if c["op"] == "adjust" and Decimal(c["value"]) > 0:
                d = s.edit_draft(MEMORY["user"], d["draft_id"], change_id=c["id"], values={"value": MEMORY["preferred"]})
        s.apply(MEMORY["user"], d["draft_id"])
        mem["memory_saved"] = s.state(MEMORY["user"])["memory"]
        for req in MEMORY["held_out"] + MEMORY["control"]:
            row = {"request": req, "control": req in MEMORY["control"]}
            for name, store in (("fresh", fresh()), ("learned", s)):
                ch, _ = L.propose(store, llm, ledger, MEMORY["user"], req)
                vals = [Decimal(c["value"]) for c in (ch or []) if c.get("op") == "adjust" and Decimal(str(c.get("value"))) > 0]
                row[name] = {"values": [str(v) for v in vals],
                             "targets": [f"{c['target']['kind']} {c['target']['value']}" for c in (ch or []) if c.get("op") == "adjust"],
                             "mean_abs_gap_to_preferred": float(sum(abs(v - Decimal(MEMORY["preferred"])) for v in vals) / len(vals)) if vals else None}
            mem["held_out"].append(row)
            print("MEM", row, flush=True)
      except F.FeedError as exc:
        stopped = stopped or f"memory part stopped: {str(exc)[:200]}"
        print(stopped, flush=True)
    eq = [r for r in records if not r.get("contextual")]
    summary = {"when": stamp, "revision": revision(), "provider": f"{llm.describe().get('label')} {args.model} effort {args.effort}", "tasks": len(records),
               "scope": ("Same user, catalogue, trained ranker and change set for both routes; each task on a fresh state; one model run per task (readings vary between runs). "
                         "Tasks were written before the run and not tuned. The manual reference is one narrow reading (for example category-only); a model change set that differs is an "
                         "interpretation difference counted as corrections, not necessarily a model error. Steps are coarse: manual = changes added + Apply (searching and picking "
                         "not counted); model = one request + corrections + Apply (reading the draft not counted); a correction pairs any extra change with any missing one. "
                         "A small task set: it shows where language input saves steps or needs corrections; it does not establish that either route is better."),
               "columns": ["Task", "Kind", "Request", "Manual changes", "Model changes", "Equivalent", "Same top ten", "Manual steps", "Model steps", "Corrections",
                           "TCP@10 manual", "TCP@10 model", "NDCG@10 manual", "NDCG@10 model"],
               "rows": rows, "max_calls": ledger.max_calls, "stopped": stopped,
               "notes": [f"Equivalent change sets: {sum(r['equivalent_changes'] for r in eq)} of {len(eq)} tasks with a single correct answer; every equivalent pair gave the same top ten: {all(r['same_top10'] for r in eq if r['equivalent_changes'])}.",
                         f"Model calls: {len(ledger.calls)}; served by {sorted({c.get('served_by') or c.get('model') for c in ledger.calls})}.",
                         "Memory (fresh vs learned, mean |value - preferred " + MEMORY["preferred"] + "|; the last request is an unrelated control where a carried-over value would be over-application): " +
                         "; ".join(f"{'control ' if r.get('control') else ''}{r['request']} fresh {r['fresh']['mean_abs_gap_to_preferred']} {r['fresh']['targets']} learned {r['learned']['mean_abs_gap_to_preferred']} {r['learned']['targets']}" for r in mem["held_out"])],
               "memory": mem}
    (out / "summary.json").write_text(json.dumps(summary, indent=1, default=str), encoding="utf-8")
    (out / "calls.json").write_text(json.dumps(ledger.calls, indent=1, default=str), encoding="utf-8")
    print("wrote", out)


if __name__ == "__main__":
    main()
