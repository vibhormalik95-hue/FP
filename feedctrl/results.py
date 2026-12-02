"""Results: live metrics of this app's own feeds, and the saved six-task comparison, kept apart.

``live``: ``evaluation.ranking_metrics`` gives, for one label and one ranking:
target proportion (TCP, hits in the first K over K), fill rate, HR@1 and NDCG@10 against the user's held-out next
item. Muted-category exposure (TCER) is the same proportion for a hidden label. K = 10. Items the person added to the
demo catalogue have no held-out relevance: they can only lower HR@1/NDCG@10, and the page says how many are shown.
"""
from __future__ import annotations

import json
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from runpy import run_path

from feedctrl.evaluation import ranking_metrics
from feedctrl.feed import carries

K = 10
ROOT = Path(__file__).resolve().parents[1]


def label_metrics(ranking, items, custom, target, next_item, operation):
    mapping = {iid: (["T"] if carries(items[iid], target, custom) else []) for iid in ranking}
    if next_item is not None and next_item not in mapping:
        mapping[next_item] = []
    m = ranking_metrics(ranking, "T", mapping, next_item if next_item is not None else -1, k=K, operation=operation)
    return m


def targets_of(changes):
    """(change text, target, kind of row) for every change whose effect a share measures."""
    out = []
    for c in changes:
        if c["op"] == "adjust":
            out.append((c["text"], c["target"], "boost" if Decimal(c["value"]) > 0 else "reduce"))
        elif c["op"] == "hide":
            out.append((c["text"], c["target"], "mute"))
        elif c["op"] == "only":
            out += [(c["text"], t, "boost") for t in c["targets"]]
        elif c["op"] == "count":
            out.append((c["text"], c["target"], "count"))
        elif c["op"] in ("place", "item"):
            out.append((c["text"], {"kind": "item", "value": c["item_id"]}, c["op"]))
    return out


def _metric_name(target, kind):
    if target["kind"] == "item":
        return "Item in the top 10 (share of 10)"
    return "Share of the top 10 carrying the label"


def summarize(store, user_id, changes, *, custom=None, added=None, u=None, measure=None, feed=None):
    """Metrics of one feed (the ranking produced by ``changes``) for every label the changes target, or for the
    targets in ``measure`` (used to measure day one against the same targets as the applied feed and the preview)."""
    u = u or store.user(user_id)
    f = feed if feed is not None else store.compute(user_id, u, changes, custom=custom, added=added)
    items = store.items_for(u, added)
    custom = custom if custom is not None else u.custom
    ranking = f["ranked_ids"]
    next_item = store.test_items.get(user_id)
    top = ranking[:K]
    demo_in_top = sum(1 for i in top if items[i].get("origin", "kuairec") != "kuairec")
    rel_ok = next_item is not None and next_item in store.catalog
    base = ranking_metrics(ranking, "__none__", {i: [] for i in set(ranking) | ({next_item} if rel_ok else set())},
                           next_item if rel_ok else -1, k=K)
    rows = []
    for text, t, kind in (measure if measure is not None else targets_of(changes)):
        if t["kind"] == "custom" and t["value"] not in custom:
            m = {"target_proportion": None}
        elif t["kind"] == "item" and t["value"] not in items:
            m = {"target_proportion": None}
        else:
            m = label_metrics(ranking, items, custom, t, next_item, "mute" if kind == "mute" else "boost")
        rows.append({"key": f"{kind}|{t['kind']}|{t['value']}", "change": text,
                     "target": t["kind"] + " " + str(t["value"]), "metric": _metric_name(t, kind), "value": m["target_proportion"]})
    def names_held_out(t):     # an explicit reference to the held-out item: the item itself, or a category of yours holding it
        if t.get("kind") == "item":
            return t.get("value") == next_item
        if t.get("kind") == "custom":
            return next_item in (custom.get(t.get("value")) or {}).get("member_ids", set())
        return False
    touches = [c["text"] for c in changes if next_item is not None and (
        (c["op"] in ("place", "item") and c.get("item_id") == next_item)
        or any(names_held_out(t) for t in [c.get("target") or {}] + list(c.get("targets") or []) + list(c.get("except") or [])))]
    return {"ranking_top": top, "eligible": f["eligible"], "fill_rate": base["fill_rate"],
            "hr1": base["hr1"] if rel_ok else None, "ndcg10": base["ndcg_at_k"] if rel_ok else None,
            "relevance": ("held-out next item " + str(next_item)) if rel_ok else "unavailable: no held-out item for this user",
            "demo_items_in_top": demo_in_top, "labels": rows,
            "touches_held_out": touches}



