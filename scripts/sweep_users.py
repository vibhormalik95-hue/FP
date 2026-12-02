"""Deterministic sweep over every dataset user (no language model, no browser).

    python scripts/sweep_users.py --out sweep.json [--users N]

For each user, on the real catalogue and the trained ranker:
  1. catalogue: every catalogue item is either eligible (ranked) or hidden; ranked ids are unique;
  2. Top 10 = Full Feed ranks 1-10, and the Full Feed pages (50 a page) list every eligible item exactly once in order;
  3. one manual draft: lower the user's top category, place the item at rank 25 at #3 (beyond the top ten), add a
     title-and-description-only item at #5, define a new category of two items from ranks 30-31 and boost it;
     Preview must not change the applied state, and the preview's top ten must equal its Full Feed ranks 1-10;
  4. Apply: the live feed equals the preview; the placed and added items are at #3 and #5; the category members rose;
  5. Undo: the state is exactly the state before (ranking, scores, changes, categories, added items, memory, dials);
  6. isolation: the sentinel user (the first one) is unchanged after every other user's Apply, and at the end every
     user's state equals its starting state.
Exit 0 only if every check passes for every user.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from feedctrl import app as A          # noqa: E402
from feedctrl import feed as F         # noqa: E402

PAGE = 50


def snap(store, uid):
    s = store.state(uid)
    return {"ranked": s["feed"]["ranked_ids"], "scores": s["feed"]["scores"], "changes": s["changes"], "custom": s["custom"],
            "added": s["added"], "memory": s["memory"], "dials": s["dials"], "eligible": s["feed"]["eligible"],
            "catalogue": s["feed"]["catalogue"]}


def digest(x):
    return hashlib.sha256(json.dumps(x, sort_keys=True, default=str).encode()).hexdigest()


def full_pages(store, uid, **kw):
    out, off = [], 0
    while True:
        p = store.ranking(uid, offset=off, limit=PAGE, **kw)
        out += p["items"]
        off += PAGE
        if off >= p["eligible"]:
            return out, p


def check_user(store, uid, catalogue_size, fails, sentinel=None, sentinel_digest=None):
    def ok(cond, what):
        if not cond:
            fails.append({"user_id": uid, "check": what})
        return cond

    s0 = snap(store, uid)
    st = store.state(uid)
    hidden = st["feed"]["hidden"]
    ok(s0["catalogue"] == catalogue_size, "catalogue size")
    ok(s0["eligible"] + hidden == s0["catalogue"], "eligible + hidden = catalogue")
    ok(len(set(s0["ranked"])) == len(s0["ranked"]) == s0["eligible"], "ranked ids unique and complete")
    pages, _ = full_pages(store, uid)
    ok([i["item_id"] for i in pages] == s0["ranked"], "Full Feed pages = full ranking")
    ok([i["rank"] for i in pages] == list(range(1, len(pages) + 1)), "Full Feed ranks consecutive")
    ok([i["item_id"] for i in st["feed"]["items"]] == s0["ranked"][:10], "Top 10 = Full Feed ranks 1-10")

    top_cat = next((c for i in st["feed"]["items"] for c in i["categories"][:1]), None)
    r = s0["ranked"]
    placed, members = r[24], [r[29], r[30]]
    changes = [{"op": "place", "item_id": placed, "position": 3, "remember": True},
               {"op": "add_item", "item": {"title": f"Sweep item for user {uid}", "description": "A title and a description only."}},
               {"op": "place", "item_id": "new:1", "position": 5},
               {"op": "define", "label": "Sweep picks", "definition": "Two items chosen by the sweep.", "members": members},
               {"op": "adjust", "target": {"kind": "custom", "value": "Sweep picks"}, "value": "0.5"}]
    if top_cat:
        changes.insert(0, {"op": "adjust", "target": {"kind": "category", "value": top_cat}, "value": "-0.3"})
    d = store.new_draft(uid, changes, source="manual")
    ok(snap(store, uid) == s0, "Preview leaves the applied state unchanged")
    after_pages, ap = full_pages(store, uid, draft_id=d["draft_id"], side="after")
    ok([i["item_id"] for i in after_pages[:10]] == [i["item_id"] for i in d["after"]["items"]], "preview Top 10 = preview Full Feed 1-10")
    ok(ap["catalogue"] == catalogue_size + 1, "preview catalogue includes the added item")
    new_id = next(c["item"]["item_id"] for c in d["changes"] if c["op"] == "add_item")
    before_pages, _ = full_pages(store, uid, draft_id=d["draft_id"], side="before")
    ok([i["item_id"] for i in before_pages] == s0["ranked"], "draft before side (Full Feed) = applied ranking")
    ok([i["item_id"] for i in d["before"]["items"]] == s0["ranked"][:10], "draft before Top 10 = applied Top 10")
    ok([m["change"] for m in d["will_save"]] == [f"Place item {placed} at #3"], "the draft says what Apply will save")

    store.apply(uid, d["draft_id"])
    s1 = snap(store, uid)
    ok(s1["ranked"] == [i["item_id"] for i in after_pages], "Apply = preview (full ranking)")
    ok(s1["ranked"][2] == placed, "item from rank 25 placed at #3")
    ok(s1["ranked"][4] == new_id, "added item placed at #5")
    ok(all(s1["ranked"].index(m) < r.index(m) for m in members), "new-category members rose")
    ok(s1["catalogue"] == catalogue_size + 1, "catalogue + 1 after Apply")
    ok([m["change"] for m in s1["memory"]] == [f"Place item {placed} at #3"], "the lasting preference is saved on Apply")
    if sentinel is not None and sentinel != uid:      # isolation while this user's changes are applied (not only after Undo)
        ok(digest(snap(store, sentinel)) == sentinel_digest, "another user is unchanged while this user's changes are applied")
        ok(store.state(sentinel)["memory"] == [], "another user's memory is empty while this user has a saved preference")
        ok(store.search(sentinel, "Sweep")["items"] == [] and ("custom", "Sweep picks") not in store.label_counts(store.user(sentinel)),
           "this user's added item and category are not visible to another user")
    store.undo(uid)
    ok(snap(store, uid) == s0, "Undo restores the exact state")
    return s0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--users", type=int, default=0, help="first N users only (0 = all)")
    a = ap.parse_args()
    t0 = time.time()
    catalog, users, scorer, tests, provenance, trained = A.load(ROOT / "data/processed.json", ROOT / "data/kuairec_text_en-v1.json",
                                                                ROOT / "results/models/seed_42")
    store = F.FeedStore(catalog, scorer=scorer, users=users, test_items=tests)
    ids = sorted(users)[: a.users or None]
    fails, start = [], {}
    sentinel = ids[0]
    start[sentinel] = digest(snap(store, sentinel))
    for n, uid in enumerate(ids):
        s0 = check_user(store, uid, len(catalog), fails, sentinel, start[sentinel])
        start[uid] = digest(s0)
        if uid != sentinel and digest(snap(store, sentinel)) != start[sentinel]:
            fails.append({"user_id": uid, "check": "sentinel user unchanged by another user's Apply/Undo"})
        if n and digest(snap(store, ids[n - 1])) != start[ids[n - 1]]:
            fails.append({"user_id": uid, "check": "the previous user is unchanged by this user's Apply/Undo"})
        if n % 100 == 0:
            print(f"{n + 1}/{len(ids)} users, {len(fails)} failures, {time.time() - t0:.0f}s", flush=True)
    for uid in ids:                       # isolation at the end: every user is back at its own start
        if digest(snap(store, uid)) != start[uid]:
            fails.append({"user_id": uid, "check": "state at the end = state at the start"})
    meta = json.loads((ROOT / "data/processed.json").read_text(encoding="utf-8"))["metadata"]
    import subprocess
    git = lambda *a: subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True, text=True).stdout.strip()
    out = {"commit": git("rev-parse", "HEAD"), "tree": git("rev-parse", "HEAD^{tree}"), "worktree_clean": git("status", "--porcelain") == "",
           "users_checked": len(ids), "dataset_users": len(users), "catalogue": len(catalog), "trained_ranker": trained,
           "metadata_users": {k: meta.get(k) for k in ("input_table", "eligible_users", "selected_users", "max_users", "minimum_lengths", "selection")},
           "checks_per_user": 26, "failures": fails, "seconds": round(time.time() - t0, 1)}
    Path(a.out).write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in out.items() if k != "failures"}), "failures:", len(fails))
    sys.exit(1 if fails or not trained or len(ids) != len(users) and not a.users else 0)


if __name__ == "__main__":
    main()
