"""Concurrent load on a running server (manual route and reads; no model calls except --propose-lock).

    python scripts/load_test.py --url http://127.0.0.1:8992 --threads 24 --rounds 40 --out runs/load.json

Each worker takes its own users (no two workers share a user) and repeats: read the state, read two Full Feed pages,
make a manual draft (category boost, place an item from rank 40 at #2, a title-only item at #6), Apply, check Apply =
preview, Undo, check the exact start state. At the same time one reader thread reads other users' states. Reported:
HTTP errors (any 5xx is a failure), wrong results, and latency percentiles per route. With --propose-lock (a server with a model: costs one request of model calls), two
language requests for the same user are sent at once: exactly one must be refused with 409 (one request per user).
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict

BASE = ""
LAT = defaultdict(list)
ERRORS, WRONG = [], []
LOCK = threading.Lock()


def call(path, body=None):
    route = path.split("?")[0]
    req = urllib.request.Request(BASE + "/api/" + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"content-type": "application/json"}, method="GET" if body is None else "POST")
    t = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            out = r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        out = e.code, json.loads(e.read() or b"{}")
    except Exception as e:       # connection refused, reset, timeout
        out = 0, {"detail": repr(e)}
    with LOCK:
        LAT[route].append(time.perf_counter() - t)
        if out[0] == 0 or out[0] >= 500:
            ERRORS.append({"route": route, "status": out[0], "detail": str(out[1].get("detail"))[:200]})
    return out


def sig(s):
    return json.dumps([s["feed"]["ranked_ids"], s["feed"]["scores"], s["changes"], s["custom"], s["added"], s["memory"], s["dials"]], sort_keys=True)


def worker(users, rounds, wid):
    for n in range(rounds):
        u = users[n % len(users)]
        st, s0 = call(f"state?user_id={u}")
        if st != 200:
            continue
        call(f"ranking?user_id={u}&offset=0&limit=50")
        call(f"ranking?user_id={u}&offset=2500&limit=50")
        cat = s0["feed"]["items"][0]["categories"][:1]
        changes = [{"op": "place", "item_id": s0["feed"]["ranked_ids"][39], "position": 2},
                   {"op": "add_item", "item": {"title": f"Load item {wid}-{n}", "description": "title and description only"}},
                   {"op": "place", "item_id": "new:1", "position": 6}]
        if cat:
            changes.insert(0, {"op": "adjust", "target": {"kind": "category", "value": cat[0]}, "value": "0.2"})
        st, d = call("draft", {"user_id": u, "changes": changes})
        if st != 200:
            WRONG.append({"user": u, "step": "draft", "detail": d}); continue
        pa = []      # the preview's whole ranking, read before Apply
        for off in (0, 500, 1000, 1500, 2000, 2500):
            pa += [i["item_id"] for i in call(f"ranking?user_id={u}&offset={off}&limit=500&side=after&draft_id={d['draft_id']}")[1].get("items", [])]
        st, s1 = call("apply", {"user_id": u, "draft_id": d["draft_id"]})
        if st != 200:
            WRONG.append({"user": u, "step": "apply", "detail": d}); continue
        if s1["feed"]["ranked_ids"] != pa:
            WRONG.append({"user": u, "step": "apply != preview (whole ranking)"})
        if s1["feed"]["ranked_ids"][1] != s0["feed"]["ranked_ids"][39]:
            WRONG.append({"user": u, "step": "placed item not at #2"})
        st, s2 = call("undo", {"user_id": u, "expect": s1["history_rev"]})
        st, s3 = call(f"state?user_id={u}")
        if sig(s3) != sig(s0):
            WRONG.append({"user": u, "step": "undo not exact"})


def reader(users, stop):
    n = 0
    while not stop.is_set():
        call(f"state?user_id={users[n % len(users)]}")
        n += 1


def main():
    global BASE
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--threads", type=int, default=24)
    ap.add_argument("--rounds", type=int, default=40)
    ap.add_argument("--out", required=True)
    ap.add_argument("--propose-lock", action="store_true")
    a = ap.parse_args()
    BASE = a.url.rstrip("/")
    all_users = [x["user_id"] for x in call("users")[1]]
    t0 = time.time()
    groups = [all_users[i::a.threads] for i in range(a.threads)]
    stop = threading.Event()
    rd = threading.Thread(target=reader, args=(all_users[::-1], stop)); rd.start()
    ts = [threading.Thread(target=worker, args=(g, a.rounds, i)) for i, g in enumerate(groups)]
    [t.start() for t in ts]; [t.join() for t in ts]
    stop.set(); rd.join()
    same_user = None
    if a.propose_lock:
        u = all_users[0]
        res = []
        th = [threading.Thread(target=lambda: res.append(call("propose", {"user_id": u, "request": "more Pets"})[0])) for _ in range(2)]
        [t.start() for t in th]; [t.join() for t in th]
        same_user = sorted(res)
    pct = lambda xs, q: round(sorted(xs)[min(len(xs) - 1, int(q * len(xs)))] * 1000, 1)
    out = {"threads": a.threads, "rounds": a.rounds, "users": len(all_users), "seconds": round(time.time() - t0, 1),
           "requests": sum(len(v) for v in LAT.values()), "errors_5xx_or_connection": ERRORS[:50], "error_count": len(ERRORS),
           "wrong": WRONG[:50], "wrong_count": len(WRONG), "same_user_concurrent_propose": same_user,
           "latency_ms": {k: {"n": len(v), "p50": pct(v, .5), "p95": pct(v, .95), "max": round(max(v) * 1000, 1),
                              "mean": round(statistics.mean(v) * 1000, 1)} for k, v in sorted(LAT.items())}}
    json.dump(out, open(a.out, "w", encoding="utf-8"), indent=1)
    print(json.dumps({k: out[k] for k in ("requests", "seconds", "error_count", "wrong_count", "same_user_concurrent_propose")}))
    print(json.dumps(out["latency_ms"]))
    ok = not ERRORS and not WRONG and (same_user is None or same_user == [200, 409])
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
