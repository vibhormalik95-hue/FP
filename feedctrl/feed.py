"""One feed, one action model. Manual input and language input both produce the same *changes*.

A change is a plain dict with an ``op`` and exact values. The deterministic policy in ``rank`` turns the
ranker's scores plus the applied changes into the feed. Nothing here calls a model.

Scores: the trained recommender's scores for one user are min-max normalized to [0, 1]. Values that change a
score are exact decimals with five places, from ``MIN_VALUE`` (0.00001) to ``MAX_VALUE`` (1.0). Because every base
score lies in [0, 1], the maximum boost (+1.0) lifts an item at least level with every unboosted item (a tie goes to
the lower item id), but it is not a slot:
exact positions come only from ``place``.

Ops (one schema for both routes):

=========  ====================================================================================================
adjust     add ``value`` (signed, |value| in [MIN_VALUE, MAX_VALUE]) to every item that carries ``target``
item       one item: ``direction`` up adds ``weight``, down subtracts it (thumbs; separate dial defaults)
hide       remove every item that carries ``target``
only       keep only items that carry one of ``targets``
place      put ``item_id`` at exact rank ``position`` (1-based) when the item is eligible
count      in the first ``within`` items keep at least ``min`` and at most ``max`` items that carry ``target``
sort       order by ``by``: score (default), ranker (ignore score changes), newest (items added to the demo catalogue first, most recent first)
define     create a category (label, definition, members with evidence); no feed effect by itself
add_item   add a metadata-only item (title, description, labels) to the demo catalogue; no file, no video is made,
           and no KuaiRec data changes
watch      when a later arrival carries ``target``, apply ``then`` (an adjust/place/hide) to it
=========  ====================================================================================================

``adjust``, ``hide``, ``only`` and ``count`` take ``except``: a list of targets or item ids exempt from that change.
A target is ``{"kind": feature|category|tag|custom|missing|item, "value": ...}``. ``missing`` selects items whose
metadata is empty: "no tags", "no description", "no text" (neither title nor description) or "no category".
"""
from __future__ import annotations

import copy
import secrets
import statistics
import threading
import time
from collections import Counter
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation

MIN_VALUE = Decimal("0.00001")
MAX_VALUE = Decimal("1")
PLACES = Decimal("0.00001")
FEED_SIZE = 10
MAX_COUNT_RULES = 30
MAX_CHANGES = 2000          # one draft: enough for a 1,000-label request, small enough not to block the server
MAX_POSITION = 100
NEW_ITEM_BASE = 9_000_000
KINDS = ("feature", "category", "tag", "custom", "missing", "item")
ITEM_KEYS = {"item_id", "title", "description", "caption", "categories", "kuairec_categories", "tags", "your_categories", "origin", "was"}
MISSING_LABELS = ("no tags", "no description", "no text", "no category")
OPS = ("adjust", "item", "hide", "only", "place", "count", "sort", "define", "add_item", "watch", "revoke")
NO_FEED_EFFECT = ("define", "add_item", "watch", "revoke")
# Keys an add_item change may carry besides its item (the rest are the app's own bookkeeping)
ADD_ITEM_CHANGE_KEYS = {"op", "item", "id", "source", "text", "proposed", "edited", "why", "assumption", "matches_note", "replaces_memory", "was",
                        "report", "remember", "keep_correction", "model_keys", "suggest_remember"}


# Fields whose model value a person's edit can "correct": exactly the number and choice fields the page lets the
# person edit in a change row, where an edit is shown ("Edited by you") with its "Save this correction" checkbox.
# A target, exceptions, a category's members or label, a new item's text are never saved as corrections.
CORRECTABLE = {"value", "weight", "direction", "position", "within", "min", "max", "by"}


def _mkeys(c):
    """The fields of a change whose value the model proposed (a correction can only be of these)."""
    mk = c.get("model_keys")
    if mk is None:
        mk = list(c.get("proposed") or {}) if c.get("source") == "model" else []
    return [k for k in mk if k in CORRECTABLE]


def _edited(c):
    """True when the person changed a value the model proposed."""
    return any(c.get(k) != (c.get("proposed") or {}).get(k) for k in _mkeys(c))


def _strip(c, key, gone):
    """Remove entries from a list field of a change and from its record of the proposal (a removal by the app, not a
    correction by the person)."""
    c[key] = [x for x in c[key] if not gone(x)]
    if isinstance((c.get("proposed") or {}).get(key), list):
        c["proposed"][key] = [x for x in c["proposed"][key] if not gone(x)]
# Each change type's own fields; with the app's bookkeeping (ADD_ITEM_CHANGE_KEYS minus item) nothing else is taken:
# a field of another type, or an unknown one, is refused, not dropped.
BOOKKEEPING = ADD_ITEM_CHANGE_KEYS - {"op", "item"}
OP_FIELDS = {"adjust": {"target", "value", "except"}, "hide": {"target", "except"}, "only": {"targets", "except"},
             "item": {"item_id", "direction", "weight"}, "place": {"item_id", "position"},
             "count": {"target", "within", "min", "max", "except"}, "sort": {"by"},
             "define": {"label", "definition", "members", "classified"}, "add_item": {"item"},
             "watch": {"target", "then"}, "revoke": {"change_id", "revoked_text"}}     # changes that are not ranking policy themselves
SORTS = ("score", "ranker", "newest")
DEFAULT_DIALS = {"like_weight": "0.25000", "dislike_weight": "0.25000"}
KIND_WORDS = {"feature": "KuaiRec feature", "category": "KuaiRec category", "tag": "topic tag",
              "custom": "your category", "missing": "missing metadata", "item": "item"}


def missing(item, value):
    """Empty metadata, read from the item itself (so every such item matches, with nothing to quote)."""
    if value == "no tags":
        return not item.get("tags")
    if value == "no description":
        return not (item.get("caption") or "").strip()
    if value == "no text":
        return not any(ch.isalnum() for ch in str(item.get("caption") or "") + str(item.get("title") or ""))
    if value == "no category":
        return not item.get("kuairec_categories")
    return False


class FeedError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


# ------------------------------------------------------------------ values
def exact(value, *, signed=False, field="value"):
    """A value as a 5-place decimal string. Raises FeedError outside [MIN_VALUE, MAX_VALUE] (sign allowed if signed)."""
    try:
        d = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise FeedError(f"{field} must be a number, got {value!r}.") from None
    if not d.is_finite():
        raise FeedError(f"{field} must be finite.")
    q = d.quantize(PLACES, rounding=ROUND_HALF_EVEN)
    if q != d:
        raise FeedError(f"{field} {value} has more than 5 decimal places; the smallest step is 0.00001.")
    if d < 0 and not signed:
        raise FeedError(f"{field} must be positive.")
    if not MIN_VALUE <= abs(d) <= MAX_VALUE:
        raise FeedError(f"{field} must be between 0.00001 and 1 in size, got {value}.")
    return f"{q:.5f}"


def num(text):
    return float(Decimal(text))


def target_text(t):
    if t["kind"] == "item":
        return f"item {t['value']}"
    return f"{KIND_WORDS[t['kind']]} '{t['value']}'"


def change_text(c):
    op = c["op"]
    exc = ""
    if c.get("except"):
        exc = " except " + ", ".join(target_text(e) for e in c["except"])
    if op == "adjust":
        v = Decimal(c["value"])
        return f"{'Show more' if v > 0 else 'Show less'} {'+' if v > 0 else ''}{c['value']}: {target_text(c['target'])}{exc}"
    if op == "item":
        return f"Thumbs {c['direction']} {'+' if c['direction'] == 'up' else '-'}{c['weight']}: item {c['item_id']}"
    if op == "hide":
        return f"Hide: {target_text(c['target'])}{exc}"
    if op == "only":
        return "Show only: " + " or ".join(target_text(t) for t in c["targets"]) + exc
    if op == "place":
        return f"Place item {c['item_id']} at #{c['position']}"
    if op == "count":
        lim = []
        if c.get("min") is not None:
            lim.append(f"at least {c['min']}")
        if c.get("max") is not None:
            lim.append(f"at most {c['max']}")
        return f"In the first {c['within']}: {' and '.join(lim)} of {target_text(c['target'])}{exc}"
    if op == "sort":
        return {"score": "Sort by score (ranker plus changes)", "ranker": "Sort by the ranker's score only",
                "newest": "Sort the items added to the demo catalogue first, newest first (KuaiRec items have no date)"}[c["by"]]
    if op == "define":
        n = len(c.get('members', []))
        return f"New category '{c['label']}' ({n} {'member' if n == 1 else 'members'})"
    if op == "add_item":
        joins = c["item"].get("your_categories") or []
        return f"Add item '{c['item']['title']}' to the demo catalogue" + (
            f" (in your {'category' if len(joins) == 1 else 'categories'} " + ", ".join(f"'{x}'" for x in joins) + ")" if joins else "")
    if op == "revoke":
        return f"Remove applied change: {c.get('revoked_text') or c['change_id']}"
    if op == "watch":
        t = c["then"]
        act = (f"place it at #{t['position']}" if t["op"] == "place" else "hide it" if t["op"] == "hide"
               else f"{'raise' if Decimal(t['value']) > 0 else 'lower'} its score by {abs(Decimal(t['value'])):.5f}")
        return f"Rule for later demo arrivals with {target_text(c['target'])}: {act}"
    return op


# ------------------------------------------------------------------ validation (both routes)
def _target(t, known, *, allow_item=True):
    if not isinstance(t, dict) or t.get("kind") not in KINDS or t.get("value") in (None, ""):
        raise FeedError(f"A target needs a kind ({', '.join(KINDS)}) and a value, got {t!r}.")
    if set(t) - {"kind", "value"}:
        raise FeedError(f"A target is a kind and a value only; {', '.join(sorted(set(t) - {'kind', 'value'}))} is not supported.")
    kind = t["kind"]
    if kind == "item":
        if not allow_item:
            raise FeedError("This change takes a label, not an item.")
        try:
            value = int(t["value"])
        except (TypeError, ValueError):
            raise FeedError(f"Item id {t['value']!r} is not a number.") from None
        if value not in known["items"]:
            raise FeedError(f"Item {value} is not in the catalogue.")
        return {"kind": "item", "value": value}
    value = str(t["value"])
    if (kind, value) not in known["labels"]:
        raise FeedError(f"{KIND_WORDS[kind].capitalize()} '{value}' does not exist. Search the labels, or create a category first.")
    return {"kind": kind, "value": value}


def _int(v, field, lo, hi):
    if isinstance(v, bool):
        raise FeedError(f"{field} must be a whole number.")
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise FeedError(f"{field} must be a whole number.") from None
    if str(v).strip() not in (str(n), f"{n}.0") and not isinstance(v, int):
        raise FeedError(f"{field} must be a whole number.")
    if not lo <= n <= hi:
        raise FeedError(f"{field} must be between {lo} and {hi}.")
    return n


EXPECT_KINDS = ("count", "rank", "keep", "eligible", "gone", "unsupported")
EXPECT_KEYS = ("what", "target", "within", "min", "max", "item_id", "max_rank", "min_rank", "keep", "says", "define_id",
               "new_item", "why")
EFFECT_VALUES = (0.01, 0.02, 0.05, 0.1, 0.15, 0.2, 0.3, 0.4, 0.6, 0.8, 1.0)


def clean_expect(raw):
    """What a language request asks for, as checks of the computed feed (never changes): count, rank, keep, eligible."""
    out = []
    for e in (raw or [])[:12]:
        if isinstance(e, dict) and e.get("what") in EXPECT_KINDS:
            out.append({k: e[k] for k in EXPECT_KEYS if e.get(k) is not None})
    return out


def used_words(d):
    """Why a used draft cannot be changed: it was applied, or discarded (or replaced by a fresh start)."""
    if d.get("discarded"):
        return "This draft was discarded, so it cannot be changed or applied. Nothing changed."
    if d.get("recomputed"):
        return "This draft was recomputed into a new draft, so it cannot be changed or applied. Nothing changed."
    return "This draft was already applied. Nothing changed."


def bind_expect(d, expect):
    """The request's checks, bound to the draft: "new:N" becomes the N-th new item's id (numbered over the whole draft),
    and a check on one of the draft's new categories names that category's define change, so it follows renames."""
    news = [c["item"]["item_id"] for c in d["changes"] if c["op"] == "add_item"]
    defs = {c["label"]: c["id"] for c in d["changes"] if c["op"] == "define"}
    out = []
    for e in clean_expect(expect):
        e = dict(e)
        iid = e.get("item_id")
        if isinstance(iid, str) and iid.startswith("new:"):
            try:
                n = int(iid[4:])
                e["item_id"] = news[n - 1] if n >= 1 else None
            except (ValueError, IndexError):
                e["item_id"] = None
            e["new_item"] = True
        t = e.get("target")
        if isinstance(t, dict) and t.get("kind") == "custom" and t.get("value") in defs and not e.get("define_id"):
            e["define_id"] = defs[t["value"]]
        out.append(e)
    return out


class _Budget(Exception):
    pass


UNKNOWN = "unknown"


def _solve_counts(rows, fixed, rules, match, budget=40000):
    """Count rules together: the order closest to the current one (placed items where they are) in which every rule
    is met, or None if none exists (or the search is too large). Position by position, the best-ranked remaining item
    is taken whose kind still lets every rule be met; items it passes over follow in their order."""
    if not rules or not rows:
        return None
    W = min(max(c["within"] for c in rules), len(rows))
    R = len(rules)
    ks = [min(c["within"], len(rows)) for c in rules]
    fixed_pos = {i: rows[i] for i in range(W) if rows[i]["item_id"] in fixed}
    free = [r for r in rows if r["item_id"] not in fixed]
    order = {id(r): n for n, r in enumerate(rows)}
    sig = lambda r: tuple(bool(match[c["id"]](r)) for c in rules)
    pools = {}
    for r in free:
        pool = pools.setdefault(sig(r), [])
        if len(pool) < W:
            pool.append(r)
    types = list(pools)
    fsig = {i: sig(r) for i, r in fixed_pos.items()}
    memo, nodes = {}, [0]

    def ok_at(i, cnt):
        for j, c in enumerate(rules):
            if c.get("max") is not None and cnt[j] > c["max"]:
                return False
            if c.get("min") is not None and i <= ks[j] and cnt[j] + (ks[j] - i) < c["min"]:
                return False
        return True

    def step(i, cnt, sg):
        return tuple(cnt[j] + (1 if sg[j] and i < ks[j] else 0) for j in range(R))

    def feasible(i, used, cnt):
        if i == W:
            return True
        key = (i, used, cnt)
        if key in memo:
            return memo[key]
        nodes[0] += 1
        if nodes[0] > budget:
            raise _Budget()
        res = False
        if i in fixed_pos:
            c2 = step(i, cnt, fsig[i])
            res = ok_at(i + 1, c2) and feasible(i + 1, used, c2)
        else:
            for t, sg in enumerate(types):
                if used[t] < len(pools[sg]):
                    c2 = step(i, cnt, sg)
                    if ok_at(i + 1, c2) and feasible(i + 1, used[:t] + (used[t] + 1,) + used[t + 1:], c2):
                        res = True
                        break
        memo[key] = res
        return res

    try:
        used, cnt = tuple(0 for _ in types), tuple(0 for _ in rules)
        if not feasible(0, used, cnt):
            return None
        chosen = []
        for i in range(W):
            if i in fixed_pos:
                chosen.append(fixed_pos[i])
                cnt = step(i, cnt, fsig[i])
                continue
            cands = sorted((t for t, sg in enumerate(types) if used[t] < len(pools[sg])),
                           key=lambda t: order[id(pools[types[t]][used[t]])])
            for t in cands:
                c2 = step(i, cnt, types[t])
                u2 = used[:t] + (used[t] + 1,) + used[t + 1:]
                if ok_at(i + 1, c2) and feasible(i + 1, u2, c2):
                    chosen.append(pools[types[t]][used[t]])
                    used, cnt = u2, c2
                    break
            else:
                return None
    except _Budget:
        return UNKNOWN                   # too large to search: not a proof that the rules conflict
    taken = {id(r) for r in chosen}
    tail_fixed = {i: rows[i] for i in range(W, len(rows)) if rows[i]["item_id"] in fixed}
    tail_free = iter([r for r in rows if id(r) not in taken and r["item_id"] not in fixed])
    return chosen + [tail_fixed[i] if i in tail_fixed else next(tail_free) for i in range(W, len(rows))]


