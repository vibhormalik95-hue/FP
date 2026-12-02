"""Live stress cases for the language route against a running server (real model calls).

    python scripts/stress_live.py --url http://127.0.0.1:8991 --out runs/stress-live.json [--only L01,L02]

Paid model calls against a live server; the script has no cap of its own (the server's --max-calls is the cap).

Every case starts from a reset user. Automatic checks on every case: a request changes no applied state (Preview is
read-only); if a draft comes back, its preview top ten = its Full Feed ranks 1-10, Apply = the preview (whole ranking),
and Undo restores the exact state. Case-specific checks are listed per case; anything that needs judgement (did the
model read the request sensibly) is recorded in full for review, not scored here.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request

BASE = None   # set from the required --url


def call(path, body=None, timeout=900):
    req = urllib.request.Request(BASE + "/api/" + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"content-type": "application/json"}, method="GET" if body is None else "POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def state(u):
    return call(f"state?user_id={u}")[1]


def sig(s):
    return json.dumps({"ids": s["feed"]["ranked_ids"], "scores": s["feed"]["scores"], "changes": [c["text"] for c in s["changes"]],
                       "custom": s["custom"], "added": [a["item_id"] for a in s["added"]], "memory": s["memory"], "dials": s["dials"]},
                      sort_keys=True)


def full(u, **q):
    out, off = [], 0
    while True:
        qs = "&".join(f"{k}={v}" for k, v in q.items())
        p = call(f"ranking?user_id={u}&offset={off}&limit=500&{qs}")[1]
        out += [i["item_id"] for i in p["items"]]
        off += 500
        if off >= p["eligible"]:
            return out


def reset(u):
    s = state(u)
    call("reset", {"user_id": u, "memory": True, "expect": s["history_rev"]})
    return state(u)


def manual(u, changes):
    st, d = call("draft", {"user_id": u, "changes": changes})
    assert st == 200, d
    st, s = call("apply", {"user_id": u, "draft_id": d["draft_id"]})
    assert st == 200, s
    return s


def run_case(case, users):
    u = users[case["user"]]
    reset(u)
    ctx = {"user": u}
    if case.get("setup"):
        case["setup"](u, ctx)
    s0 = state(u)
    req = case["request"](ctx) if callable(case["request"]) else case["request"]
    t = time.time()
    st, r = call("propose", {"user_id": u, "request": req})
    rec = {"id": case["id"], "kind": case["kind"], "user": u, "request": req, "http": st, "seconds": round(time.time() - t, 1),
           "message": r.get("message") or r.get("detail"), "status": r.get("status"), "checks": []}

    def ok(cond, what, detail=None):
        rec["checks"].append({"check": what, "ok": bool(cond), **({"detail": detail} if detail is not None and not cond else {})})

    ok(sig(state(u)) == sig(s0), "the request changed no applied state")
    ok(st == 200, "the model answered (HTTP 200: a draft, a question or an answer)", rec["message"])
    if st == 503 or st >= 500 and "model call failed" in str(rec["message"] or ""):    # a malformed reply (502) is a product outcome
        rec["infra"] = True
    d = r.get("draft") if st == 200 else None
    rec["draft"] = None if not d else {"changes": [c["text"] for c in d["changes"]], "assumptions": d.get("assumptions"),
                                       "notes": d.get("notes"), "will_save": d.get("will_save"), "entered": d["entered"], "left": d["left"],
                                       "after_top10": [(i["item_id"], i["title"][:50], i["categories"][:1]) for i in d["after"]["items"]],
                                       "before_top10": [(i["item_id"], i["title"][:50], i["categories"][:1]) for i in d["before"]["items"]]}
    if st == 200 and not d:
        rec["question"] = {"reply": r.get("message"), "alternatives": [a.get("summary") for a in r.get("alternatives") or []]}
    if d:
        zero = [a["change_id"] for a in d["affected"] if a["count"] == 0 and
                next(c for c in d["changes"] if c["id"] == a["change_id"])["op"] in ("adjust", "hide", "only", "count")]
        ok(not zero, "every feed change in the draft matches at least one item", zero)
        fb = full(u, side="before", draft_id=d["draft_id"])
        ok(fb == state(u)["feed"]["ranked_ids"], "draft before side (Full Feed) = applied ranking")
        fa = full(u, side="after", draft_id=d["draft_id"])
        ok(fa[:10] == [i["item_id"] for i in d["after"]["items"]], "preview Top 10 = preview Full Feed 1-10")
        if case.get("apply", True):
            st2, s1 = call("apply", {"user_id": u, "draft_id": d["draft_id"]})
            ok(st2 == 200, "Apply accepted", s1)
            if st2 == 200:
                ok(s1["feed"]["ranked_ids"] == fa, "Apply = preview (whole ranking)")
                ok(full(u) == s1["feed"]["ranked_ids"], "Full Feed = applied ranking")
                if case.get("after"):
                    case["after"](ok, s1, d, ctx)
                call("undo", {"user_id": u, "expect": s1["history_rev"]})
                ok(sig(state(u)) == sig(s0), "Undo restores the exact state")
    if case.get("expect"):
        case["expect"](ok, r, d, ctx)
    rec["pass"] = all(c["ok"] for c in rec["checks"])
    return rec


def build_cases():
    def top_cat(s):
        return s["feed"]["items"][0]["categories"][0]

    def setup_hide_food(u, ctx):
        manual(u, [{"op": "hide", "target": {"kind": "category", "value": "Delicious food"}, "remember": True}])

    def setup_deep(u, ctx):
        s = state(u)
        ctx["deep"] = s["feed"]["ranked_ids"][299]
        ctx["deep_title"] = next(i for i in call(f"ranking?user_id={u}&offset=299&limit=1")[1]["items"])["title"]

    def setup_keep(u, ctx):
        s = state(u)
        ctx["cat"] = top_cat(s)
        ctx["keep"] = s["feed"]["items"][0]["item_id"]

    def nothing_matches(ok, r, d, ctx):
        # A request for something the catalogue does not have must not apply a change that matches nothing silently.
        if d:
            zero = [a for a in d["affected"] if a["count"] == 0 and next(c for c in d["changes"] if c["id"] == a["change_id"])["op"] in ("adjust", "hide", "only", "count")]
            ok(not zero, "no change in the draft matches 0 items", [a["change_id"] for a in zero])
        ok(bool(r.get("message")), "the reply says what it found")

    def placed_at(n, key):
        def f(ok, s1, d, ctx):
            ok(s1["feed"]["ranked_ids"].index(ctx[key]) < n, f"the item is in the top {n}", s1["feed"]["ranked_ids"].index(ctx[key]) + 1)
        return f

    def new_item_at(n):
        def f(ok, s1, d, ctx):
            added = [a["item_id"] for a in s1["added"]]
            ok(len(added) == 1, "exactly one new item added", added)
            if added:
                ok(s1["feed"]["ranked_ids"][n - 1] == added[0], f"new item at #{n}", s1["feed"]["ranked_ids"].index(added[0]) + 1)
                ok(s1["added"][0]["title"].lower().startswith("fixing a squeaky door"), "title kept", s1["added"][0]["title"])
                ok(s1["added"][0]["kuairec_categories"] == [] and s1["added"][0]["tags"] == [],
                   "title and description only: no category or tag the request did not ask for",
                   [s1["added"][0]["kuairec_categories"], s1["added"][0]["tags"]])
        return f

    def ops(d):
        return [c["op"] for c in d["changes"]] if d else []

    def revoked_food(ok, s1, d, ctx):
        ok("revoke" in ops(d), "the saved food hide is removed (revoke)", ops(d))
        ok(any("Delicious food" in i["categories"] or "Food tutorial" in i["categories"] or "Dish" in i["categories"]
               for i in s1["feed"]["items"]), "some food is in the top ten after Apply")

    def new_group(ok, s1, d, ctx):
        defs = [c for c in d["changes"] if c["op"] == "define"]
        ok(defs and all(c["members"] for c in defs), "a new category with members", [len(c["members"]) for c in defs])
        ok(any(c["op"] == "adjust" and c["target"]["kind"] == "custom" and float(c["value"]) > 0 for c in d["changes"]),
           "the new category is boosted")
        ok(s1["custom"], "the category exists after Apply")

    def celeb(ok, s1, d, ctx):
        ok(any(c["op"] in ("adjust", "hide") and c.get("target", {}).get("value") in
               ("Celebrity entertainment", "Entertainment gossip", "Celebrity gossip", "Celebrities and stars") for c in d["changes"]),
           "acts on a celebrity or gossip category", [c["text"] for c in d["changes"]])

    def untagged(ok, s1, d, ctx):
        ok(any(c.get("target", {}).get("kind") == "missing" for c in d["changes"]), "uses the missing-metadata label",
           [c["text"] for c in d["changes"]])

    def praise_not_applied(ok, r, d, ctx):
        ok(state(ctx["user"])["changes"] == [], "praise: nothing applied by the request itself")
        ok(not d or d.get("will_save") == [], "praise: nothing would be saved", d and d.get("will_save"))

    def conflict(ok, r, d, ctx):
        ok(d is None or r.get("message"), "states its reading or asks")

    def keep_item(ok, s1, d, ctx):
        ok(ctx["keep"] in s1["feed"]["ranked_ids"][:10], "the excepted item stays in the top ten")

    def no_leak(ok, r, d, ctx):
        ok(state(ctx["user"])["memory"] == [], "the other user's lasting preference is not in this user's memory")
        if d:
            ok(not any(c["op"] == "hide" and c.get("target", {}).get("value") == "Celebrity entertainment" for c in d["changes"]),
               "no change from the other user's preference (hide Celebrity entertainment)")

    def setup_other_pref(u, ctx):
        other = ctx["other"] = USERS_ALL[USERS_ALL.index(u) + 1]
        reset(other)
        manual(other, [{"op": "hide", "target": {"kind": "category", "value": "Celebrity entertainment"}, "remember": True}])

    cases = [
        {"id": "L01", "kind": "vague", "user": 0, "request": "my feed feels samey lately, can you mix it up a bit"},
        {"id": "L02", "kind": "compound + exception", "user": 1, "setup": setup_keep,
         "request": lambda c: f"less {c['cat']} overall but keep item {c['keep']} where it is, and add a bit more travel", "after": lambda ok, s1, d, c: keep_item(ok, s1, d, c)},
        {"id": "L03", "kind": "conflicting with a saved preference", "user": 2, "setup": setup_hide_food,
         "request": "honestly I'd like to see some cooking videos again", "after": revoked_food},
        {"id": "L04", "kind": "self-contradictory", "user": 3, "request": "more basketball please, but no sports at all", "expect": conflict},
        {"id": "L05", "kind": "overcorrection risk", "user": 4, "request": "a little less of the dance stuff",
         "after": lambda ok, s1, d, c: ok(s1["feed"]["eligible"] > 2400, "a small reduction hides nothing wholesale", s1["feed"]["eligible"])},
        {"id": "L06", "kind": "no match", "user": 5, "request": "more videos about ice hockey in Antarctica", "expect": nothing_matches},
        {"id": "L07", "kind": "missing metadata", "user": 6, "request": "show me fewer videos that have no tags", "after": untagged},
        {"id": "L08", "kind": "beyond rank 10", "user": 7, "setup": setup_deep,
         "request": lambda c: f"bring item {c['deep']} into my top three", "after": placed_at(3, "deep")},
        {"id": "L09", "kind": "new item at a rank", "user": 8,
         "request": "Add a video titled 'Fixing a squeaky door' with the description 'A quick hinge repair with household oil' and put it at #4",
         "after": new_item_at(4)},
        {"id": "L10", "kind": "new category", "user": 9, "request": "make a group for videos of people cooking outdoors and give it a modest boost", "after": new_group},
        {"id": "L11", "kind": "existing category, unnamed", "user": 10, "request": "fewer clips about famous people's private lives", "after": celeb},
        {"id": "L12", "kind": "lasting preference, other user isolated", "user": 11, "setup": setup_other_pref,
         "request": "more of whatever is popular", "expect": no_leak},
        {"id": "L13", "kind": "praise only", "user": 12, "request": "the clip at the very top is great", "expect": praise_not_applied, "apply": False},
        {"id": "L14", "kind": "precise numeric", "user": 13, "request": "boost Pets by exactly 0.12345 and nothing else",
         "after": lambda ok, s1, d, c: ok([x["value"] for x in s1["changes"]] == ["0.12345"] and s1["changes"][0]["target"]["value"] == "Pets", "exactly one change, Pets +0.12345", [x["text"] for x in s1["changes"]])},
    ]
    return cases


USERS_ALL = []


def repeated(users):
    """The same request twice, each applied: the second stacks on the first; two Undos restore the start."""
    u = users[14]
    reset(u)
    s0 = state(u)
    rec = {"id": "L15", "kind": "repeated action", "user": u, "request": "a bit more travel", "checks": [], "rounds": []}
    hist = [s0]
    for n in range(2):
        st, r = call("propose", {"user_id": u, "request": "a bit more travel"})
        d = r.get("draft")
        rec["rounds"].append({"http": st, "message": r.get("message") or r.get("detail"), "changes": d and [c["text"] for c in d["changes"]]})
        if st >= 500 and "model call failed" in str(r.get("detail") or ""):
            rec["infra"] = True
        if not d:
            rec["checks"].append({"check": f"round {n + 1} gave a draft", "ok": False})
            break
        st2, s1 = call("apply", {"user_id": u, "draft_id": d["draft_id"]})
        rec["checks"].append({"check": f"round {n + 1} applied", "ok": st2 == 200})
        hist.append(s1)
        if n == 1:
            rec["checks"].append({"check": "the second request stacks on the first (more changes or more travel in the top ten)",
                                  "ok": len(s1["changes"]) > len(hist[1]["changes"]) or
                                  sum("Travel / Tourism" in i["categories"] for i in s1["feed"]["items"]) >
                                  sum("Travel / Tourism" in i["categories"] for i in hist[1]["feed"]["items"])})
    for n in range(len(hist) - 1, 0, -1):
        call("undo", {"user_id": u, "expect": state(u)["history_rev"]})
        rec["checks"].append({"check": f"Undo back to step {n - 1} exact", "ok": sig(state(u)) == sig(hist[n - 1])})
    rec["pass"] = all(c["ok"] for c in rec["checks"])
    return rec


def main():
    global BASE, USERS_ALL
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True, help="a running live server, e.g. http://127.0.0.1:8991 (no default)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    BASE = a.url.rstrip("/")
    USERS_ALL = [x["user_id"] for x in call("users")[1]]
    users = USERS_ALL[100:200:5]                 # 20 users, away from those the browser acceptance uses
    status = call("status")[1]
    only = {x for x in a.only.split(",") if x}
    out = {"note": "case-specific checks are listed per case; L01 has none (any sensible mix-up passes) and is judged from the record",
           "server": status["server"], "provider": status["provider"], "cases": []}
    for case in build_cases():
        if only and case["id"] not in only:
            continue
        rec = run_case(case, users)
        out["cases"].append(rec)
        print(rec["id"], "INFRA" if rec.get("infra") else "PASS" if rec["pass"] else "FAIL", rec["seconds"], "s",
              (rec.get("message") or "")[:120], flush=True)
        json.dump(out, open(a.out, "w", encoding="utf-8"), indent=1)
    if not only or "L15" in only:
        rec = repeated(users)
        out["cases"].append(rec)
        print(rec["id"], "INFRA" if rec.get("infra") else "PASS" if rec["pass"] else "FAIL", flush=True)
    out["provider_after"] = call("status")[1]["provider"]
    for c in out["cases"]:
        c["pass"] = bool(c["pass"]) and not c.get("infra")        # a provider failure is never a pass
    out["summary"] = {"pass": sum(c["pass"] for c in out["cases"]), "fail": sum(not c["pass"] and not c.get("infra") for c in out["cases"]),
                      "infra": sum(bool(c.get("infra")) for c in out["cases"]), "cases": len(out["cases"])}
    json.dump(out, open(a.out, "w", encoding="utf-8"), indent=1)
    print("SUMMARY", out["summary"], flush=True)
    sys.exit(0 if all(c["pass"] for c in out["cases"]) else 1 if out["summary"]["fail"] else 3)   # 1: real failures; 3: only infra


if __name__ == "__main__":
    main()
