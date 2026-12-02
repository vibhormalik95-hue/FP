"""One-box control at increasing batch sizes, on a labelled SCALE FIXTURE (not KuaiRec, not study data).

Warning: paid model calls (one or more per size). --max-calls N stops the script before call N+1 (default 30 for OpenAI or Anthropic API, with a notice); the results written so far are kept. --sizes 10 runs only the smallest size.

    python scripts/scale_check.py --provider claude-cli --model claude-opus-5-5 --effort medium --sizes 10

The fixture has 1,000 invented categories ("Topic 0001" ... "Topic 1000"), three invented items each, and a
diagnostic ranker. Each request names N categories with an exact value each. A size passes only if the draft holds
exactly those N adjust changes with exactly those values and nothing else, and Preview leaves the state unchanged.
Output: evidence/scale/<UTC>/results.json with the largest passing size and every failure.
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.run_app import receipt_revision as revision
N_CATS = 1000


def fixture():
    cats = [f"Topic {k:04d}" for k in range(1, N_CATS + 1)]
    catalog = {}
    for k, c in enumerate(cats):
        for j in range(3):
            iid = 100000 + 3 * k + j
            catalog[iid] = {"item_id": iid, "feature_ids": [], "title": f"Fixture item {iid}", "caption": f"invented item in {c}",
                            "tags": [], "kuairec_categories": [c], "has_text": True, "origin": "scale fixture"}
    scorer = lambda uid: {i: ((i * 7919) % 10007) / 10007 for i in catalog}
    return cats, catalog, scorer


def value(k):
    """A distinct exact value per category, from 0.00001 to 0.99999."""
    return f"0.{((k * 37) % 99999) + 1:05d}"


def parse_args(argv=None):
    from scripts.run_app import default_cap
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--provider", required=True)
    ap.add_argument("--model")
    ap.add_argument("--effort", default="medium")
    ap.add_argument("--sizes", default="10,100,250,500,1000")
    ap.add_argument("--max-calls", type=int, default=None, help="no model call starts after this many (default 30 with OpenAI or Anthropic API)")
    args = ap.parse_args(argv)
    args.cap_notice = default_cap(args)
    return args


def main(argv=None):
    args = parse_args(argv)
    if args.cap_notice:
        print(args.cap_notice, flush=True)
    from feedctrl import feed as F
    from feedctrl import feed_llm as L
    from feedctrl.llm_providers import Ledger, build_provider
    cats, catalog, scorer = fixture()
    llm = build_provider(args.provider, model=args.model, effort=args.effort, timeout=1800)
    ledger = Ledger(max_calls=args.max_calls)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = ROOT / "evidence" / "scale" / stamp
    out.mkdir(parents=True, exist_ok=True)
    res = {"revision": revision(), "fixture": "SCALE FIXTURE: 1,000 invented categories, 3,000 invented items, diagnostic ranker. Not KuaiRec, not study data.",
           "provider": f"{args.provider} {args.model} effort {args.effort}", "sizes": [], "largest_pass": None,
           "max_calls": ledger.max_calls, "stopped": None}
    for n in [int(x) for x in args.sizes.split(",")]:
        if ledger.max_calls is not None and ledger.started() >= ledger.max_calls:
            res["stopped"] = f"stopped before size {n}: the call cap ({ledger.max_calls}) was reached"
            print(res["stopped"], flush=True)
            (out / "results.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
            break
        store = F.FeedStore(catalog, scorer=scorer, users={1: {"train": [], "request_history": []}})
        chosen = cats[:n]
        want = {c: value(k) for k, c in enumerate(chosen, 1)}
        request = "Show more of each of these categories by exactly the amount given:\n" + "\n".join(f"{c}: {v}" for c, v in want.items())
        row = {"n": n}
        t = time.time()
        first_call = len(ledger.calls)
        before = store.state(1)
        try:
            changes, info = L.propose(store, llm, ledger, 1, request)
            d = store.new_draft(1, changes or [], source="model", request=request) if changes else None
            got = {c["target"]["value"]: c["value"] for c in (d or {}).get("changes", []) if c["op"] == "adjust"}
            other = [c["text"] for c in (d or {}).get("changes", []) if c["op"] != "adjust"]
            row.update(proposed=len(got), missing=sorted(set(want) - set(got))[:20], n_missing=len(set(want) - set(got)),
                       wrong_value=[c for c in want if c in got and got[c] != want[c]][:20], n_wrong=sum(1 for c in want if c in got and got[c] != want[c]),
                       extra=sorted(set(got) - set(want))[:20], other_ops=other[:5], preview_pure=store.state(1)["version"] == before["version"] and store.state(1)["changes"] == [])
            row["pass"] = row["n_missing"] == 0 and row["n_wrong"] == 0 and not row["extra"] and not other and row["preview_pure"]
        except F.FeedError as exc:
            row.update(error=str(exc)[:400], **{"pass": False})
        row["seconds"] = round(time.time() - t, 1)
        row["calls"] = [{k: c.get(k) for k in ("served_by", "latency_s", "input_tokens", "output_tokens", "error")} for c in ledger.calls[first_call:]]
        res["sizes"].append(row)
        if row["pass"]:
            res["largest_pass"] = n
        print(json.dumps({k: row[k] for k in row if k in ("n", "pass", "proposed", "n_missing", "n_wrong", "seconds", "error")}), flush=True)
        (out / "results.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    print("wrote", out)


if __name__ == "__main__":
    main()