class _DryRun(Exception):
    """A follow-up tried without keeping it (the planner's repair and check rounds)."""


def validate(change, known, *, dials=None, pending_labels=(), pending_items=()):
    """One change from either route, checked and normalized. ``known`` = {"items": set, "labels": set}."""
    if not isinstance(change, dict) or change.get("op") not in OPS:
        raise FeedError(f"Unknown change {change.get('op') if isinstance(change, dict) else change!r}.")
    known = {"items": set(known["items"]) | set(pending_items),
             "labels": set(known["labels"]) | {("custom", l) for l in pending_labels}}
    op = change["op"]
    out = {"op": op}
    allowed = OP_FIELDS[op] | BOOKKEEPING | {"op"}
    unknown = sorted(k for k, v in change.items() if k not in allowed and v is not None and v != [])
    if unknown and op != "add_item":          # add_item says it in its own words below
        raise FeedError(f"'{op}' does not take {', '.join(unknown)}. Nothing was changed.")
    exc = change.get("except") or []
    if exc and op not in ("adjust", "hide", "only", "count"):
        raise FeedError(f"'{op}' does not take exceptions.")
    if op in ("adjust", "hide", "only", "count"):
        out["except"] = [_target(e, known) for e in exc][:200]
    if op == "revoke":
        cid = change.get("change_id")
        if not isinstance(cid, str) or not cid:
            raise FeedError("A removal names the id of an applied change (change_id).")
        out["change_id"] = cid
    elif op == "adjust":
        out["target"] = _target(change.get("target"), known, allow_item=False)
        out["value"] = exact(change.get("value"), signed=True)
    elif op == "item":
        out["item_id"] = _target({"kind": "item", "value": change.get("item_id")}, known)["value"]
        if change.get("direction") not in ("up", "down"):
            raise FeedError("Thumbs direction must be up or down.")
        out["direction"] = change["direction"]
        default = (dials or DEFAULT_DIALS)["like_weight" if out["direction"] == "up" else "dislike_weight"]
        out["weight"] = exact(change.get("weight") if change.get("weight") not in (None, "") else default, field="weight")
    elif op == "hide":
        out["target"] = _target(change.get("target"), known)
    elif op == "only":
        targets = change.get("targets") or ([change["target"]] if change.get("target") else [])
        if not targets:
            raise FeedError("Show only needs at least one label.")
        out["targets"] = [_target(t, known) for t in targets][:1000]
    elif op == "place":
        out["item_id"] = _target({"kind": "item", "value": change.get("item_id")}, known)["value"]
        out["position"] = _int(change.get("position"), "Position", 1, MAX_POSITION)
    elif op == "count":
        out["target"] = _target(change.get("target"), known, allow_item=False)
        out["within"] = _int(change.get("within", FEED_SIZE), "Within", 1, MAX_POSITION)
        for k in ("min", "max"):
            v = change.get(k)
            out[k] = None if v in (None, "") else _int(v, k.capitalize(), 0, out["within"])
        if out["min"] is None and out["max"] is None:
            raise FeedError("A count target needs a minimum, a maximum or both.")
        if out["min"] is not None and out["max"] is not None and out["min"] > out["max"]:
            raise FeedError("The minimum is larger than the maximum.")
    elif op == "sort":
        if change.get("by") not in SORTS:
            raise FeedError(f"Sort must be one of {', '.join(SORTS)}.")
        out["by"] = change["by"]
    elif op == "define":
        label = str(change.get("label") or "").strip()
        if not 1 <= len(label) <= 80:
            raise FeedError("A category needs a label of 1 to 80 characters.")
        if ("custom", label) in known["labels"] and label not in pending_labels:
            raise FeedError(f"You already have a category called '{label}'.")
        if any(k == label for (kind, k) in known["labels"] if kind == "category"):
            raise FeedError(f"KuaiRec already has a category '{label}'. Use it, or choose another label.")
        out["label"] = label
        out["definition"] = str(change.get("definition") or "").strip()[:1200]
        if not out["definition"]:
            raise FeedError("A category needs a definition.")
        members = []
        for m in change.get("members") or []:
            iid = m.get("item_id") if isinstance(m, dict) else m
            if isinstance(m, dict) and set(m) - {"item_id", "quote", "field", "reason", "check"}:
                raise FeedError(f"A category member is an item id (with an optional quote, field and reason); "
                                f"{', '.join(sorted(set(m) - {'item_id', 'quote', 'field', 'reason', 'check'}))} is not supported.")
            iid = _target({"kind": "item", "value": iid}, known)["value"]
            members.append({"item_id": iid, **({k: m.get(k) for k in ("quote", "field", "reason") if isinstance(m, dict) and m.get(k)})})
        out["members"] = sorted({m["item_id"]: m for m in members}.values(), key=lambda m: m["item_id"])
        out["classified"] = bool(change.get("classified", bool(members)))
    elif op == "add_item":
        stray = sorted(k for k, v in change.items() if k not in ADD_ITEM_CHANGE_KEYS and v is not None)
        if stray:
            raise FeedError(f"A new item is a title and a description only; {', '.join(stray)} is not supported. "
                            "Nothing was changed.")
        item = change.get("item") or {}
        extra = sorted(set(item) - ITEM_KEYS) if isinstance(item, dict) else []
        if extra:
            raise FeedError(f"A new item is a title and a description only (and optional KuaiRec categories and tags); "
                            f"{', '.join(extra)} is not supported. Nothing was changed.")
        title = str(item.get("title") or "").strip()
        if not 1 <= len(title) <= 120:
            raise FeedError("A new item needs a title of 1 to 120 characters.")
        # "categories" from a request; "kuairec_categories" when a stored item comes back (edit, rebase): both kept
        cats = [str(c) for c in (item.get("categories") if item.get("categories") is not None else item.get("kuairec_categories")) or []]
        for c in cats:
            if ("category", c) not in known["labels"]:
                raise FeedError(f"KuaiRec category '{c}' does not exist.")
        if not isinstance(item.get("item_id"), int):
            raise FeedError("A new item has no id: add it again.")
        out["item"] = {"item_id": item["item_id"], "title": title,
                       "caption": str(item.get("description") or item.get("caption") or "").strip()[:1000],
                       "kuairec_categories": cats, "tags": [str(t)[:60] for t in item.get("tags") or []][:12],
                       "origin": "added by you"}       # set by the app: a request cannot claim KuaiRec origin
        # one of the person's applied categories the new item joins (a new category of the same draft gets it as a member)
        mine = [str(x) for x in item.get("your_categories") or [] if ("custom", str(x)) in known["labels"]
                and str(x) not in pending_labels]
        if mine:
            out["item"]["your_categories"] = sorted(set(mine))
    elif op == "watch":
        out["target"] = _target(change.get("target"), known, allow_item=False)
        if out["target"]["kind"] == "custom":
            raise FeedError("A rule for later arrivals needs a KuaiRec category, tag or feature: your own categories are "
                            "fixed lists of items, so a new arrival is never judged against them. Nothing was changed.")
        then = dict(change.get("then") or {})
        own = {"adjust": ("op", "value"), "place": ("op", "position"), "hide": ("op",)}.get(then.get("op"), ("op", "value", "position"))
        stray = sorted(k for k, v in then.items() if k not in own and v is not None)
        if stray:
            raise FeedError(f"A watch's action is an op with a value or a position only; {', '.join(stray)} is not supported.")
        if then.get("op") not in ("adjust", "place", "hide"):
            raise FeedError("A watch applies an adjust, a place or a hide to each matching arrival.")
        if then["op"] == "adjust":
            then = {"op": "adjust", "value": exact(then.get("value"), signed=True)}
        elif then["op"] == "place":
            then = {"op": "place", "position": _int(then.get("position"), "Position", 1, MAX_POSITION)}
        else:
            then = {"op": "hide"}
        out["then"] = then
    out["text"] = change_text(out)
    return out


# ------------------------------------------------------------------ matching and the policy
def carries(item, target, custom):
    kind, value = target["kind"], target["value"]
    if kind == "item":
        return item["item_id"] == value
    if kind == "feature":
        return value in item.get("feature_ids", [])
    if kind == "category":
        return value in item.get("kuairec_categories", [])
    if kind == "tag":
        return value in item.get("tags", [])
    if kind == "missing":
        return missing(item, value)
    if kind == "custom":
        entry = custom.get(value)
        return bool(entry) and item["item_id"] in entry["member_ids"]
    return False


def _excepted(item, change, custom):
    return any(carries(item, e, custom) for e in change.get("except") or [])


def rank(base, items, changes, custom, *, feed_size=FEED_SIZE, arrival_order=None):
    """The deterministic policy. ``base``: item_id -> normalized ranker score (float). Returns a dict with every
    eligible item in order (``rows``: item_id, score, base, hits), ``hidden`` ids and ``notes`` on infeasible
    count/place targets. Exact arithmetic: score changes are summed as decimals, then converted once."""
    notes = []
    adj = {}
    hits = {}
    for c in changes:
        if c["op"] == "adjust":
            for iid, item in items.items():
                if carries(item, c["target"], custom) and not _excepted(item, c, custom):
                    adj[iid] = adj.get(iid, Decimal(0)) + Decimal(c["value"])
                    hits.setdefault(iid, []).append(c["id"])
        elif c["op"] == "item" and c["item_id"] in items:
            w = Decimal(c["weight"]) * (1 if c["direction"] == "up" else -1)
            adj[c["item_id"]] = adj.get(c["item_id"], Decimal(0)) + w
            hits.setdefault(c["item_id"], []).append(c["id"])
    hidden = set()
    only_changes = [c for c in changes if c["op"] == "only"]
    for iid, item in items.items():
        for c in changes:
            if c["op"] == "hide" and carries(item, c["target"], custom) and not _excepted(item, c, custom):
                hidden.add(iid)
                hits.setdefault(iid, []).append(c["id"])
        for c in only_changes:
            if not (any(carries(item, t, custom) for t in c["targets"]) or _excepted(item, c, custom)):
                hidden.add(iid)
            else:
                hits.setdefault(iid, []).append(c["id"])
    sort = next((c["by"] for c in reversed(changes) if c["op"] == "sort"), "score")
    rows = []
    for iid in items:
        if iid in hidden or iid not in base:
            continue
        b = base[iid]
        s = float(Decimal(repr(b)) + adj.get(iid, Decimal(0))) if iid in adj else b
        rows.append({"item_id": iid, "base": b, "score": s, "hits": hits.get(iid, [])})
    if sort == "ranker":
        rows.sort(key=lambda r: (-r["base"], r["item_id"]))
    elif sort == "newest":
        order = {iid: n for n, iid in enumerate(arrival_order or [])}
        rows.sort(key=lambda r: (0 if r["item_id"] in order else 1, -order.get(r["item_id"], 0), -r["score"], r["item_id"]))
    else:
        rows.sort(key=lambda r: (-r["score"], r["item_id"]))
    # exact placement first; later place changes win a position conflict
    by_pos, where = {}, {}
    for c in changes:                      # in order: a later place change wins its item and its position
        if c["op"] != "place":
            continue
        if c["item_id"] in where:
            old = where.pop(c["item_id"])
            if by_pos.get(old["position"]) is old:
                del by_pos[old["position"]]
            notes.append(f"{c['text']}: item {c['item_id']} was also placed at #{old['position']}; the later change wins.")
        if c["position"] in by_pos:
            loser = by_pos[c["position"]]
            where.pop(loser["item_id"], None)
            notes.append(f"{c['text']}: position #{c['position']} was also asked for item {loser['item_id']}; the later change wins.")
        by_pos[c["position"]] = c
        where[c["item_id"]] = c
    pinned = []
    for pos in sorted(by_pos):
        c = by_pos[pos]
        row = next((r for r in rows if r["item_id"] == c["item_id"]), None)
        if row is None:
            notes.append(f"{c['text']}: the item is not eligible (another change hides it), so it is not placed.")
            continue
        pinned.append((pos, row))
    for _, row in pinned:
        rows.remove(row)
    for pos, row in pinned:
        if pos - 1 > len(rows):
            notes.append(f"Place item {row['item_id']} at #{pos}: only {len(rows) + 1} items are eligible; it is placed last.")
        rows.insert(min(pos - 1, len(rows)), row)
        row.setdefault("hits", []).append(by_pos[pos]["id"])
        row["placed"] = pos
    # count targets after placement: placed items keep their ranks; the other slots of the window are swapped
    fixed = {r["item_id"] for r in rows if r.get("placed")}

    def resort(k):
        if sort != "score":
            return
        free = [i for i in range(k) if rows[i]["item_id"] not in fixed and not needed(rows[i])]
        ordered = sorted((rows[i] for i in free), key=lambda r: (-r["score"], r["item_id"]))
        for i, r in zip(free, ordered):
            rows[i] = r

    def promote(r, victim, k):
        """Bring r into the first k in victim's place; victim goes just below the first k (not to r's old rank), and
        everything else keeps its order. Placed items keep their exact positions."""
        fixed_pos = {i: row for i, row in enumerate(rows) if row["item_id"] in fixed}
        free = [row for row in rows if row["item_id"] not in fixed]
        free.remove(r)
        free[free.index(victim)] = r
        free.insert(sum(1 for i in range(k) if i not in fixed_pos), victim)
        it = iter(free)
        rows[:] = [fixed_pos[i] if i in fixed_pos else next(it) for i in range(len(fixed_pos) + len(free))]

    done = []          # count rules already met: their items in their first N are not pushed out by a later rule

    counts = [c for c in changes if c["op"] == "count"]
    rule_match = {c["id"]: (lambda r, c=c: carries(items[r["item_id"]], c["target"], custom) and not _excepted(items[r["item_id"]], c, custom))
                  for c in counts}

    def breaks_max(r, c0):
        """Bringing r into the first N of c0 would put another rule over its maximum."""
        for c in counts:
            if c is c0 or c.get("max") is None or not rule_match[c["id"]](r):
                continue
            k = min(c["within"], len(rows))
            if sum(1 for x in rows[:k] if rule_match[c["id"]](x)) >= c["max"]:
                return True
        return False

    def helps_min(r, c0):
        for c in counts:
            if c is not c0 and c.get("min") is not None and rule_match[c["id"]](r):
                return True
        return False

    def needed(v):
        for pc, pk, pm in done:
            if any(v is r for r in rows[:pk]) and pm(v) and pc.get("min") is not None and sum(1 for r in rows[:pk] if pm(r)) <= pc["min"]:
                return True
        return False

    conflict = set()
    solved = _solve_counts(rows, fixed, counts, rule_match) if counts else None
    unknown = solved == UNKNOWN
    if unknown:
        solved = None
    dropped = []
    if solved is None and not unknown and 1 < len(counts) <= 6:
        import itertools
        for n_drop in range(1, len(counts)):
            for out in sorted(itertools.combinations(range(len(counts)), n_drop), key=lambda o: [-i for i in o]):  # later rules go first
                keep = [c for i, c in enumerate(counts) if i not in out]
                solved = _solve_counts(rows, fixed, keep, rule_match)
                if solved == UNKNOWN:
                    solved, unknown = None, True
                    break
                if solved is not None:
                    dropped = [counts[i] for i in out]
                    break
            if unknown:
                break
            if solved is not None:
                break
        conflict = set()
        for c in (dropped if solved is not None else []):
            alone = _solve_counts(rows, fixed, [c], rule_match)
            if alone is not None and alone != UNKNOWN:      # possible on its own: the other rules are the reason
                conflict.add(c["id"])
    if solved is not None:              # every count rule met together, as close to the ranking as possible
        kept = [c for c in counts if c not in dropped]
        for c, k in ((c, min(c["within"], len(rows))) for c in kept):
            before, now = {r["item_id"] for r in rows[:k]}, {r["item_id"] for r in solved[:k]}
            m = rule_match[c["id"]]
            alt = _solve_counts(rows, fixed, [x for x in kept if x is not c], rule_match, budget=5000) if len(kept) > 1 else rows
            if alt not in (None, UNKNOWN):      # the same rules without this one: what differs is this rule's doing
                without = {r["item_id"] for r in alt[:k]}
                for r in solved:
                    if r["item_id"] in now - without or r["item_id"] in without - now:
                        r.setdefault("moved_by", []).append(c["id"])
                continue
            over = c.get("max") is not None and sum(1 for r in rows[:k] if m(r)) > c["max"]    # F7: only if it was over
            brought = any(m(r) for r in solved if r["item_id"] in now - before)
            for r in solved:
                entered, left = r["item_id"] in now - before, r["item_id"] in before - now
                if entered and m(r) and c.get("min") is not None or left and (m(r) and over or brought and c.get("min") is not None):
                    r.setdefault("moved_by", []).append(c["id"])
        rows[:] = solved
        for c in kept:                       # the kept rules are protected while the dropped ones are filled
            done.append((c, min(c["within"], len(rows)), rule_match[c["id"]]))
    greedy = dropped if solved is not None else [c for c in changes if c["op"] == "count"] * (2 if len(counts) > 1 else 1)
    for c in greedy:   # fallback: rule by rule (also the dropped rules, as far as they fit)
        k = min(c["within"], len(rows))
        match = lambda r, c=c: carries(items[r["item_id"]], c["target"], custom) and not _excepted(items[r["item_id"]], c, custom)
        inside = [r for r in rows[:k] if match(r)]
        if c.get("min") is not None and len(inside) < c["min"]:
            need = c["min"] - len(inside)
            outside = sorted([r for r in rows[k:] if match(r) and r["item_id"] not in fixed
                              and not (solved is not None and breaks_max(r, c))],      # a kept rule's maximum holds
                             key=lambda r: breaks_max(r, c))[:need]            # stable: rank order otherwise
            moved = 0
            for r in outside:
                victim = next((v for v in reversed(rows[:k]) if not match(v) and v["item_id"] not in fixed and not needed(v)), None)
                if victim is None:
                    break
                promote(r, victim, k)
                r.setdefault("moved_by", []).append(c["id"])
                victim.setdefault("moved_by", []).append(c["id"])
                moved += 1
            if len(inside) + moved < c["min"] and c["id"] not in conflict and not any(n.startswith(c["text"]) for n in notes):
                notes.append(f"{c['text']}: only {len(inside) + moved} can be shown" + (
                    ": the app could not search every order of these count rules in time, so it applied them one by one."
                    if unknown else " (eligible items with the label, slots not taken by placed items, and room left by the "
                    "other count rules)."))
            resort(k)
        inside = [r for r in rows[:k] if match(r)]
        if c.get("max") is not None and len(inside) > c["max"]:
            surplus = [r for r in inside if r["item_id"] not in fixed and not needed(r)][::-1][:len(inside) - c["max"]]
            fill = sorted([r for r in rows[k:] if not match(r) and r["item_id"] not in fixed],
                          key=lambda r: (breaks_max(r, c), not helps_min(r, c)))[:len(surplus)]
            for r, f in zip(surplus, fill):
                promote(f, r, k)
                r.setdefault("moved_by", []).append(c["id"])
                f.setdefault("moved_by", []).append(c["id"])
            left = len([r for r in rows[:k] if match(r)])
            if left > c["max"] and c["id"] not in conflict and not any(n.startswith(c["text"]) for n in notes):
                notes.append(f"{c['text']}: {left} remain (placed items, other count rules, or not enough other eligible items).")
            resort(k)
        done.append((c, k, match))
    for c in changes:
        if c["op"] != "count":
            continue
        k = min(c["within"], len(rows))
        n = sum(1 for r in rows[:k] if carries(items[r["item_id"]], c["target"], custom) and not _excepted(items[r["item_id"]], c, custom))
        unmet = (c.get("min") is not None and n < c["min"]) or (c.get("max") is not None and n > c["max"])
        if unmet and c["id"] in (conflict if solved is not None else set()) and not any(note.startswith(c["text"]) for note in notes):
            notes.append(f"{c['text']}: not met in full ({n} in the first {k}): it cannot be met together with the other "
                         "count rules and the placed items; the most rules that fit together are met, and this one as far "
                         "as it can be.")
        if unmet and not any(note.startswith(c["text"]) for note in notes):
            notes.append(f"{c['text']}: not met ({n} in the first {k}); " + (
                "the app could not search every order of these count rules in time, so they were applied one by one."
                if unknown else "another change conflicts with it."))
    notes[:] = list(dict.fromkeys(notes))
    # thumbs on an item that another change hides
    for c in changes:
        if c["op"] == "item" and c["item_id"] in hidden:
            notes.append(f"{c['text']}: the item is hidden by another change, so the thumbs has no effect.")
    return {"rows": rows, "hidden": sorted(hidden), "notes": notes, "sort": sort}