def _movement(before, after, before_key, focus=()):
    """Top-ten changes plus named items and additions at any rank."""
    first = {iid: n for n, iid in enumerate(before, 1)}
    second = {iid: n for n, iid in enumerate(after, 1)}
    return [{"item_id": iid, "rank_now": second.get(iid), before_key: first.get(iid)}
            for iid in dict.fromkeys([*after[:K], *before[:K], *focus])
            if first.get(iid) != second.get(iid)]


def _named_items(changes):
    return [c["item_id"] for c in changes if c["op"] in ("place", "item")] + [
        c["target"]["value"] for c in changes if c.get("target", {}).get("kind") == "item"]


def live(store, user_id, draft_id=None, draft_rev=None):
    """Read-only metrics for the same ranking and exact draft revision used by the Feed tab."""
    from feedctrl.feed import UserFeed

    with store._lk(user_id):
        u = store.user(user_id)
        preview_changes, p_custom, p_added = None, None, None
        preview_state = "none"
        if draft_id:
            d = u.drafts.get(draft_id)
            if d and not d["used"]:
                if d["base_version"] != u.version or (draft_rev is not None and draft_rev != d["rev"]):
                    preview_state = "stale"
                else:
                    p_custom, p_added = store._draft_effects(u, d)
                    preview_changes = store._policy_with(u, d)
                    preview_state = "ready"
        # Measure the same targets on all three columns, even when the draft removes an applied change.
        wanted = list({(x[2], x[1]["kind"], str(x[1]["value"]), x[0]): x
                       for x in targets_of(u.changes) + targets_of(preview_changes or [])}.values())
        day0 = UserFeed()
        before = store.compute(user_id, day0, [])
        applied = store.compute(user_id, u, u.changes)
        baseline_custom = {**u.custom, **(p_custom or {})}
        out = {"day_one": summarize(store, user_id, [], custom=baseline_custom, u=day0, measure=wanted, feed=before),
               "applied": summarize(store, user_id, u.changes, measure=wanted, feed=applied),
               "preview": None, "preview_state": preview_state,
               "weights": [{"change": c["text"], "source": c["source"], "value": c.get("value") or c.get("weight")} for c in u.changes],
               "movements": _movement(before["ranked_ids"], applied["ranked_ids"], "rank_day_one", [*u.added, *_named_items(u.changes)]),
               "preview_movements": []}
        if preview_changes is not None:
            after = store.compute(user_id, u, preview_changes, custom=p_custom, added=p_added)
            out["preview"] = summarize(store, user_id, preview_changes, custom=p_custom, added=p_added, measure=wanted, feed=after)
            out["preview_movements"] = _movement(applied["ranked_ids"], after["ranked_ids"], "rank_before", [*p_added, *_named_items(u.changes + preview_changes)])
        return out




@lru_cache(maxsize=1)
def paper_comparison():
    """The saved six-task comparison reported in the paper, recomputed from evidence/opus-comparison/receipt.json by
    that folder's own recompute.py each time the server starts (never typed in). Runs = 6 tasks x 2 runs per interface;
    the task counts are out of the 6 tasks. Not measured on this app's live feeds."""
    directory = ROOT / "evidence" / "opus-comparison"
    try:
        summarize_receipt = run_path(str(directory / "recompute.py"))["summarize"]
        receipt = json.loads((directory / "receipt.json").read_text(encoding="utf-8"))
        out = summarize_receipt(receipt)
    except (OSError, KeyError, ValueError):
        return None
    out["tasks"] = len({row["case"] for row in receipt["rows"]})
    out["runs_each"] = {r: sum(1 for row in receipt["rows"] if row["run"].startswith(r)) for r in "LM"}
    out["measured_build"] = receipt.get("measured_build")
    out["source"] = "evidence/opus-comparison/receipt.json (recompute.py)"
    return out