# ------------------------------------------------------------------ per-user state
class UserFeed:
    def __init__(self, dials=None):
        self.changes = []           # applied changes (each with id, source, text)
        self.custom = {}            # label -> {"label", "definition", "member_ids" set, "members" [..]}
        self.added = {}             # item_id -> item (demo catalogue: items the person added, later arrivals)
        self.arrivals = []          # demo item ids in the order they were added (your items and replay arrivals)
        self.watch_log = []
        self.dials = dict(dials or DEFAULT_DIALS)
        self.memory = []            # accepted corrections
        self.history = []           # snapshots for Undo
        self.drafts = {}
        self.version = 0
        self.log = []
        self.id_counter = 0         # demo item ids are never reused, not even after Undo, Discard or Reset
        self.history_rev = 0        # changes on every Undo-able step: an Undo names the step it expects to undo
        self.latest_draft = None    # the last draft a language request made (found again after a reload)
        self.pending_question = None  # the model's open question, kept until answered
        self.last_language_error = None  # why the last language request failed (shown after a reload)


def _snapshot(u, label="a change"):
    return {**copy.deepcopy({"changes": u.changes, "custom": u.custom, "added": u.added, "arrivals": u.arrivals,
                             "watch_log": u.watch_log, "dials": u.dials, "memory": u.memory}), "label": label}


def _push(u, snap):
    u.history.append(snap)
    u.history_rev += 1


# a removal or lowering that touches none of the first SEEN_WINDOW items of the feed is named in the preview facts
# (CHECK_PROMPT in feed_llm.py says "first 50": keep the two equal; a test checks it)
SEEN_WINDOW = 50
UNSEEN_MAX_PARTS = 20     # at most this many parts are tested for the note (one feed computation each)
UNSEEN_MAX_WORK = 1000    # and at most this many (tested parts x changes, each weighted by its targets and exceptions)


class FeedStore:
    """All feed-control state of this server, one record per user. Thread-safe. Nothing here calls a model."""

    def __init__(self, catalog, *, scorer, users, feed_size=FEED_SIZE, replay=None, test_items=None):
        self.catalog = catalog
        self.scorer = scorer
        self.users = users
        self.feed_size = feed_size
        self.replay = list(replay or [])            # offline later-arrival replay (demo catalogue, invented items)
        self.test_items = test_items or {}          # user_id -> held-out next item (relevance for HR@1, NDCG@10)
        self._lock = threading.RLock()
        self._ulocks = {}
        self._state, self._scores = {}, {}
        self._labels = None

    # ---- base data
    def _lk(self, user_id):
        """One lock per user: a heavy computation for one user never holds up another (the global lock only guards
        the shared tables, briefly)."""
        with self._lock:
            return self._ulocks.setdefault(user_id, threading.RLock())

    def user(self, user_id):
        if user_id not in self.users:
            raise FeedError("Unknown user.", 404)
        with self._lock:
            return self._state.setdefault(user_id, UserFeed())

    def base_scores(self, user_id):
        from feedctrl.controls import normalize_scores
        with self._lock:
            if user_id not in self._scores:
                raw = self.scorer(user_id)
                ids = sorted(raw)
                self._scores[user_id] = dict(zip(ids, normalize_scores([float(raw[i]) for i in ids])))
            return self._scores[user_id]

    def cold_score(self, user_id):
        return statistics.median(self.base_scores(user_id).values())

    def items_for(self, u, extra=None):
        return {**self.catalog, **u.added, **(extra or {})}

    def label_counts(self, u, extra_items=None, extra_custom=None):
        counts = Counter()
        for it in self.items_for(u, extra_items).values():
            counts.update(("feature", v) for v in it.get("feature_ids", []))
            counts.update(("category", v) for v in it.get("kuairec_categories", []))
            counts.update(("tag", v) for v in it.get("tags", []))
        for label, e in {**u.custom, **(extra_custom or {})}.items():
            counts[("custom", label)] = len(e["member_ids"])
        for value in MISSING_LABELS:
            counts[("missing", value)] = sum(1 for it in self.items_for(u, extra_items).values() if missing(it, value))
        return counts

    def known(self, u):
        return {"items": set(self.items_for(u)), "labels": set(self.label_counts(u))}

    def search(self, user_id, q, limit=50, kinds=None, draft_id=None):
        """Labels of every source together (feature IDs, categories, tags, your categories), then matching items.
        With an open draft, its new categories and new items are found too (they can be used in the same draft)."""
        u = self.user(user_id)
        q = (q or "").strip().casefold()
        d = u.drafts.get(draft_id) if draft_id else None
        pend_custom, pend_items = self._draft_effects(u, d) if d and not d["used"] else ({}, {})
        pend_custom = {k: v for k, v in pend_custom.items() if k not in u.custom}
        counts = self.label_counts(u, extra_items=pend_items, extra_custom=pend_custom)
        labels = []
        for (kind, value), n in counts.items():
            if kinds and kind not in kinds:
                continue
            v = value.casefold()
            if not q or q in v:
                score = (0 if v == q else 1 if v.startswith(q) else 2, -n, value)
                labels.append((score, {"kind": kind, "value": value, "items": n,
                                       **({"definition": {**u.custom, **pend_custom}[value]["definition"]} if kind == "custom" else {}),
                                       **({"in_draft": True} if kind == "custom" and value in pend_custom else {})}))
        labels.sort(key=lambda x: x[0])
        items = []
        if q and (not kinds or "item" in kinds):
            pool = self.items_for(u, pend_items)
            exact = [i for i in pool if str(i) == q]            # an item id typed in full comes first
            for iid, it in [(i, pool[i]) for i in exact] + [(i, it) for i, it in pool.items() if i not in exact]:
                text = " ".join([str(iid), it.get("title", ""), it.get("caption", ""), *it.get("tags", [])]).casefold()
                if q in text:
                    items.append({"item_id": iid, "title": it.get("title") or it.get("caption", "")[:60],
                                  "categories": it.get("kuairec_categories", []), "origin": it.get("origin", "kuairec"),
                                  **({"in_draft": True} if iid in pend_items else {})})
                    if len(items) >= limit:
                        break
        return {"labels": [l for _, l in labels[:limit]], "items": items}

    # ---- feed

    def compute(self, user_id, u, changes, *, custom=None, added=None, limit=None, dials=None):
        items = self.items_for(u, added)
        base = dict(self.base_scores(user_id))
        cold = self.cold_score(user_id)
        for iid in items:
            if iid not in base:
                base[iid] = cold
        custom = custom if custom is not None else u.custom
        res = rank(base, items, changes, custom, feed_size=self.feed_size,
                   arrival_order=list(u.arrivals) + [i for i in (added or {}) if i not in u.arrivals])
        limit = limit or self.feed_size
        by_id = {c["id"]: c for c in changes}
        cards = []
        for n, r in enumerate(res["rows"][:limit], 1):
            it = items[r["item_id"]]
            cards.append({"item_id": r["item_id"], "rank": n, "title": it.get("title", ""), "caption": it.get("caption", ""),
                          "categories": it.get("kuairec_categories", []), "tags": it.get("tags", [])[:6],
                          "origin": it.get("origin", "kuairec"),
                          "your_categories": sorted(lab for lab, e in custom.items() if r["item_id"] in e.get("member_ids", set())),
                          "base": r["base"], "score": r["score"], "placed": r.get("placed"),
                          "changes": [by_id[h]["text"] for h in dict.fromkeys(r["hits"]) if h in by_id]
                                     + [f"Moved by the rule '{by_id[h]['text']}'" for h in dict.fromkeys(r.get("moved_by", []))
                                        if h in by_id and h not in r["hits"]]})
        return {"items": cards, "ranked_ids": [r["item_id"] for r in res["rows"]],
                "scores": {r["item_id"]: r["score"] for r in res["rows"]},
                "eligible": len(res["rows"]), "catalogue": len(items), "hidden": len(res["hidden"]),
                "notes": res["notes"], "sort": res["sort"],
                "moved_by": {r["item_id"]: list(dict.fromkeys(r["moved_by"])) for r in res["rows"] if r.get("moved_by")}}

    def feed(self, user_id):
        u = self.user(user_id)
        with self._lk(user_id):
            return self.compute(user_id, u, u.changes)

    def ranking(self, user_id, *, draft_id=None, side="applied", offset=0, limit=50, find=None):
        """Full Feed: one page of the complete ranking (every eligible item) from the same ``compute`` as the top ten,
        so rank n here is rank n there. ``side``: "applied" (the live feed), or for an open draft "before"/"after".
        ``find``: an item id; the page that holds it is returned (or a note that the item is not eligible). Read-only."""
        u = self.user(user_id)
        if side not in ("applied", "before", "after"):
            raise FeedError("Side must be applied, before or after.")
        if side != "applied" and not draft_id:
            raise FeedError("A draft is required for the before or after side.")
        limit = max(1, min(int(limit), 500))
        with self._lk(user_id):
            if side == "after":
                d = self.draft(user_id, draft_id)[1]
                custom, added = self._draft_effects(u, d)
                changes = self._policy_with(u, d)
            else:
                custom, added, changes = None, None, u.changes
            full = self.compute(user_id, u, changes, custom=custom, added=added, limit=1)
            ids = full["ranked_ids"]
            note = None
            if find not in (None, ""):
                try:
                    fid = int(find)
                except (TypeError, ValueError):
                    raise FeedError("Item id must be a whole number.") from None
                if fid in ids:
                    offset = (ids.index(fid) // limit) * limit
                else:
                    note = (f"Item {fid} is not in the catalogue." if fid not in self.items_for(u, added)
                            else f"Item {fid} is hidden by a change, so it has no rank.")
            offset = max(0, min(int(offset), max(0, len(ids) - 1) // limit * limit))
            page = self.compute(user_id, u, changes, custom=custom, added=added, limit=offset + limit)
            return {"side": side, "version": u.version, "offset": offset, "limit": limit, "eligible": page["eligible"],
                    "catalogue": page["catalogue"], "hidden": page["hidden"], "items": page["items"][offset:],
                    "notes": page["notes"], "find_note": note}

    def day_one(self, user_id):
        """The ranker's feed for this user with no change: the starting point and its category mix."""
        self.user(user_id)                  # 404 for an unknown user
        u = UserFeed()
        f = self.compute(user_id, u, [])
        mix = Counter(c for it in f["items"] for c in it["categories"][:1])
        return {"items": f["items"], "eligible": f["eligible"], "mix": dict(mix.most_common())}

    # ---- drafts
    def new_draft(self, user_id, changes, *, source, request=None, assumptions=(), alternatives=(), notes=(),
                  calls=(), proposal=None, parent=None, base_version=None, expect=None):
        """Validate every change and store a draft. Nothing is applied. ``base_version`` is the feed version the
        changes were made for (for a language request: when the request started), so a feed changed meanwhile shows
        the draft as stale."""
        u = self.user(user_id)
        with self._lk(user_id):
            draft = {"draft_id": secrets.token_urlsafe(10), "rev": 0, "base_version": u.version if base_version is None else base_version, "request": request,
                     "changes": [], "assumptions": list(assumptions), "alternatives": list(alternatives),
                     "notes": list(notes), "calls": list(calls), "proposal": proposal, "created": time.time(),
                     "source": source, "parent": parent, "used": False, "expect": []}
            self._extend(user_id, u, draft, changes, source)
            draft["expect"] = bind_expect(draft, expect)
            self._check_draft(u, draft)
            u.drafts[draft["draft_id"]] = draft
            return self.preview(user_id, draft["draft_id"])

    def _extend(self, user_id, u, draft, changes, source, keep_ids=False, numbering="batch"):
        if not isinstance(changes, list):
            raise FeedError("Changes must be a list.")
        if len(draft["changes"]) + len(changes) > MAX_CHANGES:
            raise FeedError(f"A draft holds at most {MAX_CHANGES:,} changes. Split the request.", 413)
        # First give every item this batch adds its id, so that "new:1" (the first of them) can be used anywhere in the
        # batch, before or after the add: a place, a thumbs, a hide of that item, an exception, or a category member.
        drafted = [c["item"]["item_id"] for c in draft["changes"] if c["op"] == "add_item"]
        raws, batch_new = [], []
        for ch in changes:
            raw = dict(ch)
            if raw.get("op") == "add_item":
                raw["item"] = dict(raw.get("item") or {})
                raw["item"]["your_categories"] = [str(x) for x in raw["item"].get("your_categories") or []]
                old = raw["item"].get("item_id")
                if not (keep_ids and isinstance(old, int) and old not in self.items_for(u) and old not in drafted + batch_new):
                    raw["item"]["item_id"] = self.next_item_id(u)
                batch_new.append(raw["item"]["item_id"])
            raws.append(raw)

        # "new:N": by default the N-th item this batch adds; in a model follow-up (numbering="draft") the N-th new item
        # of the whole draft, counting the draft's own new items first (the model sees them as new:1, new:2, ...).
        order = (drafted + batch_new) if numbering == "draft" else batch_new

        def resolve(ref):
            if isinstance(ref, str) and ref.split(":")[0] == "new":
                try:
                    n = int(ref.split(":")[1])
                    if n < 1:
                        raise IndexError
                    return order[n - 1]
                except (IndexError, ValueError):
                    raise FeedError(f"'{ref}' refers to a new item that is not in this draft or request "
                                    f"(it has {len(order)} new item{'s' if len(order) != 1 else ''}).") from None
            return ref

        def resolve_target(t):
            return {**t, "value": resolve(t.get("value"))} if isinstance(t, dict) and t.get("kind") == "item" else t

        for ch, raw in zip(changes, raws):
            pending_labels = [c["label"] for c in draft["changes"] if c["op"] == "define"]
            pending_items = drafted + batch_new
            if "item_id" in raw:
                raw["item_id"] = resolve(raw["item_id"])
            for k in ("target",):
                if k in raw:
                    raw[k] = resolve_target(raw[k])
            for k in ("targets", "except"):
                if isinstance(raw.get(k), list):
                    raw[k] = [resolve_target(t) for t in raw[k]]
            if raw.get("op") == "define" and isinstance(raw.get("members"), list):
                raw["members"] = [({**m, "item_id": resolve(m.get("item_id"))} if isinstance(m, dict) else resolve(m)) for m in raw["members"]]
            v = validate(raw, self.known(u), dials=u.dials, pending_labels=pending_labels, pending_items=pending_items)
            if v["op"] == "revoke":
                applied = next((c for c in u.changes if c["id"] == v["change_id"]), None)
                if applied is None:
                    raise FeedError(f"Change '{v['change_id']}' is not applied, so it cannot be removed.")
                if any(c["op"] == "revoke" and c["change_id"] == v["change_id"] for c in draft["changes"]):
                    raise FeedError("This draft already removes that change.")
                v["revoked_text"] = applied["text"]
                v["text"] = change_text(v)
            v["id"] = secrets.token_hex(4)
            v["source"] = ch.get("source") or source
            v["proposed"] = copy.deepcopy({k: v[k] for k in v if k not in ("id", "source", "text")})
            v["edited"] = False
            # only the fields the model itself gave (not a value the app filled in, such as a dial default)
            v["model_keys"] = ([k for k in v["proposed"] if k in CORRECTABLE and ch.get(k) not in (None, [], "")]
                               if v["source"] == "model" else [])
            for k in ("why", "assumption", "matches_note"):
                if ch.get(k):
                    v[k] = str(ch[k])[:400]
            # Saved on Apply: "remember" keeps the change as a lasting preference; "keep_correction" (default on) saves
            # the person's edit of a model value. Both are shown in the draft and can be switched off.
            asked = bool(ch.get("remember")) and v["op"] not in ("add_item", "revoke")
            if v["source"] == "model":      # a suggestion: saved only if the person ticks it (opt-in)
                v["remember"], v["suggest_remember"] = False, asked
            else:
                v["remember"] = asked
            v["keep_correction"] = ch.get("keep_correction") is True      # opt-in: saved only when the person ticks it
            if ch.get("replaces_memory") and v["source"] != "model":
                v["replaces_memory"] = str(ch["replaces_memory"])[:16]
                if any(c.get("replaces_memory") == v["replaces_memory"] for c in draft["changes"]):
                    raise FeedError("This saved preference is already drafted again in this draft. Nothing was changed.")
            if v["op"] == "add_item" and isinstance(ch.get("was"), int) and v["source"] != "model":
                v["was"] = ch["was"]          # this item recreates an earlier added item (for "Draft it again")
                v["item"]["was"] = ch["was"]
            draft["changes"].append(v)
        # A new item that names one of the draft's new categories becomes a member of it (both orders work).
        for c in [c for c in draft["changes"] if c["op"] == "add_item" and c["item"].get("item_id") in batch_new]:
            raw = next((r for r in raws if r.get("op") == "add_item" and r["item"].get("item_id") == c["item"]["item_id"]), None)
            for label in (raw or {}).get("item", {}).get("your_categories", []):
                d = next((x for x in draft["changes"] if x["op"] == "define" and x["label"] == label), None)
                if d is None and label in u.custom:
                    continue                      # one of the person's applied categories: joined on Apply
                if d is None:
                    raise FeedError(f"'{label}' is not a new category in this draft. Make it in the same draft, or pick it "
                                    "from the category's member search.")
                if all(m["item_id"] != c["item"]["item_id"] for m in d["members"]):
                    d["members"] = sorted(d["members"] + [{"item_id": c["item"]["item_id"], "reason": "added with the item"}],
                                          key=lambda m: (0, m["item_id"]) if isinstance(m["item_id"], int) else (1, str(m["item_id"])))
                    d["text"] = change_text(d)

    def next_item_id(self, u):
        """A fresh demo item id for this user. A counter, so an id is never given to two items."""
        u.id_counter = max(u.id_counter, max((i - NEW_ITEM_BASE for i in u.added), default=0)) + 1
        return NEW_ITEM_BASE + u.id_counter

    def draft(self, user_id, draft_id):
        u = self.user(user_id)
        d = u.drafts.get(draft_id)
        if not d:
            raise FeedError("This draft is no longer available. Make the change again.", 404)
        return u, d

    def edit_draft(self, user_id, draft_id, *, change_id=None, values=None, remove=None, add=None, note=None):
        """Edit one change (exact values), remove one, or add more. The rest of the draft is kept."""
        u, d = self.draft(user_id, draft_id)
        with self._lk(user_id):
            if d["used"]:
                raise FeedError(used_words(d), 409)
            if d["base_version"] != u.version and (add or change_id or remove):
                raise FeedError("This draft is out of date (the feed changed). Recompute it on the current feed, or "
                                "discard it, before changing it. Nothing was changed.", 409)
            before, rev = copy.deepcopy(d["changes"]), d.get("rev", 0)
            try:
                return self._edit(user_id, u, d, draft_id, change_id, values, remove, add, note)
            except Exception:
                d["changes"], d["rev"] = before, rev     # all or nothing: a failed edit leaves the draft as it was
                raise

    @staticmethod
    def _resolve_new_refs(d, values):
        """An edit of a model follow-up may point at a new item by "new:N" (the N-th new item of the draft)."""
        order = [c["item"]["item_id"] for c in d["changes"] if c["op"] == "add_item"]

        def r(ref):
            if isinstance(ref, str) and ref.split(":")[0] == "new":
                try:
                    n = int(ref.split(":")[1])
                    if n < 1:
                        raise IndexError
                    return order[n - 1]
                except (IndexError, ValueError):
                    raise FeedError(f"'{ref}' refers to a new item that is not in this draft "
                                    f"(it has {len(order)} new item{'s' if len(order) != 1 else ''}).") from None
            return ref
        rt = lambda t: {**t, "value": r(t.get("value"))} if isinstance(t, dict) and t.get("kind") == "item" else t
        out = dict(values)
        if "item_id" in out:
            out["item_id"] = r(out["item_id"])
        if "target" in out:
            out["target"] = rt(out["target"])
        for k in ("targets", "except"):
            if isinstance(out.get(k), list):
                out[k] = [rt(t) for t in out[k]]
        if isinstance(out.get("members"), list):
            out["members"] = [({**m, "item_id": r(m.get("item_id"))} if isinstance(m, dict) else r(m)) for m in out["members"]]
        return out

    def revise_draft(self, user_id, draft_id, *, edits=(), removes=(), add=None, meta=None, expect_rev=None, dry_run=False):
        """A follow-up revision as one step: every edit, removal and addition succeeds, or the draft (its changes,
        message, notes and readings) is left exactly as it was. `meta(d)` updates the draft's words after the edits."""
        u, d = self.draft(user_id, draft_id)
        with self._lk(user_id):
            self.check_revisable(u, d)
            if expect_rev is not None and d.get("rev", 0) != expect_rev:
                raise FeedError("The draft was changed while the model was answering (perhaps in another tab).", 409)
            saved, counter = copy.deepcopy(d), u.id_counter
            try:
                at_start = {c["id"] for c in d["changes"]}
                snap = {c["id"]: copy.deepcopy(c) for c in d["changes"]}     # every change before this follow-up
                edits = [{**e, "values": dict(e.get("values") or {})} for e in edits]
                removes, add = list(removes), list(add or [])
                # A removal that names an applied change (not a change of this draft): if the draft removes that applied
                # change (a revoke), the person no longer wants it removed, so the revoke goes; otherwise the person wants
                # the applied change gone, which is a revoke of it.
                applied = {c["id"] for c in u.changes}
                for rid in list(removes):
                    if rid in at_start or rid not in applied:
                        continue
                    rv = next((c for c in d["changes"] if c["op"] == "revoke" and c["change_id"] == rid), None)
                    removes.remove(rid)
                    if rv:
                        removes.append(rv["id"])
                    elif not any(a.get("op") == "revoke" and a.get("change_id") == rid for a in add):
                        add.append({"op": "revoke", "change_id": rid, "source": "model",
                                    "why": "Removes this applied change, as the follow-up asks."})
                # "Remove the category and add it again, redefined" keeps what uses it: it is an edit of that category.
                for rid in list(removes):
                    old = next((c for c in d["changes"] if c["id"] == rid and c["op"] == "define"), None)
                    again = next((a for a in add if old and a.get("op") == "define" and a.get("label") == old["label"]), None)
                    if again:
                        removes.remove(rid)
                        add.remove(again)
                        vals = {k: again[k] for k in ("definition", "members") if again.get(k) is not None}
                        edits.append({"change_id": rid, "values": vals, "note": "Redefined by the model after your follow-up."})
                suggested = set()
                for e in edits:
                    if e["values"].pop("remember", None):
                        suggested.add(e.get("change_id"))
                    e["values"].pop("keep_correction", None)       # only the person saves a correction
                for e in edits:
                    if not e.get("change_id"):
                        raise FeedError("The revision edits a change without naming it.")
                    if e["change_id"] not in at_start:
                        raise FeedError(f"The revision edits change '{e['change_id']}', which is not in the draft.", 409)
                # Renames first (an addition may use the new name), then additions (an edit may use what they add),
                # then the other edits and the removals. Renames go through a temporary name each, so two categories
                # can swap names; the whole draft is checked once they are all made.
                renames = [e for e in edits if "label" in e["values"]]
                for n, e in enumerate(renames):
                    self._edit(user_id, u, d, draft_id, e["change_id"], {"label": f"(renaming {n + 1})"}, None, None,
                               None, check=False)
                for e in renames:
                    self._edit(user_id, u, d, draft_id, e["change_id"], {"label": e["values"].pop("label")}, None, None,
                               e.get("note") or "Renamed by the model after your follow-up.", check=False)
                if renames:
                    self._check_draft(u, d)
                added_ids, lost_text = set(), {}
                if add:        # so the edits below can use a category or item this follow-up adds
                    before_ids = {c["id"] for c in d["changes"]}
                    self._edit(user_id, u, d, draft_id, None, None, None, add, None, numbering="draft")
                    added_ids = {c["id"] for c in d["changes"]} - before_ids
                    lost_text.update({c["id"]: c for c in d["changes"] if c["id"] in added_ids})
                    add = None
                for e in edits:
                    old = snap[e["change_id"]]
                    if e["values"] or e not in renames:
                        self._edit(user_id, u, d, draft_id, e["change_id"], self._resolve_new_refs(d, e["values"]), None, None,
                                   e.get("note") or "Revised by the model after your follow-up.")
                for e in {x["change_id"]: x for x in edits}.values():
                    old = snap[e["change_id"]]
                    old_vals = {k: copy.deepcopy(old.get(k)) for k in old["proposed"]}
                    old_why = old.get("why")
                    c = next((c for c in d["changes"] if c["id"] == e["change_id"]), None)
                    if c is None:
                        continue                 # reported below: an edited change may not disappear silently
                    moved = [k for k in c["proposed"] if c.get(k) != old_vals.get(k)]
                    if moved:
                        # What the model changed is the model's proposal now (not the person's correction); a value
                        # the person corrected and the model left alone stays the person's correction, and a value the
                        # person set by hand that the model never proposed is never counted as a correction.
                        for k in moved:
                            c["proposed"][k] = copy.deepcopy(c.get(k))
                        c["model_keys"] = sorted((set(_mkeys(old) if old else []) | set(moved)) & CORRECTABLE)
                        if old.get("source") != "model":
                            # the model revised the person's own change: it is the model's now, but the person's own
                            # earlier values were never a model proposal, so none is shown as "edited by you"
                            for k in c["proposed"]:
                                c["proposed"][k] = copy.deepcopy(c.get(k))
                            c["model_keys"] = sorted(set(moved) & CORRECTABLE)
                        c["source"] = "model"
                        c["edited"] = _edited(c)
                    else:                       # the model's edit changed nothing: the change stays as it was
                        c["why"] = old_why
                for rid in removes:
                    if rid not in at_start:
                        raise FeedError(f"The revision removes change '{rid}', which is not in the draft or among the "
                                        "applied changes.", 409)
                    # a change already removed with the item it depends on (an earlier removal) is simply gone
                    if any(c["id"] == rid for c in d["changes"]):
                        self._edit(user_id, u, d, draft_id, None, None, rid, None, None)
                # Nothing this follow-up adds or edits may disappear without being asked to (for example a change on a
                # category the same follow-up removes): the whole follow-up is refused, saying what conflicts.
                kept = {c["id"] for c in d["changes"]}
                lost = [cid for cid in sorted(at_start | added_ids) if cid not in kept and cid not in removes]
                if lost:
                    gone = next((c for c in saved["changes"] if c["id"] in lost), None) or lost_text.get(lost[0])
                    what = (gone or {}).get("text") or "a change it adds"
                    raise FeedError(f"The follow-up would drop '{what}' without naming it, because it removes what that "
                                    "change uses, so the change would be dropped. Name it among the removals if it should "
                                    "go, or keep what it uses.")
                for c in d["changes"]:
                    if c["id"] in suggested and c["op"] not in ("add_item", "revoke") and not c.get("remember"):
                        c["suggest_remember"] = True
                if dry_run:
                    raise _DryRun(copy.deepcopy(d["changes"]))
                if meta:
                    meta(d)
                d["rev"] = d.get("rev", 0) + 1
                return self.preview(user_id, draft_id)
            except _DryRun as dry:
                d.clear()
                d.update(saved)
                u.id_counter = counter
                return dry.args[0]
            except Exception:
                d.clear()
                d.update(saved)              # same dict object, so every holder sees the restored draft
                u.id_counter = counter
                raise

    def check_revisable(self, u, d):
        """A follow-up revises only an open, current draft (the page hides Revise otherwise; the API says why)."""
        if d.get("discarded"):
            raise FeedError("That draft was discarded, so it cannot be revised. Nothing was changed; send the request "
                            "again on its own to start a new draft.", 409)
        if d["used"]:
            raise FeedError("That draft was already applied (or recomputed into a new draft), so it cannot be revised. "
                            "Nothing was changed; send the request again on its own to start a new draft.", 409)
        if d["base_version"] != u.version:
            raise FeedError("This draft is out of date (the feed changed). Recompute it on the current feed, or discard "
                            "it, before revising it. Nothing was changed.", 409)

    def _edit(self, user_id, u, d, draft_id, change_id, values, remove, add, note, check=True, numbering="batch"):
        with self._lk(user_id):
            d["rev"] = d.get("rev", 0) + 1     # every edit is a new revision: a page showing an older one cannot Apply it
            if remove:
                gone = next((c for c in d["changes"] if c["id"] == remove), None)
                if gone is None:
                    raise FeedError("That change is not in the draft.", 404)
                before_ids = {c["id"]: c["text"] for c in d["changes"]}
                d["changes"] = [c for c in d["changes"] if c["id"] != remove]
                if gone and gone["op"] == "add_item":     # the removed item leaves the draft entirely
                    nid = gone["item"]["item_id"]
                    refers = lambda c: (c.get("item_id") == nid or (c.get("target") or {}).get("value") == nid and (c.get("target") or {}).get("kind") == "item")
                    d["changes"] = [c for c in d["changes"] if not (c["op"] in ("place", "item", "hide") and refers(c))]
                    for c in d["changes"]:
                        it = lambda t: isinstance(t, dict) and t.get("kind") == "item" and t.get("value") == nid
                        if c["op"] == "define" and any(m["item_id"] == nid for m in c["members"]):
                            _strip(c, "members", lambda m: isinstance(m, dict) and m.get("item_id") == nid)
                            c["text"] = change_text(c)
                        if c.get("except") and any(it(e) for e in c["except"]):
                            _strip(c, "except", it)
                            c["text"] = change_text(c)
                        if c["op"] == "only" and any(it(t) for t in c["targets"]):
                            _strip(c, "targets", it)
                            c["text"] = change_text(c) if c["targets"] else c["text"]
                    d["changes"] = [c for c in d["changes"] if not (c["op"] == "only" and not c["targets"])]
                if gone and gone["op"] == "define" and gone["label"] not in u.custom:   # a category new in this draft
                    lab = gone["label"]
                    is_it = lambda t: isinstance(t, dict) and t.get("kind") == "custom" and t.get("value") == lab
                    d["changes"] = [c for c in d["changes"] if not is_it(c.get("target"))]
                    for c in d["changes"]:
                        if c["op"] == "only" and any(is_it(t) for t in c["targets"]):
                            _strip(c, "targets", is_it)
                            c["text"] = change_text(c) if c["targets"] else c["text"]
                        if c.get("except") and any(is_it(e) for e in c["except"]):
                            _strip(c, "except", is_it)
                            c["text"] = change_text(c)
                    d["changes"] = [c for c in d["changes"] if not (c["op"] == "only" and not c["targets"])]
                went = [t for i, t in before_ids.items() if i != remove and i not in {c["id"] for c in d["changes"]}]
                if went:
                    d["notes"] = list(d["notes"]) + [f"Removed together with '{gone['text']}' (they used it): " + "; ".join(went)]
            if change_id:
                c = next((c for c in d["changes"] if c["id"] == change_id), None)
                if c is None:
                    raise FeedError("That change is not in the draft.", 404)
                values = dict(values or {})
                if values.get("op", c["op"]) != c["op"]:
                    raise FeedError("A change's type cannot be edited. Remove it and add a new change.")
                for k in ("id", "source", "text", "proposed", "edited", "why", "assumption", "matches_note", "report", "model_keys", "suggest_remember"):
                    values.pop(k, None)
                flags = {k: bool(values.pop(k)) for k in ("remember", "keep_correction") if k in values}
                if flags.get("remember") and c["op"] in ("add_item", "revoke"):
                    raise FeedError("A new item or a removal is not saved as a lasting preference.")
                if flags and not values:      # only a saving choice changed: the change itself stays as it is
                    c.update(flags)
                    return self.preview(user_id, draft_id)
                merged = {k: v for k, v in c.items() if k not in ("id", "source", "text", "proposed", "edited", "model_keys")}
                if "item" in values and not isinstance(values["item"], dict):
                    raise FeedError("A new item is edited by its title and description, for example {\"item\": {\"title\": \"...\"}}.")
                if c["op"] == "add_item" and isinstance(values.get("item"), dict):
                    bad = sorted(set(values["item"]) & {"item_id", "your_categories", "origin"})
                    if bad:
                        raise FeedError(f"A new item's {', '.join(bad)} cannot be edited; edit its title and description, "
                                        "or remove it and add it again.")
                    upd = {("caption" if k == "description" else k): v for k, v in values.pop("item").items() if k != "item_id"}
                    merged["item"] = {**c["item"], **upd, "item_id": c["item"]["item_id"]}
                    merged["item"]["description"] = merged["item"].get("caption", "")
                merged.update(values)
                others = [x for x in d["changes"] if x["id"] != change_id]
                v = validate(merged, self.known(u), dials=u.dials,
                             pending_labels=[x["label"] for x in others if x["op"] == "define"],
                             pending_items=[x["item"]["item_id"] for x in others if x["op"] == "add_item"])
                if c["op"] == "revoke":         # a removal edited to another applied change gets a new removal's checks
                    target = next((x for x in u.changes if x["id"] == v["change_id"]), None)
                    if target is None:
                        raise FeedError(f"Change '{v['change_id']}' is not applied, so it cannot be removed. Nothing was changed.")
                    if any(x["op"] == "revoke" and x["change_id"] == v["change_id"] for x in others):
                        raise FeedError("This draft already removes that change. Nothing was changed.")
                    v["revoked_text"] = target["text"]
                    v["text"] = change_text(v)
                v.update(id=c["id"], source=c["source"], proposed=c["proposed"], model_keys=_mkeys(c),
                         **{k: c[k] for k in ("why", "assumption", "matches_note", "remember", "keep_correction") if k in c})
                v.update(flags)
                changed = {k: v.get(k) for k in c["proposed"]} != {k: c.get(k) for k in c["proposed"]}
                if changed:      # the old reason and assumption described the old value
                    v.pop("assumption", None)
                    v["why"] = note or "Edited by you."
                v["edited"] = _edited(v)
                d["changes"][d["changes"].index(c)] = v
                if c["op"] == "define" and v["label"] != c["label"]:      # renamed: its uses follow the new name
                    old_l, new_l = c["label"], v["label"]
                    ren = lambda t: {**t, "value": new_l} if isinstance(t, dict) and t.get("kind") == "custom" and t.get("value") == old_l else t
                    for x in d["changes"]:
                        if x is v:
                            continue
                        touched = False
                        for rec in (x, x.get("proposed") or {}):      # the change and its record of the proposal
                            if isinstance(rec.get("target"), dict) and ren(rec["target"]) != rec["target"]:
                                rec["target"] = ren(rec["target"]); touched = True
                            for key in ("targets", "except"):
                                if isinstance(rec.get(key), list) and any(ren(t) != t for t in rec[key]):
                                    rec[key] = [ren(t) for t in rec[key]]; touched = True
                        if touched:
                            x["text"] = change_text(x)
                if c["op"] == "define" and "members" in values and values["members"] != c["members"]:
                    v.pop("report", None)                 # the earlier check described the earlier members
                    v.pop("matches_note", None)
                    if v["members"] and all(m.get("quote") for m in v["members"]):
                        v["matches_note"] = (f"Members: {len(v['members'])} item{'' if len(v['members']) == 1 else 's'} found for this definition, each with a "
                                             "quote from the item.")
                if c["op"] == "define" and v["definition"] != c["definition"] and "members" not in values:
                    # the members were chosen (and checked) for the earlier definition: say so, keep nothing claiming
                    # they were confirmed for this one
                    v["members"] = [{"item_id": m["item_id"]} for m in v["members"]]
                    v.pop("report", None)
                    v["matches_note"] = ("The members were chosen for the earlier definition and have not been checked "
                                         "against this one; review them.")
            if add:
                self._extend(user_id, u, d, add, "manual", numbering=numbering)
            if check:
                self._check_draft(u, d)
                return self.preview(user_id, draft_id)
            return None

    def _check_draft(self, u, d):
        """The draft as a whole: no two new categories with one name, and every change refers only to categories and
        items that exist (in the catalogue, the person's categories, or this draft). Raises; the caller restores."""
        if sum(1 for c in d["changes"] if c["op"] == "count") > MAX_COUNT_RULES:
            raise FeedError(f"A draft holds at most {MAX_COUNT_RULES} count rules (more makes the feed slow to compute). "
                            "Nothing was changed.")
        labels = [c["label"] for c in d["changes"] if c["op"] == "define"]
        dup = sorted({x for x in labels if labels.count(x) > 1})
        if dup:
            raise FeedError(f"Two new categories in this draft are both called '{dup[0]}'. Give one of them another name. "
                            "Nothing was changed.")
        custom = set(u.custom) | set(labels)
        items = set(self.items_for(u)) | {c["item"]["item_id"] for c in d["changes"] if c["op"] == "add_item"}
        for c in d["changes"]:
            for t in [c.get("target")] + list(c.get("targets") or []) + list(c.get("except") or []):
                if isinstance(t, dict) and t.get("kind") == "custom" and t.get("value") not in custom:
                    raise FeedError(f"A change in this draft uses category '{t['value']}', which is no longer in the draft "
                                    "or your categories. Nothing was changed.")
                if isinstance(t, dict) and t.get("kind") == "item" and t.get("value") not in items:
                    raise FeedError(f"A change in this draft uses item {t['value']}, which is no longer in the draft or the "
                                    "catalogue. Nothing was changed.")
            if c["op"] in ("place", "item") and c.get("item_id") not in items:
                raise FeedError(f"A change in this draft uses item {c.get('item_id')}, which is no longer in the draft or "
                                "the catalogue. Nothing was changed.")
            if c["op"] == "define" and any(m["item_id"] not in items for m in c["members"]):
                raise FeedError(f"Category '{c['label']}' lists an item that is no longer in the draft or the catalogue. "
                                "Nothing was changed.")

    def _draft_effects(self, u, d):
        custom = dict(u.custom)
        added = {}
        if d.get("used"):           # applied (already in the live state) or discarded: nothing of its own to add
            return custom, added
        for c in d["changes"]:
            if c["op"] == "define":
                custom[c["label"]] = {"label": c["label"], "definition": c["definition"], "members": c["members"],
                                      "member_ids": {m["item_id"] for m in c["members"]}}
            if c["op"] == "add_item":
                added[c["item"]["item_id"]] = c["item"]
                for lab in c["item"].get("your_categories") or []:
                    if lab in custom:             # the new item joins one of the person's categories
                        e = custom[lab]
                        custom[lab] = {**e, "members": list(e.get("members") or []) + [{"item_id": c["item"]["item_id"], "reason": "added with the item"}],
                                       "member_ids": set(e["member_ids"]) | {c["item"]["item_id"]}}
        return custom, added

    def _policy_with(self, u, d):
        """The applied changes with this draft: its removals taken out, its ranking changes added. A draft already
        applied is part of the applied changes: its after side is the applied feed (never counted twice)."""
        if d["used"]:
            return list(u.changes)
        gone = {c["change_id"] for c in d["changes"] if c["op"] == "revoke"}
        return [c for c in u.changes if c["id"] not in gone] + [c for c in d["changes"] if c["op"] not in NO_FEED_EFFECT]

    def preview(self, user_id, draft_id):
        """Feed before and after the draft. Changes no applied state."""
        u, d = self.draft(user_id, draft_id)
        with self._lk(user_id):
            custom, added = self._draft_effects(u, d)
            before = self.compute(user_id, u, u.changes)
            after = self.compute(user_id, u, self._policy_with(u, d), custom=custom, added=added)
            items = self.items_for(u, added)
            affected = []
            for c in d["changes"]:
                ids = self._affected_ids(c, items, custom)
                if c["op"] == "count":       # what the rule moved in or out, and its items in its first N
                    first = set(after["ranked_ids"][:c["within"]])
                    ids = sorted({i for i in ids if i in first} | {i for i, hs in after.get("moved_by", {}).items() if c["id"] in hs})
                if c["op"] == "revoke":      # what the removed change acted on
                    gone = next((x for x in u.changes if x["id"] == c["change_id"]), None)
                    ids = self._affected_ids(gone, self.items_for(u), u.custom) if gone else []
                moves = []
                pos_b = {i: n for n, i in enumerate(before["ranked_ids"], 1)}
                pos_a = {i: n for n, i in enumerate(after["ranked_ids"], 1)}
                for iid in ids:
                    b, a = pos_b.get(iid), pos_a.get(iid)
                    moves.append({"item_id": iid, "rank_before": b, "rank_after": a,
                                  "score_before": before["scores"].get(iid), "score_after": after["scores"].get(iid)})
                moves.sort(key=lambda m: (m["rank_after"] or 10**9, m["rank_before"] or 10**9))
                affected.append({"change_id": c["id"], "count": len(ids), "moves": moves[:60],
                                 "unmoved": sum(1 for m in moves if m["rank_before"] == m["rank_after"] and m["rank_before"])})
            bset, aset = before["ranked_ids"][:self.feed_size], after["ranked_ids"][:self.feed_size]
            return {**{k: v for k, v in d.items() if k not in ("used",)},
                    "changes": [{**c, "correctable": [k for k in _mkeys(c) if c.get(k) != (c.get("proposed") or {}).get(k)]}
                                for c in d["changes"]],
                    "stale": d["base_version"] != u.version, "used": d["used"], "will_save": [] if d["used"] else self.to_save(d),
                    "will_forget": [] if d["used"] else [{"change": m["change"], "id": m["id"]} for m in self.to_forget(u, d)],
                    "applicable": bool(d["changes"]) and not d["used"] and after["eligible"] > 0,
                    "empty": not d["used"] and after["eligible"] == 0,
                    "before": {k: before[k] for k in ("items", "eligible", "catalogue", "notes")},
                    "after": {k: after[k] for k in ("items", "eligible", "catalogue", "notes")},
                    "entered": [i for i in aset if i not in bset], "left": [i for i in bset if i not in aset],
                    "affected": affected, "goal_checks": (gc := self._goal_checks(d, before, after, items, custom)),
                    "facts": self._facts(d, before, after, items, u, gc,
                                         self._unseen_removals(user_id, u, d, before, after, items, custom, added),
                                         self._hide_effects(u, d, items, custom)),
                    "titles": self._titles(d, affected, items)}

    def _unseen_removals(self, user_id, u, d, before, after, items, custom, added):
        """Removal or lowering parts (on a label, not an item) that change nothing the person sees (devC T10: a narrow
        label chosen for a broader kind). Each part is compared with the same draft without that part, so a revoke or
        another part of the same draft is taken into account. "unseen": its items are none of the first SEEN_WINDOW
        with or without the part; "already_out": none of its items would be in the feed even without the part (other
        changes hide or exclude them). An applied or discarded draft has nothing of its own to name."""
        if d["used"]:
            return []
        policy, out, cands = self._policy_with(u, d), [], []
        shown = set(after["ranked_ids"][:SEEN_WINDOW]) | set(before["ranked_ids"][:SEEN_WINDOW])   # in sight now or after
        hides = [(x, set(self._affected_ids(x, items, custom))) for x in policy
                 if x["op"] == "hide" and (x.get("target") or {}).get("kind") != "item"]
        covered = []                     # devG T01: "hide fan-made clips" inside an existing "hide gossip"
        for c in d["changes"]:
            if c["op"] != "hide" or (c.get("target") or {}).get("kind") == "item":
                continue
            ids = set(self._affected_ids(c, items, custom))
            other = set().union(*[s for x, s in hides if x is not c and s != ids] or [set()])   # equal parts: neither
            if ids and ids <= other:
                covered.append(c)
                out.append({"change": c["text"], "why": "already_out", "source": c.get("source"), "c": c})
        for c in d["changes"]:
            if any(c is x for x in covered):
                continue
            if not (c["op"] == "hide" or c["op"] == "adjust" and str(c.get("value", "")).startswith("-")) \
                    or (c.get("target") or {}).get("kind") == "item":
                continue
            ids = set(self._affected_ids(c, items, custom))
            if ids and not ids & shown:  # no item ("0 items match"), or one in sight now or after the draft: never named
                cands.append((c, ids))
        weight = sum(1 + len(x.get("targets") or []) + len(x.get("except") or []) for x in policy)
        if len(cands) > UNSEEN_MAX_PARTS or len(cands) * weight > UNSEEN_MAX_WORK \
                or any(x["op"] == "count" for x in policy):
            # one feed computation per candidate, each over every change (count rules cost far more and can reorder
            # the first SEEN_WINDOW through items further down): such drafts get no note rather than a slow or false one
            return []
        for c, ids in cands:
            without = self.compute(user_id, u, [x for x in policy if x is not c], custom=custom, added=added)["ranked_ids"]
            if without[:SEEN_WINDOW] != after["ranked_ids"][:SEEN_WINDOW]:
                continue                 # the part changes what is in sight, whatever its own items do
            if not ids & set(without) and without == after["ranked_ids"]:
                out.append({"change": c["text"], "why": "already_out", "source": c.get("source"), "c": c})
            elif not ids & set(without[:SEEN_WINDOW]):
                out.append({"change": c["text"], "why": "unseen", "source": c.get("source"), "c": c})
        if len(out) > 1 and not all(any(r["c"] is x for x in covered) for r in out):
            # parts that overlap can matter together: then none is named
            named = [r["c"] for r in out]
            rest = self.compute(user_id, u, [x for x in policy if not any(x is c for c in named)], custom=custom,
                                added=added)["ranked_ids"]
            out_ids = set().union(*(ids for c, ids in cands if any(r["c"] is c and r["why"] == "already_out" for r in out)))
            if rest[:SEEN_WINDOW] != after["ranked_ids"][:SEEN_WINDOW] or out_ids & set(rest):
                return []
        return [{k: v for k, v in r.items() if k != "c"} for r in out]

    def _hide_effects(self, u, d, items, custom):
        """Per label hide of the draft: items it matches, and items it newly removes, i.e. that no other hide or
        "only" rule (in this draft or applied) already removes, with their first categories. Delegation review M6:
        "covers 5 sports videos not under Exercise" when only 1 was new."""
        if d["used"]:
            return []
        policy = self._policy_with(u, d)
        removers = [(x, set(self._affected_ids(x, items, custom))) for x in policy
                    if x["op"] in ("hide", "only")]
        out = []
        for c in d["changes"]:
            if c["op"] != "hide" or (c.get("target") or {}).get("kind") == "item":
                continue
            ids = set(self._affected_ids(c, items, custom))
            others = set().union(*[s for x, s in removers if x is not c] or [set()])
            new = ids - others
            cats = {}
            for i in new:
                k = ((items.get(i) or {}).get("kuairec_categories") or ["(no category)"])[0]
                cats[k] = cats.get(k, 0) + 1
            out.append({"change": c["text"], "matches": len(ids), "newly_removed": len(new),
                        "newly_removed_by_first_category": dict(sorted(cats.items(), key=lambda kv: -kv[1]))})
        return out

    def _same_title(self, iid):
        """Other catalogue items with the same title as item ``iid`` (normalised: case and spacing), i.e. other uploads
        of what a person would call the same video (devD T09: two uploads of one cat clip)."""
        if not hasattr(self, "_title_index"):
            idx = {}
            for i, it in self.catalog.items():
                key = " ".join(str(it.get("title") or "").lower().split())
                if len(key) >= 20:
                    idx.setdefault(key, []).append(i)
            self._title_index = idx
        it = self.catalog.get(iid) or {}
        key = " ".join(str(it.get("title") or "").lower().split())
        cap = lambda x: " ".join(str(x.get("caption") or "").lower().split())[:20]
        return [i for i in self._title_index.get(key, []) if i != iid and cap(self.catalog[i]) == cap(it)] \
            if len(key) >= 20 else []

    def _duplicates(self, d, after):
        """Each item a placement or single-item change acts on that has other uploads with the same title, where those
        uploads are not acted on by the draft, with their ranks after the draft."""
        pos = {i: n for n, i in enumerate(after["ranked_ids"], 1)}
        acted = set(self._titles(d, [], self.catalog))      # every item the draft names (place, hide, except, members)
        out = []
        for c in d["changes"]:
            iid = c.get("item_id")
            if c["op"] in ("place", "item") and isinstance(iid, int):
                others = [i for i in self._same_title(iid) if i not in acted]
                if others:
                    out.append({"item_id": iid, "change": c["text"],
                                "same_title": [{"item_id": i, "rank_after": pos.get(i)} for i in others]})
        return out

    def _unseen_payload(self, rs, before, items):
        """For the model's check step: removals that change nothing in sight, and the labels the first SEEN_WINDOW
        items carry, so a broader label can be offered from what is really there."""
        out = {"unseen_removals": [r["change"] for r in rs if r["why"] == "unseen"],
               "already_out_removals": [r["change"] for r in rs if r["why"] == "already_out"]}
        if out["unseen_removals"]:
            n = Counter((k, v) for i in before["ranked_ids"][:SEEN_WINDOW] for k, vs in
                        (("category", items[i].get("kuairec_categories", [])), ("tag", items[i].get("tags", []))) for v in vs)
            out["labels_in_first_50"] = [{"kind": k, "value": v, "items": c} for (k, v), c in n.most_common(25)]
        return out

    def _mix(self, before, after, items):
        """How the top ten's mix of kinds (each item's first KuaiRec category) changes: the number of kinds before and
        after, and every kind that loses or gains places (strategy review: over-sizing and collateral changes)."""
        k = self.feed_size
        kind = lambda i: ((items.get(i) or {}).get("kuairec_categories") or ["(no category)"])[0]
        b, a = Counter(kind(i) for i in before["ranked_ids"][:k]), Counter(kind(i) for i in after["ranked_ids"][:k])
        moved = sorted(((n, b[n], a[n]) for n in set(b) | set(a) if b[n] != a[n]), key=lambda x: (x[2] - x[1], x[0]))
        return {"kinds_before": len(b), "kinds_after": len(a),
                "changed": [{"kind": n, "before": x, "after": y} for n, x, y in moved]}

    def _facts(self, d, before, after, items, u, checks=None, unseen=(), hides=()):
        """What the preview shows, in words computed by the app (never by the model)."""
        notes = []
        failed = [r for r in (checks or []) if not r.get("ok") and not r.get("void") and r.get("what") != "unsupported"
                  and not str(r.get("observed", "")).startswith("could not be checked")]
        if failed and d["changes"] and not d["used"]:   # the app says so, whatever the model's message says (devD T11)
            notes.append("Not met on this preview: " + "; ".join(f"{r['says'] or r['what']} ({r.get('observed', '')})"
                                                                  for r in failed)[:400] + ".")
        mix, mix_line = self._mix(before, after, items), None
        if mix["changed"] and d["changes"]:
            mix_line = (f"Kinds in the top ten: {mix['kinds_before']} now, {mix['kinds_after']} after; "
                         + ", ".join(f"{m['kind']} {m['before']} to {m['after']}" for m in mix["changed"]) + ".")
        for x in (self._duplicates(d, after) if not d["used"] else []):
            notes.append(f"Item {x['item_id']} has " + ("another copy" if len(x["same_title"]) == 1 else
                         f"{len(x['same_title'])} other copies") + " with the same title and caption start ("
                         + ", ".join(f"item {o['item_id']}, " + (f"rank {o['rank_after']}" if o["rank_after"] else "not in the feed")
                                     for o in x["same_title"]) + "); this draft acts on item " + str(x["item_id"]) + " only.")
        k = self.feed_size
        b, a = before["ranked_ids"][:k], after["ranked_ids"][:k]
        label = lambda i: f"'{(items[i].get('title') or items[i].get('caption'))[:50]}'" if items[i].get('title') or items[i].get('caption') \
            else f"item {i} (no text)"
        name = lambda i: f"{label(i)} (#{a.index(i) + 1})" if i in a else label(i) if i in items else f"item {i}"
        enter, leave = [i for i in a if i not in b], [i for i in b if i not in a]
        out = [f"Top ten after Apply: {len(enter)} enter" + (": " + ", ".join(name(i) for i in enter) if enter else "")
               + f"; {len(leave)} leave" + (": " + ", ".join(name(i) for i in leave) if leave else "") + "."]
        out.append(f"Eligible items: {before['eligible']} now, {after['eligible']} after.")
        if d["changes"] and not enter and not leave and checks and not any(r.get("ok") for r in checks if not r.get("void")):
            out.insert(0, "This draft leaves your top ten as it is and meets none of the request checks; read the model's "
                          "explanation against the preview before applying.")
        for r in unseen:
            if r["why"] == "already_out":
                out.append(f"{r['change']}: its items are already out of your feed (other changes, in this draft or "
                           "applied earlier, hide or exclude them), so this changes nothing now.")
            else:
                out.append(f"{r['change']}: acts on none of the first {SEEN_WINDOW} items of your feed, so it changes "
                           f"nothing in the first {SEEN_WINDOW}" + ("; to change something you see, pick a broader label."
                                                       if r["source"] == "manual" else
                                                       "; if you meant a broader kind (for example a parent category), say so."))
        named = {r["change"] for r in unseen}
        for h in hides:                  # partial overlap: say what this hide adds, and from which categories
            if h["change"] in named or not 0 < h["newly_removed"] < h["matches"]:
                continue
            notes.append(f"{h['change']}: matches {h['matches']} items, but only {h['newly_removed']} of them are not "
                         "already removed by other changes (" + ", ".join(f"{k} {v}" for k, v in
                                                                         h["newly_removed_by_first_category"].items()) + ").")
        k = next(n for n, f in enumerate(out) if f.startswith("Eligible items:")) + 1
        out[k:k] = notes                 # after the computed top ten and eligibility lines
        if any(c["op"] == "add_item" for c in d["changes"]):
            out.append("A new item is its title and description only; this app has no upload and no media.")
        kinds = {e.get("what") for e in d.get("expect") or [] if not e.get("void")}
        if kinds and kinds <= {"keep", "eligible"} and d["changes"]:
            out.append("None of the request checks tests the change itself; they only test what stays.")
        if any(c["op"] == "watch" for c in d["changes"]):
            out.append("Rules for later arrivals act only on this app's offline demo replay of invented items; there is no "
                       "live feed or watch service.")
        save, forget = self.to_save(d) if not d["used"] else [], self.to_forget(u, d) if not d["used"] else []
        out.append("Apply saves to memory: " + ("; ".join(m["change"] for m in save) if save else "nothing")
                   + ("; and forgets: " + "; ".join(m["change"] for m in forget) if forget else "") + ".")
        if mix_line:
            out.append(mix_line)
        return out

    def _titles(self, d, affected, items):
        """Titles of every item the draft's changes and their effects name, so the page never shows a bare id."""
        ids = set()
        for c in d["changes"]:
            ids |= {m["item_id"] for m in c.get("members") or []}
            ids |= {t["value"] for t in (c.get("except") or []) + (c.get("targets") or []) + [c.get("target") or {}]
                    if isinstance(t, dict) and t.get("kind") == "item"}
            if c.get("item_id") is not None:
                ids.add(c["item_id"])
        for a in affected:
            ids |= {m["item_id"] for m in a["moves"]}
        return {i: ((items[i].get("title") or items[i].get("caption") or "")[:60]) for i in ids if i in items}

    def _goal_checks(self, d, before, after, items, custom):
        """Each expectation of the request, checked on the computed feed (pass or not, with what was observed)."""
        labels_now = {(k, v) for it in items.values() for k, vs in (("category", it.get("kuairec_categories", [])),
                            ("tag", it.get("tags", [])), ("feature", it.get("feature_ids", []))) for v in vs} |             {("missing", v) for v in MISSING_LABELS}
        news = {c["item"]["item_id"] for c in d["changes"] if c["op"] == "add_item"}
        defs = {c["id"]: c for c in d["changes"] if c["op"] == "define"}

        def ref(x, e):
            if x is None and not e.get("new_item"):
                raise ValueError("this check names no item, so it checks nothing")
            if x is None or (e.get("new_item") and x not in news):
                raise ValueError("the new item this check is about is no longer in the draft")
            if int(x) not in items:
                raise ValueError(f"there is no item {x}")
            return int(x)
        pos = {i: n for n, i in enumerate(after["ranked_ids"], 1)}
        bpos = {i: n for n, i in enumerate(before["ranked_ids"], 1)}
        out = []
        for e in d.get("expect") or []:
            r = {"says": str(e.get("says") or ""), "what": e["what"]}
            try:
                if e["what"] == "count":
                    within = int(e.get("within") or self.feed_size)
                    target = e["target"]
                    if e.get("define_id"):
                        if e["define_id"] not in defs:
                            raise ValueError("the new category this check is about is no longer in the draft")
                        target = {"kind": "custom", "value": defs[e["define_id"]]["label"]}
                        r["says"] = r["says"] or target["value"]
                    if target.get("kind") == "custom" and target.get("value") not in custom or \
                            target.get("kind") != "custom" and (target.get("kind"), target.get("value")) not in labels_now:
                        raise ValueError(f"there is no label {target.get('kind')} '{target.get('value')}'")
                    ids = {i for i, it in items.items() if carries(it, target, custom)}
                    n = sum(1 for i in after["ranked_ids"][:within] if i in ids)
                    nb = sum(1 for i in before["ranked_ids"][:within] if i in ids)
                    lo, hi = e.get("min"), e.get("max")
                    if lo in (0, "0"):
                        lo = None
                    if hi is not None and int(hi) >= within:
                        hi = None
                    if lo is None and hi is None:
                        raise ValueError("this check has no limit, so it checks nothing")
                    r["already"] = n == nb and (lo is None or nb >= int(lo)) and (hi is None or nb <= int(hi))
                    r.update(ok=(lo is None or n >= int(lo)) and (hi is None or n <= int(hi)),
                             observed=f"{n} of '{target['value']}' in the top {within} (before: {nb})", target=target)
                elif e["what"] == "rank":
                    if e.get("min_rank") is None and e.get("max_rank") is None or \
                            e.get("max_rank") is not None and int(e["max_rank"]) >= after["eligible"] and e.get("min_rank") is None:
                        raise ValueError("this check has no rank bound that can fail, so it checks nothing")
                    iid = ref(e.get("item_id"), e)
                    p, lo, hi = pos.get(iid), e.get("min_rank"), e.get("max_rank")
                    pb = bpos.get(iid)
                    r["already"] = pb is not None and pb == p
                    r.update(ok=p is not None and (lo is None or p >= int(lo)) and (hi is None or p <= int(hi)),
                             observed=(f"rank {p}" if p else "not in the feed") + f" (before: {bpos.get(iid) or 'not in the feed'})",
                             item_id=iid)
                elif e["what"] == "keep":
                    if e.get("keep") in (None, 0, "0"):
                        raise ValueError("this check has no number, so it checks nothing")
                    n = len(set(before["ranked_ids"][:self.feed_size]) & set(after["ranked_ids"][:self.feed_size]))
                    r.update(ok=n >= int(e.get("keep") or 0), observed=f"{n} of the top {self.feed_size} before stay in it")
                elif e["what"] == "unsupported":      # a part the app cannot do: always listed, never met
                    r.update(ok=False, observed="cannot be done: " + str(e.get("why") or "the app has no control for this")[:160])
                elif e["what"] == "gone":
                    try:
                        iid = ref(e.get("item_id"), e)
                    except ValueError:
                        x = e.get("item_id")
                        if e.get("new_item") or isinstance(x, int) and x >= NEW_ITEM_BASE:   # a new item removed: gone
                            r.update(ok=True, observed="no longer in the draft")
                            out.append(r)
                            continue
                        raise
                    within = e.get("within")
                    p = pos.get(iid)
                    pb = bpos.get(iid)
                    r["already"] = pb is None or (within is not None and pb > int(within))
                    r.update(ok=p is None or (within is not None and p > int(within)),
                             observed=(f"rank {p}" if p else "not in the feed") + f" (before: {bpos.get(iid) or 'not in the feed'})",
                             item_id=iid)
                else:
                    iid = ref(e.get("item_id"), e)
                    r["already"] = iid in bpos
                    r.update(ok=iid in pos, observed="in the feed" if iid in pos else "not in the feed", item_id=iid)
            except Exception as exc:          # an expectation that names nothing checkable is reported, never passed
                r["void"] = "checks nothing" in str(exc) or "there is no item" in str(exc)
                r.update(ok=False, observed=f"not met: {str(exc)[:100]}" if isinstance(exc, ValueError) and ("no longer" in str(exc) or "no label" in str(exc) or "no item" in str(exc) or "checks nothing" in str(exc))
                         else f"could not be checked ({str(exc)[:80]})")
            r["already"] = bool(r.get("ok") and r.get("already"))
            out.append(r)
        return out

    def _affected_ids(self, c, items, custom):
        if c["op"] in ("adjust", "hide", "count"):
            return sorted(i for i, it in items.items() if carries(it, c["target"], custom) and not _excepted(it, c, custom))
        if c["op"] == "only":
            return sorted(i for i, it in items.items() if not (any(carries(it, t, custom) for t in c["targets"]) or _excepted(it, c, custom)))
        if c["op"] in ("item", "place"):
            return [c["item_id"]]
        if c["op"] == "revoke":
            return []          # its effect shows as the items entering and leaving the top ten
        if c["op"] == "define":
            return [m["item_id"] for m in c["members"]]
        if c["op"] == "add_item":
            return [c["item"]["item_id"]]
        return []

    def apply(self, user_id, draft_id, rev=None, expect=None, forget=None):
        """Commit every change of the draft at once. A stale or used draft is refused; nothing half-applies. ``rev``:
        the draft revision the page shows; a draft edited since (for example in another tab) is refused."""
        u, d = self.draft(user_id, draft_id)
        with self._lk(user_id):
            # the draft's own state first (its reason is the most useful), then the step the page saw
            if not d["used"] and not d.get("discarded") and d["base_version"] != u.version:
                raise FeedError("The feed changed after this draft was made (another Apply, Undo or Reset). "
                                "Press \"Recompute on the current feed\": it keeps your changes and recomputes the preview.", 409)
            self._expect(u, expect)
            if forget is not None and sorted(map(str, forget)) != sorted(m["id"] for m in self.to_forget(u, d)):
                raise FeedError("What this Apply would forget from memory changed after this page showed the draft "
                                "(perhaps in another tab). Nothing was applied; the page now shows the draft as it is.", 409)
            if rev is not None and str(rev) != str(d.get("rev", 0)):
                raise FeedError("This draft was changed after this page showed it (perhaps in another tab or window). "
                                "Nothing was applied; the page now shows the draft as it is.", 409)
            if d.get("replaced"):
                raise FeedError("This draft was replaced by another reading. Nothing changed.", 409)
            if d.get("discarded"):
                raise FeedError("This draft was discarded. Nothing changed.", 409)
            if d.get("superseded_by"):
                raise FeedError("This draft was recomputed into a new draft (perhaps in another tab). Nothing changed; "
                                "the page now shows the new draft.", 409)
            if d["used"]:
                raise FeedError(used_words(d), 409)
            if d["base_version"] != u.version:
                raise FeedError("The feed changed after this draft was made (another Apply, Undo or Reset). "
                                "Press \"Recompute on the current feed\": it keeps your changes and recomputes the preview.", 409)
            if not d["changes"]:
                raise FeedError("The draft is empty.", 400)
            label = "; ".join(c["text"] for c in d["changes"])
            snap = _snapshot(u, "Apply: " + (label if len(label) <= 200 else label[:200].rsplit(" ", 1)[0] + " …"))
            custom, added = self._draft_effects(u, d)
            # Validate against the state once more (labels may come from this same draft).
            known_items = set(self.items_for(u, added))
            for c in d["changes"]:
                if c["op"] == "define" and any(m["item_id"] not in known_items for m in c["members"]):
                    raise FeedError(f"Category '{c['label']}' lists an item that is no longer in the draft or the catalogue.", 409)
                refs = [c.get("target")] + list(c.get("targets") or []) + list(c.get("except") or [])
                for t in refs:
                    if isinstance(t, dict) and t.get("kind") == "custom" and t.get("value") not in custom:
                        raise FeedError(f"Category '{t['value']}' no longer exists. Nothing was applied.", 409)
            try:
                empty = self.compute(user_id, u, self._policy_with(u, d), custom=custom, added=added)["eligible"] == 0
            except Exception as exc:
                raise FeedError(f"The draft could not be computed ({exc}). Nothing was applied.", 500) from exc
            if empty:
                raise FeedError("This draft would leave no item in the feed. Nothing was applied; change or remove the "
                                "change that filters everything out.", 409)
            version, used = u.version, d["used"]
            try:
                return self._apply_now(user_id, u, d, draft_id, snap, custom, added)
            except FeedError:
                self._restore(u, snap, version); d["used"] = used
                raise
            except Exception as exc:          # nothing half-applies: restore the exact state before the Apply
                self._restore(u, snap, version); d["used"] = used
                raise FeedError(f"Apply failed ({type(exc).__name__}); nothing was changed.", 500) from None

    def _restore(self, u, snap, version):
        u.changes, u.custom, u.added = snap["changes"], snap["custom"], snap["added"]
        u.arrivals, u.watch_log, u.dials, u.memory = snap["arrivals"], snap["watch_log"], snap["dials"], snap["memory"]
        u.version = version
        if u.history and u.history[-1] is snap:
            u.history.pop()
            u.history_rev += 1

    def _apply_now(self, user_id, u, d, draft_id, snap, custom, added):
        with self._lk(user_id):
            _push(u, snap)
            u.custom = custom
            u.added.update(added)
            u.arrivals.extend(i for i in added if i not in u.arrivals)     # "newest" = most recently added first
            gone = {c["change_id"] for c in d["changes"] if c["op"] == "revoke"}
            if gone - {c["id"] for c in u.changes}:
                raise FeedError("A change this draft removes is no longer applied. Nothing changed.", 409)
            u.changes = [c for c in u.changes if c["id"] not in gone]
            forget = {m["id"] for m in self.to_forget(u, d)}
            u.memory = [m for m in u.memory if m["id"] not in forget]
            for m in u.memory:          # needs of saved preferences follow the categories they name, as applied now
                if m.get("kind") != "preference" or not m.get("needs"):
                    continue
                needs = []
                for n in m["needs"]:
                    if n.get("op") == "define" and n.get("label") in custom:
                        mem = sorted((x["item_id"] if isinstance(x, dict) else x for x in custom[n["label"]].get("members") or []), key=str)
                        needs.append({**n, "members": mem})
                        for iid in mem:
                            if iid not in self.catalog and not any(x.get("op") == "add_item" and x.get("was") == iid for x in m["needs"] + needs):
                                it = u.added.get(iid) or added.get(iid)
                                if it:
                                    needs.append({"op": "add_item", "item": {"title": it.get("title", ""), "description": it.get("caption", ""),
                                                                            "categories": list(it.get("kuairec_categories") or []),
                                                                            "tags": list(it.get("tags") or [])}, "was": iid})
                    elif not any(x.get("op") == "add_item" and x.get("was") == n.get("was") for x in needs):
                        needs.append(n)
                m["needs"] = needs
            for c in d["changes"]:
                if c["op"] not in ("define", "add_item", "revoke"):
                    u.changes.append(copy.deepcopy(c))
            self._remember(u, d)
            d["used"] = True
            u.version += 1
            for other in u.drafts.values():
                if other is not d and not other["used"]:
                    other["stale_reason"] = "applied"
            u.log.append({"action": "apply", "draft": draft_id, "changes": [c["text"] for c in d["changes"]], "at": time.time()})
            return self.state(user_id)          # computing the state is part of the Apply: a failure rolls it back

    def trial(self, user_id, changes, expect=None):
        """Read-only: what a list of changes would do to this user's feed (validated like a draft, never stored)."""
        u = self.user(user_id)
        with self._lk(user_id):
            counter = u.id_counter
            try:
                d = {"draft_id": "trial", "base_version": u.version, "changes": [], "assumptions": [], "alternatives": [],
                     "notes": [], "calls": [], "used": False, "request": None, "source": "model",
                     "expect": []}
                self._extend(user_id, u, d, [dict(c) for c in changes], "model")
                d["expect"] = bind_expect(d, expect)
                return self._trial_result(user_id, u, d)
            finally:
                u.id_counter = counter        # a trial never uses up item ids

    def trial_draft(self, user_id, draft_id, changes, expect=None):
        """Read-only: what a draft would do with ``changes`` (already validated, for example the result of a follow-up
        tried with ``revise_draft(..., dry_run=True)``) in place of its own changes."""
        u, d0 = self.draft(user_id, draft_id)
        with self._lk(user_id):
            dd = {**d0, "changes": changes, "used": False}
            dd["expect"] = bind_expect(dd, expect) if expect is not None else d0.get("expect")
            return self._trial_result(user_id, u, dd, seen=None if d0["used"] else d0)

    def _trial_result(self, user_id, u, d, seen=None):
        """``seen``: on a follow-up, the draft the person saw; the size guards (proportion) then measure the revision
        against that draft's feed, not the applied feed (review of 3e82136)."""
        custom, added = self._draft_effects(u, d)
        before = self.compute(user_id, u, u.changes)
        after = self.compute(user_id, u, self._policy_with(u, d), custom=custom, added=added)
        items = self.items_for(u, added)
        bset, aset = before["ranked_ids"][:self.feed_size], after["ranked_ids"][:self.feed_size]
        policy, effects = self._policy_with(u, d), []
        for c in [c for c in d["changes"] if c["op"] == "adjust"][:4]:
            ids, sign, rows = set(self._affected_ids(c, items, custom)), (-1 if str(c["value"]).startswith("-") else 1), []
            first50 = [i for i in before["ranked_ids"][:50] if i in ids] if sign < 0 else []
            counted = sign > 0 and any(x["op"] == "count" and x.get("target") == c.get("target") for x in policy)
            for val in EFFECT_VALUES:
                alt = [({**x, "value": f"{sign * val:.5f}"} if x is c else x) for x in policy]
                full = self.compute(user_id, u, alt, custom=custom, added=added)["ranked_ids"]
                top = full[:self.feed_size]
                row = {"value": f"{sign * val:.5f}", "its_items_in_top10": sum(1 for i in top if i in ids),
                       "its_items_in_top20": sum(1 for i in full[:20] if i in ids),
                       "its_items_in_top30": sum(1 for i in full[:30] if i in ids),
                       "top10_before_kept": sum(1 for i in top if i in bset)}
                if counted:           # devE T02: a count rule next to the boost let the boost collapse to almost nothing
                    bare = [x for x in alt if not (x["op"] == "count" and x.get("target") == c.get("target"))]
                    btop = self.compute(user_id, u, bare, custom=custom, added=added)["ranked_ids"][:self.feed_size]
                    row["its_items_in_top10_without_count_rule"] = sum(1 for i in btop if i in ids)
                if sign < 0:          # how deep a lowering pushes the items the person could see in the first 50
                    where = {i: n for n, i in enumerate(full, 1)}
                    row["its_first50_items_pushed_below_200"] = sum(1 for i in first50 if where.get(i, 10**9) > 200)
                rows.append(row)
            effects.append({"change": c["text"], "value_now": c["value"], "items_matched": len(ids), "at_other_values": rows})
        stacked = []
        for i in aset:
            hits = [c for c in d["changes"] if c["op"] == "adjust" and i in set(self._affected_ids(c, {i: items[i]}, custom))]
            if len(hits) > 1:
                total = sum(float(c["value"]) for c in hits)
                stacked.append({"item_id": i, "changes": [c["text"] for c in hits], "total": round(total, 5)})
        if seen is not None:             # a follow-up: the size guards start from the draft the person saw
            scust, sadd = self._draft_effects(u, seen)
            shown = self.compute(user_id, u, self._policy_with(u, seen), custom=scust, added=sadd)
            bset = shown["ranked_ids"][:self.feed_size]
            mix_before = shown
            b_items, b_custom = self.items_for(u, sadd), scust    # the seen draft's own items and categories
        else:
            mix_before, b_items, b_custom = before, items, custom
        all_items = {**b_items, **items}
        half = self.feed_size // 2       # a boost or kind already at half or more before is never listed: "more" of it
        proportion = [f"'{c['text']}': {n} of the top ten after (more than half)" for c in d["changes"]   # may add one
                      if c["op"] == "adjust" and not str(c["value"]).startswith("-")
                      for ids, bids in [(set(self._affected_ids(c, items, custom)), set(self._affected_ids(c, b_items, b_custom)))]
                      for n, nb in [(sum(1 for i in aset if i in ids), sum(1 for i in bset if i in bids))]
                      if nb < half < n or (nb >= half and n - nb > 2)]
        ups = [c for c in d["changes"] if c["op"] == "adjust" and not str(c.get("value", "")).startswith("-")]
        boosted = set().union(*[set(self._affected_ids(c, items, custom)) for c in ups] or [set()])
        bboosted = set().union(*[set(self._affected_ids(c, b_items, b_custom)) for c in ups] or [set()])
        kind = lambda i: ((all_items.get(i) or {}).get("kuairec_categories") or ["(no category)"])[0]
        for m in self._mix(mix_before, after, all_items)["changed"]:   # devE T04: one kind took exactly half the top ten
            gained = sum(1 for i in aset if i in boosted and kind(i) == m["kind"]) - \
                sum(1 for i in bset if i in bboosted and kind(i) == m["kind"])
            if gained > 0 and (m["before"] < half < m["after"] or (m["before"] >= half and m["after"] - m["before"] > 2)):
                proportion.append(f"kind '{m['kind']}' fills {m['after']} of the top ten after (before: {m['before']}), "
                                  f"{gained} more of them from your boosts")
        kept = sum(1 for i in aset if i in bset)
        if kept < min(6, len(bset)) and d["changes"]:
            proportion.append(f"only {kept} of the {len(bset)} items in " + ("the draft's" if seen is not None else "today's")
                              + " top ten stay")
        bset = before["ranked_ids"][:self.feed_size]      # the rest of the result describes the applied feed
        return {"goal_checks": self._goal_checks(d, before, after, items, custom), "value_effects": effects, "stacked": stacked,
                "proportion": proportion,
                "top10_after": [{"item_id": i["item_id"], "title": (i["title"] or i["caption"])[:70], "categories": i["categories"],
                                 "tags": i["tags"][:4], "score": round(i["score"], 5)} for i in after["items"]],
                "entered": [i for i in aset if i not in bset], "left": [i for i in bset if i not in aset],
                "eligible_before": before["eligible"], "eligible_after": after["eligible"],
                "matches_per_change": [{"change": c["text"], "items": len(ids), "in_top10_after": sum(1 for i in aset if i in ids)}
                                       for c in d["changes"] for ids in [set(self._affected_ids(c, items, custom))]],
                "hide_effects": self._hide_effects(u, d, items, custom),
                "notes": after["notes"],
                "duplicate_copies": self._duplicates(d, after),
                "top10_mix": self._mix(before, after, items),
                **self._unseen_payload(self._unseen_removals(user_id, u, d, before, after, items, custom, added), before, items),
                "rank_moves": [{"item_id": i, "rank_before": n, "rank_after": (aset.index(i) + 1 if i in aset else None)}
                               for n, i in enumerate(bset, 1)],
                "item_changes_off_screen": sorted({c["item_id"] for c in d["changes"] if c["op"] in ("item", "place")
                                                   and c["item_id"] not in bset} |
                                                  {c["target"]["value"] for c in d["changes"] if c["op"] == "hide"
                                                   and c["target"]["kind"] == "item" and c["target"]["value"] not in bset})}

    def rebase(self, user_id, draft_id):
        """A stale draft, made current again: same changes, validated against the present state."""
        u, d = self.draft(user_id, draft_id)
        with self._lk(user_id):
            if d["used"]:
                raise FeedError(used_words(d), 409)
            changes = [{**{k: v for k, v in c.items() if k not in ("id", "text", "proposed", "edited")}} for c in d["changes"]]
            nd = self.new_draft(user_id, [], source=d["source"], request=d["request"], assumptions=d["assumptions"],
                                alternatives=d["alternatives"], notes=d["notes"], calls=d["calls"], proposal=d["proposal"],
                                expect=None)
            nd_obj = u.drafts[nd["draft_id"]]
            order = {"add_item": 0, "define": 1}           # what other changes refer to comes first
            try:
                applied = {c["id"] for c in u.changes}
                for c in sorted(d["changes"], key=lambda c: order.get(c["op"], 2)):
                    if c["op"] == "revoke" and c["change_id"] not in applied:
                        nd_obj["notes"] = list(nd_obj["notes"]) + [
                            f"Dropped on Recompute: '{c['text']}'. That change is no longer applied, so there is nothing to remove."]
                        continue
                    raw = {k: v for k, v in c.items() if k not in ("id", "text", "proposed", "edited", "model_keys")}
                    self._extend(user_id, u, nd_obj, [raw], c["source"], keep_ids=True)   # an added item keeps its id
                    nd_obj["changes"][-1].update(proposed=c["proposed"], edited=c["edited"], model_keys=_mkeys(c),
                                                 remember=bool(c.get("remember")), keep_correction=c.get("keep_correction") is True,
                                                 **({"suggest_remember": True} if c.get("suggest_remember") else {}))
                self._check_draft(u, nd_obj)
                ids = {}            # old define id -> new define id (same label)
                for c in d["changes"]:
                    if c["op"] == "define":
                        ids[c["id"]] = next((x["id"] for x in nd_obj["changes"] if x["op"] == "define" and x["label"] == c["label"]), None)
                nd_obj["expect"] = [({**e, "define_id": ids.get(e["define_id"])} if e.get("define_id") else dict(e)) for e in d.get("expect") or []]
            except Exception:
                u.drafts.pop(nd["draft_id"], None)     # no half-made draft is left behind
                raise
            d["used"], d["recomputed"] = True, True
            d["superseded_by"] = nd["draft_id"]
            if u.latest_draft == draft_id:
                u.latest_draft = nd["draft_id"]      # the open draft is still found after a reload
            return self.preview(user_id, nd["draft_id"])

    def to_save(self, d):
        """What Apply will save to memory: lasting preferences the draft keeps, and the person's corrections of model
        values. One-off changes are not saved."""
        out = []
        for c in d["changes"]:
            if c.get("remember"):
                out.append({"kind": "preference", "change": c["text"], "change_id": c["id"],
                            "spec": {k: v for k, v in c.items() if k in OP_FIELDS.get(c["op"], set()) | {"op"}},
                            "needs": self._needs(c, d)})
            if _edited(c) and c.get("keep_correction") is True:
                diff = {k: {"proposed": c["proposed"].get(k), "accepted": c.get(k)} for k in _mkeys(c)
                        if c.get(k) != c["proposed"].get(k)}
                out.append({"kind": "correction", "change": c["text"], "change_id": c["id"], "op": c["op"], "corrected": diff})
        return out

    def _needs(self, c, d):
        """What a change uses besides the catalogue: the person's categories and added items it names (as changes that
        recreate them), so "Draft it again" works after a Reset."""
        u = None
        for uu in self._state.values():
            if any(x is d for x in uu.drafts.values()):
                u = uu
        refs = [c.get("target")] + list(c.get("targets") or []) + list(c.get("except") or [])
        labels = {t["value"] for t in refs if isinstance(t, dict) and t.get("kind") == "custom"}
        items = {t["value"] for t in refs if isinstance(t, dict) and t.get("kind") == "item"} | ({c["item_id"]} if c.get("item_id") else set())
        out = []
        items = set(items)
        for lab in sorted(labels):
            x = next((x for x in d["changes"] if x["op"] == "define" and x["label"] == lab), None) or (u.custom.get(lab) if u else None)
            if x:
                mem = sorted((m["item_id"] if isinstance(m, dict) else m for m in x.get("members") or []), key=str)
                out.append({"op": "define", "label": lab, "definition": x["definition"], "members": mem})
                items |= {i for i in mem if i not in self.catalog}         # added items among the members come too
        for iid in sorted(items, key=str):
            x = next((x for x in d["changes"] if x["op"] == "add_item" and x["item"]["item_id"] == iid), None)
            it = x["item"] if x else (u.added.get(iid) if u else None)
            if it:
                out.append({"op": "add_item", "item": {"title": it.get("title", ""), "description": it.get("caption", ""),
                                                       "categories": list(it.get("kuairec_categories") or []),
                                                       "tags": list(it.get("tags") or [])}, "was": iid})
        return out

    def to_forget(self, u, d):
        """Memory that Apply will forget: lasting preferences and saved corrections of applied changes this draft
        removes (revoke)."""
        gone = {c["change_id"] for c in d["changes"] if c["op"] == "revoke"}
        applied = {c["id"] for c in u.changes}
        again = {m["change"] for m in self.to_save(d) if m["kind"] == "preference"}
        replaces = {c.get("replaces_memory") for c in d["changes"] if c.get("remember") and c.get("replaces_memory")}
        return [m for m in u.memory if m.get("kind") in ("preference", "correction") and m.get("change_id") in gone
                or m.get("kind") == "preference" and (m.get("change") in again or m["id"] in replaces)]

    def _remember(self, u, d):
        """Save what the draft says it will save (to_save): never a rejected guess or a one-off change."""
        for m in self.to_save(d):              # (an older entry it replaces was listed and forgotten by to_forget)
            u.memory.append({"id": secrets.token_hex(4), "request": d.get("request"), "at": time.time(), **m})

    def _expect(self, u, expect):
        if expect is not None and int(expect) != u.history_rev:
            raise FeedError("Something changed in another tab or window since this page loaded. Nothing was done; "
                            "the page now shows the current state.", 409)

    def undo(self, user_id, expect=None):
        u = self.user(user_id)
        with self._lk(user_id):
            self._expect(u, expect)
            if not u.history:
                raise FeedError("Nothing to undo.", 400)
            snap = u.history.pop()
            u.history_rev += 1
            ranking_before = copy.deepcopy((u.changes, u.custom, u.added, u.arrivals))
            u.changes, u.custom, u.added = snap["changes"], snap["custom"], snap["added"]
            u.arrivals, u.watch_log, u.dials, u.memory = snap["arrivals"], snap["watch_log"], snap["dials"], snap["memory"]
            if (u.changes, u.custom, u.added, u.arrivals) != ranking_before:
                u.version += 1                       # only a step that changed the ranking makes open drafts stale
            u.log.append({"action": "undo", "at": time.time()})
            return {**self.state(user_id), "undone": snap.get("label", "a change")}

    def reset(self, user_id, *, memory=False, expect=None, clear_history=False):
        """Remove every change, category, added item and arrival of this user, and the dials. Memory is kept unless
        asked. Undo brings the previous state back, unless the history is cleared too (a fresh start, for example
        between two runs of a comparison: Undo cannot reach anything from before it)."""
        u = self.user(user_id)
        with self._lk(user_id):
            self._expect(u, expect)
            if clear_history:
                u.history = []
                u.history_rev += 1
                for d in u.drafts.values():
                    d["used"] = True                 # no earlier draft can be applied after a fresh start
                u.latest_draft = None
            else:
                _push(u, _snapshot(u, "Reset"))
            u.changes, u.custom, u.added, u.arrivals, u.watch_log = [], {}, {}, [], []
            u.pending_question = None
            u.dials = dict(DEFAULT_DIALS)
            if memory:
                u.memory = []
            u.version += 1
            return self.state(user_id)

    def discard(self, user_id, draft_id, draft_rev=None):
        """A discarded draft can no longer be applied (nothing from it is saved)."""
        u, d = self.draft(user_id, draft_id)
        with self._lk(user_id):
            if draft_rev is not None and not d["used"] and int(draft_rev) != d.get("rev", 0):
                raise FeedError("This draft was changed in another tab since this page loaded it; the page now shows it. "
                                "Nothing was discarded.", 409)
            if d["used"]:
                raise FeedError(used_words(d), 409)
            d["used"], d["discarded"] = True, True
            return {"discarded": draft_id}

    def remove_change(self, user_id, change_id, expect=None):
        """Remove one applied change: an Apply of its own (it can be undone)."""
        u = self.user(user_id)
        with self._lk(user_id):
            self._expect(u, expect)
            c = next((c for c in u.changes if c["id"] == change_id), None)
            if c is None:
                raise FeedError("That change is not applied.", 404)
            _push(u, _snapshot(u, "Remove: " + c["text"]))
            u.changes = [c for c in u.changes if c["id"] != change_id]
            u.memory = [m for m in u.memory if not (m.get("kind") in ("preference", "correction") and m.get("change_id") == change_id)]
            u.version += 1
            return self.state(user_id)

    # ---- dials and memory
    def set_dials(self, user_id, dials, expect=None):
        u = self.user(user_id)
        with self._lk(user_id):
            self._expect(u, expect)
            new = {k: exact(dials.get(k, u.dials[k]), field=k.replace("_", " ")) for k in DEFAULT_DIALS}
            if new == u.dials:
                raise FeedError("The dials already have these values; nothing changed.")
            _push(u, _snapshot(u, "Thumbs dials"))
            u.dials = new                   # dials only set the weight of later thumbs: open drafts stay valid
            return self.state(user_id)

    def edit_memory(self, user_id, memory_id=None, *, note=None, delete=False, reset=False, expect=None):
        u = self.user(user_id)
        with self._lk(user_id):
            self._expect(u, expect)
            if reset and not u.memory:
                raise FeedError("Memory is already empty; nothing changed.")
            if not reset and not any(m["id"] == memory_id for m in u.memory):
                raise FeedError("No such memory entry.", 404)
            _push(u, _snapshot(u, "Memory: " + ("forget everything" if reset else "forget one entry" if delete else "note")))
            if reset:
                u.memory = []
            elif delete:
                u.memory = [m for m in u.memory if m["id"] != memory_id]
            else:
                next(m for m in u.memory if m["id"] == memory_id)["note"] = str(note or "")[:300]
            # memory does not change the ranking: open drafts stay valid (no version change)
            return self.state(user_id)

    # ---- later arrivals (offline replay)
    def replay_next(self, user_id, expect=None):
        """Bring in the next item of the offline later-arrival replay and run the watches on it. Undoable."""
        u = self.user(user_id)
        with self._lk(user_id):
            self._expect(u, expect)
            seen = {it.get("replay_id") for it in u.added.values()}
            nxt = next((r for r in self.replay if r["replay_id"] not in seen), None)
            if nxt is None:
                raise FeedError("The replay has no more arrivals. Reset to start it again.", 404)
            snap, version = _snapshot(u, "Later arrival"), u.version
            _push(u, snap)
            try:
                return self._arrive(user_id, u, nxt)
            except Exception as exc:
                self._restore(u, snap, version)
                raise FeedError(f"The arrival could not be added ({exc}); nothing was changed.", 400) from None

    def _arrive(self, user_id, u, nxt):
        with self._lk(user_id):
            iid = self.next_item_id(u)
            item = {"item_id": iid, "title": nxt["title"], "caption": nxt.get("description", ""),
                    "kuairec_categories": list(nxt.get("categories", [])), "tags": list(nxt.get("tags", [])),
                    "feature_ids": [], "origin": "arrival (offline replay)", "replay_id": nxt["replay_id"]}
            u.added[iid] = item
            u.arrivals.append(iid)
            fired = []
            for w in [c for c in u.changes if c["op"] == "watch"]:
                if carries(item, w["target"], u.custom):
                    then = dict(w["then"])
                    if then["op"] == "adjust":
                        ch = {"op": "item", "item_id": iid, "direction": "up" if Decimal(then["value"]) > 0 else "down",
                              "weight": f"{abs(Decimal(then['value'])):.5f}"}
                    elif then["op"] == "place":
                        ch = {"op": "place", "item_id": iid, "position": then["position"]}
                    else:
                        ch = {"op": "hide", "target": {"kind": "item", "value": iid}}
                    v = validate(ch, self.known(u), dials=u.dials)
                    v.update(id=secrets.token_hex(4), source="watch", proposed={}, edited=False, watch=w["id"])
                    if then["op"] == "adjust":
                        v["text"] = f"Rule for later arrivals: score {then['value']} for item {iid}"
                    u.changes.append(v)
                    fired.append({"watch": w["text"], "change": v["text"]})
            u.watch_log.append({"item_id": iid, "title": item["title"], "fired": fired, "at": time.time()})
            u.version += 1
            return {**self.state(user_id), "arrival": {"item": item, "fired": fired}}

    # ---- state
    def state(self, user_id):
        u = self.user(user_id)
        with self._lk(user_id):
            f = self.compute(user_id, u, u.changes)
            latest = u.drafts.get(u.latest_draft) if u.latest_draft else None
            return {"user_id": user_id, "version": u.version, "history_rev": u.history_rev,
                    "latest_draft": u.latest_draft if latest and not latest["used"] else None,
                    "pending_question": u.pending_question, "last_language_error": u.last_language_error,
                    "changes": u.changes, "dials": u.dials,
                    "custom": {k: {"label": v["label"], "definition": v["definition"], "members": v["members"]}
                               for k, v in u.custom.items()},
                    "added": [{k: it.get(k) for k in ("item_id", "title", "caption", "kuairec_categories", "tags", "origin", "was")}
                              for it in u.added.values()],
                    "memory": u.memory, "watch_log": u.watch_log[-20:],
                    "replay_left": len([r for r in self.replay if r["replay_id"] not in {it.get("replay_id") for it in u.added.values()}]),
                    "feed": f, "can_undo": bool(u.history), "cold_score": self.cold_score(user_id)}
