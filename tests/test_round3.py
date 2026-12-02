"""Regression tests for the open defects of candidate 8584bea (independent recheck 8, D1-D10)."""
import pytest

from feedctrl import feed as F
from test_app_api import client, files  # noqa: F401  (fixture)
from test_feed import store  # noqa: F401  (fixture)
from test_review2 import _model, _model_propose, _reply

PETS = {"kind": "category", "value": "Pets"}
HEALTH = {"kind": "category", "value": "Health"}


def _calls(monkeypatch, app, reply):
    """Scripted propose/check replies that count the model calls."""
    seen = []
    real = app.state.llm.complete

    def fake(task, system, payload, schema):
        if task in ("propose", "check"):
            seen.append(task)
            return reply(task, payload) if callable(reply) else reply, {"task": task, "provider": "mock", "model": "m", "cost_usd": 0.0}
        return real(task, system, payload, schema)
    monkeypatch.setattr(app.state.llm, "complete", fake)
    return seen


def test_d1_a_rename_made_by_the_model_is_not_shown_as_edited_by_the_person(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model_propose(monkeypatch, app, _reply([{"op": "define", "label": "Dog clips", "definition": "pets videos"},
                                             {"op": "adjust", "target": {"kind": "custom", "value": "Dog clips"}, "value": "0.2"}], "x"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "a Dog clips category, more of them"}).json()["draft"]
    did = d["changes"][0]["id"]
    _model_propose(monkeypatch, app, _reply(message="renamed", edits=[{"change_id": did, "set": {"label": "Doggo"}}]))
    r = c.post("/api/propose", json={"user_id": 5, "request": "rename it Doggo", "draft_id": d["draft_id"]})
    assert r.status_code == 200, r.json()
    ch = r.json()["draft"]["changes"][0]
    assert ch["label"] == "Doggo" and ch["proposed"]["label"] == "Doggo" and ch["edited"] is False
    assert not r.json()["draft"]["will_save"]


def test_d2_a_follow_up_can_add_a_second_new_item_numbered_over_the_draft(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model_propose(monkeypatch, app, _reply([{"op": "add_item", "item": {"title": "My hike", "description": "mountain hike"}},
                                             {"op": "place", "item_id": "new:1", "position": 2}], "x"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "add My hike at #2"}).json()["draft"]
    hike = d["changes"][0]["item"]["item_id"]
    pl = next(x for x in d["changes"] if x["op"] == "place")
    _model_propose(monkeypatch, app, _reply([{"op": "add_item", "item": {"title": "Lake swim", "description": "swimming in a lake"}},
                                             {"op": "place", "item_id": "new:2", "position": 2}], "both",
                                            edits=[{"change_id": pl["id"], "set": {"position": 1}}]))
    r = c.post("/api/propose", json={"user_id": 5, "request": "My hike at #1 and add Lake swim at #2", "draft_id": d["draft_id"]})
    assert r.status_code == 200, r.json()
    ch = r.json()["draft"]["changes"]
    swim = next(x for x in ch if x["op"] == "add_item" and x["item"]["title"] == "Lake swim")["item"]["item_id"]
    assert sorted((x["item_id"], x["position"]) for x in ch if x["op"] == "place") == sorted([(hike, 1), (swim, 2)])
    top = c.get(f"/api/ranking?user_id=5&draft_id={d['draft_id']}&side=after&offset=0&limit=2").json()["items"]
    assert [i["item_id"] for i in top] == [hike, swim]


@pytest.mark.parametrize("redefine", [False, True])
def test_d3_a_follow_up_edit_can_use_an_item_the_same_follow_up_adds(files, monkeypatch, redefine):  # noqa: F811
    c, app = client(files)
    if redefine:
        d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "define", "label": "Cats", "definition": "cats", "members": [1]},
                                                                 {"op": "adjust", "target": {"kind": "custom", "value": "Cats"}, "value": "0.2"}]}).json()
        did = d["changes"][0]["id"]
        # the model redefines Cats (no members: the app classifies the catalogue and this follow-up's new item)
        reply = _reply([{"op": "add_item", "item": {"title": "Cats doing tricks", "description": "a clip"}},
                        {"op": "define", "label": "Cats", "definition": "clips about cats"}], "redefined", removes=[did])
    else:
        d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "place", "item_id": 2, "position": 1}]}).json()
        reply = _reply([{"op": "add_item", "item": {"title": "Dog tricks", "description": "a dog doing tricks"}}], "placed the new one",
                       edits=[{"change_id": d["changes"][0]["id"], "set": {"item_id": "new:1"}}])
    _model_propose(monkeypatch, app, reply)
    r = c.post("/api/propose", json={"user_id": 5, "request": "add Dog tricks and use it", "draft_id": d["draft_id"]})
    assert r.status_code == 200, r.json()
    ch = r.json()["draft"]["changes"]
    new = next(x for x in ch if x["op"] == "add_item")["item"]["item_id"]
    if redefine:
        cats = next(x for x in ch if x["op"] == "define")
        assert {m["item_id"] for m in cats["members"]} == {new} and cats["definition"] == "clips about cats"
        assert any(x["op"] == "adjust" and x["target"]["value"] == "Cats" for x in ch)
    else:
        assert next(x for x in ch if x["op"] == "place")["item_id"] == new


def test_d4_a_follow_up_can_redirect_a_pending_removal(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    a = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "hide", "target": HEALTH},
                                                             {"op": "adjust", "target": PETS, "value": "0.4"}]}).json()
    st = c.post("/api/apply", json={"user_id": 5, "draft_id": a["draft_id"]}).json()
    hid, pid = st["changes"][0]["id"], st["changes"][1]["id"]
    _model_propose(monkeypatch, app, _reply([{"op": "revoke", "change_id": hid}], "health again"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "show me health videos again"}).json()["draft"]
    # the model names the applied hide (not the draft's revoke of it) in removes, and adds a revoke of the pets boost
    _model_propose(monkeypatch, app, _reply([{"op": "revoke", "change_id": pid}], "kept health hidden", removes=[hid]))
    r = c.post("/api/propose", json={"user_id": 5, "request": "no, keep health hidden; remove the pets boost instead",
                                     "draft_id": d["draft_id"]})
    assert r.status_code == 200, r.json()
    ch = r.json()["draft"]["changes"]
    assert [(x["op"], x["change_id"]) for x in ch] == [("revoke", pid)]


def test_d5_a_follow_up_on_a_stale_draft_is_refused_before_any_model_call(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model_propose(monkeypatch, app, _reply([{"op": "adjust", "target": PETS, "value": "0.2"}], "x"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "more pets"}).json()["draft"]
    m = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "hide", "target": HEALTH}]}).json()
    assert c.post("/api/apply", json={"user_id": 5, "draft_id": m["draft_id"]}).status_code == 200
    seen = _calls(monkeypatch, app, _reply(message="smaller", edits=[{"change_id": d["changes"][0]["id"], "set": {"value": "0.1"}}]))
    r = c.post("/api/propose", json={"user_id": 5, "request": "a bit less", "draft_id": d["draft_id"]})
    assert r.status_code == 409 and "out of date" in r.json()["detail"] and seen == []
    assert c.get(f"/api/draft?user_id=5&draft_id={d['draft_id']}").json()["changes"][0]["value"] == "0.20000"


def test_d6_editing_a_removal_gets_the_checks_of_a_new_removal(store):
    a = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}},
                            {"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "0.2"}], source="manual")
    s = store.apply(7, a["draft_id"])
    hid, fid = s["changes"][0]["id"], s["changes"][1]["id"]
    d = store.new_draft(7, [{"op": "revoke", "change_id": hid}], source="manual")
    e = store.edit_draft(7, d["draft_id"], change_id=d["changes"][0]["id"], values={"change_id": fid})
    assert e["changes"][0]["text"] == f"Remove applied change: {s['changes'][1]['text']}"
    with pytest.raises(F.FeedError, match="not applied"):
        store.edit_draft(7, d["draft_id"], change_id=d["changes"][0]["id"], values={"change_id": "f02ac250"})
    assert store.preview(7, d["draft_id"])["changes"][0]["change_id"] == fid


def test_d7_recompute_drops_a_removal_whose_applied_change_is_gone_and_keeps_the_rest(store):
    a = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}}], source="manual")
    hid = store.apply(7, a["draft_id"])["changes"][0]["id"]
    d = store.new_draft(7, [{"op": "revoke", "change_id": hid},
                            {"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "0.2"}], source="manual")
    store.undo(7)                                   # the hide is no longer applied: the draft is stale
    nd = store.rebase(7, d["draft_id"])
    assert [x["op"] for x in nd["changes"]] == ["adjust"] and nd["stale"] is False
    assert any("Dropped on Recompute" in n and "no longer applied" in n for n in nd["notes"])


def test_d8_a_follow_up_on_a_discarded_draft_says_so(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model_propose(monkeypatch, app, _reply([{"op": "adjust", "target": PETS, "value": "0.2"}], "x"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "more pets"}).json()["draft"]
    c.post("/api/draft/discard", json={"user_id": 5, "draft_id": d["draft_id"]})
    r = c.post("/api/propose", json={"user_id": 5, "request": "a bit less", "draft_id": d["draft_id"]})
    assert r.status_code == 409 and "discarded" in r.json()["detail"] and "already applied" not in r.json()["detail"]


def test_d9_nulls_in_a_follow_up_edit_keep_a_limit(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model(monkeypatch, app, lambda task, p: _reply([{"op": "count", "target": PETS, "within": 10, "min": 3, "max": 5}], "x"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "3 to 5 pets in my top ten"}).json()["draft"]
    full_null = {"value": None, "position": None, "weight": None, "within": None, "min": 4, "max": None, "by": None, "label": None}
    _model(monkeypatch, app, lambda task, p: _reply(message="raised the minimum", edits=[{"change_id": d["changes"][0]["id"], "set": full_null}]))
    r = c.post("/api/propose", json={"user_id": 5, "request": "at least 4", "draft_id": d["draft_id"]})
    assert r.status_code == 200, r.json()
    d2 = r.json()["draft"]
    assert (d2["changes"][0]["min"], d2["changes"][0]["max"]) == (4, 5)


def test_d10a_a_follow_up_can_swap_two_new_categories_names(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "define", "label": "A", "definition": "a", "members": [1]},
                                                             {"op": "define", "label": "B", "definition": "b", "members": [2]},
                                                             {"op": "adjust", "target": {"kind": "custom", "value": "A"}, "value": "0.2"}]}).json()
    ida, idb = d["changes"][0]["id"], d["changes"][1]["id"]
    _model_propose(monkeypatch, app, _reply(message="swapped", edits=[{"change_id": ida, "set": {"label": "B"}},
                                                                     {"change_id": idb, "set": {"label": "A"}}]))
    r = c.post("/api/propose", json={"user_id": 5, "request": "swap the two names", "draft_id": d["draft_id"]})
    assert r.status_code == 200, r.json()
    ch = {x["id"]: x for x in r.json()["draft"]["changes"]}
    assert ch[ida]["label"] == "B" and ch[idb]["label"] == "A"
    adj = next(x for x in ch.values() if x["op"] == "adjust")
    assert adj["target"]["value"] == "B"            # the boost stays on the category it was on (now called B)


@pytest.mark.parametrize("edit", [False, True])
def test_d10b_a_follow_up_never_drops_a_change_it_makes_silently(files, monkeypatch, edit):  # noqa: F811
    c, app = client(files)
    d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "define", "label": "Cats", "definition": "cats", "members": [1]},
                                                             {"op": "adjust", "target": {"kind": "custom", "value": "Cats"}, "value": "0.2"}]}).json()
    did, aid = d["changes"][0]["id"], d["changes"][1]["id"]
    if edit:
        reply = _reply(message="x", edits=[{"change_id": aid, "set": {"value": "0.5"}}], removes=[did])
    else:
        reply = _reply([{"op": "count", "target": {"kind": "custom", "value": "Cats"}, "within": 10, "min": 2}], "x", removes=[did])
    _model_propose(monkeypatch, app, reply)
    before = c.get(f"/api/draft?user_id=5&draft_id={d['draft_id']}").json()
    r = c.post("/api/propose", json={"user_id": 5, "request": "drop Cats but keep at least two of them", "draft_id": d["draft_id"]})
    assert r.status_code >= 400 and "would be dropped" in r.json()["detail"] and "left as it was" in r.json()["detail"]
    after = c.get(f"/api/draft?user_id=5&draft_id={d['draft_id']}").json()
    assert after["changes"] == before["changes"] and after["rev"] == before["rev"]


def test_follow_up_refusal_gets_one_repair_round(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model_propose(monkeypatch, app, _reply([{"op": "adjust", "target": PETS, "value": "0.2"}], "x"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "more pets"}).json()["draft"]
    bad = _reply(message="x", removes=["nope"])
    good = _reply(message="smaller", edits=[{"change_id": d["changes"][0]["id"], "set": {"value": "0.1"}}])
    replies = iter([bad, good, good])
    seen = _calls(monkeypatch, app, lambda task, p: next(replies))
    r = c.post("/api/propose", json={"user_id": 5, "request": "a bit less", "draft_id": d["draft_id"]})
    assert r.status_code == 200, r.json()
    assert r.json()["draft"]["changes"][0]["value"] == "0.10000" and seen == ["propose", "propose", "check"]
    assert any("refused by the application and corrected" in n for n in r.json()["draft"]["notes"])


# ---- language route: the request's expectations are checked on the computed feed
def test_goal_checks_are_evaluated_on_every_preview_and_after_the_persons_edit(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    plan = _reply([{"op": "adjust", "target": PETS, "value": "0.01"}], "a few more pets")
    plan["expect"] = [{"what": "count", "target": PETS, "within": 10, "min": 4, "says": "more pets in my top ten"},
                      {"what": "keep", "keep": 3, "says": "keep most of my feed"}]
    seen = []
    real = app.state.llm.complete

    def fake(task, system, payload, schema):
        if task in ("propose", "check"):
            seen.append(payload)
            return plan, {"task": task, "provider": "mock", "model": "m", "cost_usd": 0.0}
        return real(task, system, payload, schema)
    monkeypatch.setattr(app.state.llm, "complete", fake)
    d = c.post("/api/propose", json={"user_id": 5, "request": "a few more pets"}).json()["draft"]
    chk = seen[1]                                   # the check round sees the checks and the values' effects
    assert [g["says"] for g in chk["goal_checks"]] == ["more pets in my top ten", "keep most of my feed"]
    eff = chk["computed_result"]["value_effects"][0]["at_other_values"]
    assert [r["value"] for r in eff][:2] == ["0.01000", "0.02000"] and eff[-1]["its_items_in_top10"] >= eff[0]["its_items_in_top10"]
    g = {x["says"]: x for x in d["goal_checks"]}
    before = g["more pets in my top ten"]
    e = c.post("/api/draft/edit", json={"user_id": 5, "draft_id": d["draft_id"], "change_id": d["changes"][0]["id"],
                                        "values": {"value": "1"}}).json()
    after = {x["says"]: x for x in e["goal_checks"]}["more pets in my top ten"]
    assert int(after["observed"].split()[0]) >= int(before["observed"].split()[0]) and after["ok"] is True


def test_a_check_that_names_nothing_checkable_is_reported_not_passed(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}}], source="model", request="r",
                        expect=[{"what": "rank", "item_id": "new:3", "max_rank": 1, "says": "my clip first"},
                                {"what": "eligible", "item_id": 1, "says": "keep item 1"},
                                {"what": "eligible", "item_id": 2, "says": "keep item 2 (News, hidden)"}])
    g = store.preview(7, d["draft_id"])["goal_checks"]
    assert [x["ok"] for x in g] == [False, True, False]


def test_a_follow_up_keeps_the_requests_checks_unless_it_restates_them(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    plan = _reply([{"op": "adjust", "target": PETS, "value": "0.2"}], "x")
    plan["expect"] = [{"what": "keep", "keep": 5, "says": "keep the rest"}]
    _model_propose(monkeypatch, app, plan)
    d = c.post("/api/propose", json={"user_id": 5, "request": "more pets, keep the rest"}).json()["draft"]
    _model_propose(monkeypatch, app, _reply(message="less", edits=[{"change_id": d["changes"][0]["id"], "set": {"value": "0.1"}}]))
    d2 = c.post("/api/propose", json={"user_id": 5, "request": "a bit less", "draft_id": d["draft_id"]}).json()["draft"]
    assert [g["says"] for g in d2["goal_checks"]] == ["keep the rest"]


# ---- independent review B1 of 27d4adc
def test_b1_f1_a_check_follows_the_draft_when_its_new_item_is_removed(store):
    d = store.new_draft(7, [{"op": "add_item", "item": {"title": "Alpha", "description": "a"}},
                            {"op": "add_item", "item": {"title": "Beta", "description": "b"}},
                            {"op": "place", "item_id": "new:2", "position": 1}], source="model", request="r",
                        expect=[{"what": "rank", "item_id": "new:1", "max_rank": 5, "says": "Alpha near the top"}])
    alpha = d["changes"][0]["id"]
    e = store.edit_draft(7, d["draft_id"], remove=alpha)
    g = e["goal_checks"][0]
    assert g["ok"] is False and "no longer in the draft" in g["observed"]


def test_b1_f1_a_check_on_a_new_category_follows_a_rename(store):
    d = store.new_draft(7, [{"op": "define", "label": "Cats", "definition": "c", "members": list(range(1, 11))},
                            {"op": "adjust", "target": {"kind": "custom", "value": "Cats"}, "value": "1"}], source="model", request="r",
                        expect=[{"what": "count", "target": {"kind": "custom", "value": "Cats"}, "max": 0, "says": "no cat videos"}])
    assert d["goal_checks"][0]["ok"] is False
    e = store.edit_draft(7, d["draft_id"], change_id=d["changes"][0]["id"], values={"label": "Kitties"})
    g = e["goal_checks"][0]
    assert g["ok"] is False and "Kitties" in g["observed"]


def test_b1_f2_removing_a_change_forgets_its_saved_correction(store):
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "0.2", "source": "model"}],
                        source="model", request="more food")
    store.edit_draft(7, d["draft_id"], change_id=d["changes"][0]["id"], values={"value": "0.4", "keep_correction": True})
    s = store.apply(7, d["draft_id"])
    assert [m["kind"] for m in s["memory"]] == ["correction"]
    s2 = store.remove_change(7, s["changes"][0]["id"])
    assert s2["memory"] == []
    s3 = store.undo(7)
    assert [m["kind"] for m in s3["memory"]] == ["correction"]
    r = store.new_draft(7, [{"op": "revoke", "change_id": s3["changes"][0]["id"]}], source="manual")
    assert [m["change"] for m in store.preview(7, r["draft_id"])["will_forget"]] == [s3["memory"][0]["change"]]


def test_b1_f3_a_reading_chosen_from_an_older_page_is_refused(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    alts = [{"summary": "Hide pets", "changes": [{"op": "hide", "target": PETS}]}]
    _model_propose(monkeypatch, app, _reply([{"op": "adjust", "target": PETS, "value": "0.2"}], "x", alternatives=alts))
    d = c.post("/api/propose", json={"user_id": 5, "request": "pets?"}).json()["draft"]
    r = c.post("/api/draft", json={"user_id": 5, "alternative_of": d["draft_id"], "alternative_index": 0, "summary": "Show only Exercise"})
    assert r.status_code == 409 and c.get(f"/api/draft?user_id=5&draft_id={d['draft_id']}").json()["used"] is False
    ok = c.post("/api/draft", json={"user_id": 5, "alternative_of": d["draft_id"], "alternative_index": 0, "summary": "Hide pets"})
    assert ok.status_code == 200


def test_b1_f4_a_follow_up_does_not_drop_a_change_it_does_not_name(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "define", "label": "Cats", "definition": "cats", "members": [1]},
                                                             {"op": "adjust", "target": {"kind": "custom", "value": "Cats"}, "value": "0.2"}]}).json()
    _model_propose(monkeypatch, app, _reply(message="removed the category", removes=[d["changes"][0]["id"]]))
    r = c.post("/api/propose", json={"user_id": 5, "request": "I don't need the Cats group", "draft_id": d["draft_id"]})
    assert r.status_code >= 400 and "without naming it" in r.json()["detail"]
    assert len(c.get(f"/api/draft?user_id=5&draft_id={d['draft_id']}").json()["changes"]) == 2


def test_b1_f5_a_follow_up_keeps_earlier_checks_unless_it_retires_them(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    plan = _reply([{"op": "adjust", "target": PETS, "value": "0.2"}], "x")
    plan["expect"] = [{"what": "count", "target": PETS, "min": 1, "says": "more pets"}]
    _model_propose(monkeypatch, app, plan)
    d = c.post("/api/propose", json={"user_id": 5, "request": "more pets"}).json()["draft"]
    fol = _reply([{"op": "hide", "target": HEALTH}], "hid health")
    fol["expect"] = [{"what": "count", "target": HEALTH, "max": 0, "says": "no health"}]
    _model_propose(monkeypatch, app, fol)
    d2 = c.post("/api/propose", json={"user_id": 5, "request": "and no health", "draft_id": d["draft_id"]}).json()["draft"]
    assert [g["says"] for g in d2["goal_checks"]] == ["more pets", "no health"]
    fol2 = _reply(message="pets back to normal", removes=[d2["changes"][0]["id"]])
    fol2["retire_checks"] = ["more pets"]
    _model_propose(monkeypatch, app, fol2)
    d3 = c.post("/api/propose", json={"user_id": 5, "request": "actually forget the pets", "draft_id": d["draft_id"]}).json()["draft"]
    assert [g["says"] for g in d3["goal_checks"]] == ["no health"]
    assert any("No longer checked" in n and "more pets" in n for n in d3["notes"])


def test_b1_f6_a_follow_up_from_an_older_page_is_refused_before_any_model_call(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model_propose(monkeypatch, app, _reply([{"op": "adjust", "target": PETS, "value": "0.2"}], "x"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "more pets"}).json()["draft"]
    c.post("/api/draft/edit", json={"user_id": 5, "draft_id": d["draft_id"], "change_id": d["changes"][0]["id"], "values": {"value": "0.3"}})
    seen = _calls(monkeypatch, app, _reply(message="less", edits=[{"change_id": d["changes"][0]["id"], "set": {"value": "0.1"}}]))
    r = c.post("/api/propose", json={"user_id": 5, "request": "less", "draft_id": d["draft_id"], "draft_rev": d["rev"]})
    assert r.status_code == 409 and seen == []


def test_b1_f7_no_repair_call_for_a_draft_that_went_stale_during_the_model_call(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model_propose(monkeypatch, app, _reply([{"op": "adjust", "target": PETS, "value": "0.2"}], "x"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "more pets"}).json()["draft"]
    store = app.state.store

    def reply(task, payload):
        if task == "propose" and seen == ["propose"]:
            m = store.new_draft(5, [{"op": "hide", "target": HEALTH}], source="manual")
            store.apply(5, m["draft_id"])          # the feed changes while the model answers
        return _reply(message="less", edits=[{"change_id": d["changes"][0]["id"], "set": {"value": "0.1"}}])
    seen = _calls(monkeypatch, app, reply)
    r = c.post("/api/propose", json={"user_id": 5, "request": "less", "draft_id": d["draft_id"]})
    assert r.status_code == 409 and seen == ["propose"]


# ---- independent review A1 of 27d4adc (first-time faculty use)
def test_a1_f1_a_check_can_say_an_item_should_be_gone(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "item", "value": 1}}], source="model", request="get rid of that one",
                        expect=[{"what": "gone", "item_id": 1, "says": "get rid of that one"},
                                {"what": "gone", "item_id": 3, "within": 10, "says": "item 3 out of my top ten"}])
    g = store.preview(7, d["draft_id"])["goal_checks"]
    assert [x["ok"] for x in g] == [True, False]


def test_a1_f2_a_count_rule_puts_what_it_pushes_out_just_below_the_first_n(store):
    # Pets items are 1, 6, 11, ... (i % 5 == 1); item 1 is first. "At least 4 Pets in the first 5" pulls 6, 11, 16 in.
    d = store.new_draft(7, [{"op": "count", "target": {"kind": "category", "value": "Pets"}, "within": 5, "min": 4}], source="manual")
    p = store.preview(7, d["draft_id"])
    before = store.state(7)["feed"]["ranked_ids"]
    after = store.ranking(7, draft_id=d["draft_id"], side="after", offset=0, limit=500)
    ids = [i["item_id"] for i in after["items"]]
    pushed = [i for i in before[:5] if i not in ids[:5]]
    assert pushed and all(5 <= ids.index(i) <= 5 + len(pushed) for i in pushed), (pushed, ids[:12])
    aff = next(a for a in p["affected"] if a["change_id"] == d["changes"][0]["id"])
    assert set(pushed) <= {m["item_id"] for m in aff["moves"]}


def test_a1_f4_a_follow_up_that_redefines_a_category_finds_its_members_again(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "define", "label": "Mine", "definition": "food", "members": [1, 2]}]}).json()
    _model_propose(monkeypatch, app, _reply(message="redefined", edits=[{"change_id": d["changes"][0]["id"], "set": {"definition": "pets clips"}}]))
    r = c.post("/api/propose", json={"user_id": 5, "request": "make it about pets", "draft_id": d["draft_id"]})
    assert r.status_code == 200, r.json()
    ch = r.json()["draft"]["changes"][0]
    # the test classifier matches the label's words ("mine") literally: nothing matches, so the old members go
    assert ch["definition"] == "pets clips" and {m["item_id"] for m in ch["members"]} != {1, 2}


def test_a1_f5_a_correction_is_saved_only_when_the_person_ticks_it(store):
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "0.2", "source": "model"}],
                        source="model", request="more food")
    e = store.edit_draft(7, d["draft_id"], change_id=d["changes"][0]["id"], values={"value": "0.4"})
    assert e["will_save"] == [] and e["changes"][0]["correctable"] == ["value"]
    e2 = store.edit_draft(7, d["draft_id"], change_id=d["changes"][0]["id"], values={"keep_correction": True})
    assert [w["kind"] for w in e2["will_save"]] == ["correction"]


def test_a1_f6_removing_an_applied_change_lists_the_items_it_acted_on(store):
    a = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "0.5"}], source="manual")
    cid = store.apply(7, a["draft_id"])["changes"][0]["id"]
    d = store.new_draft(7, [{"op": "revoke", "change_id": cid}], source="manual")
    aff = store.preview(7, d["draft_id"])["affected"][0]
    assert aff["count"] == 8                         # the 8 Food items of the test catalogue


def test_a1_f7_just_explain_leaves_no_empty_draft_and_keeps_the_answer(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    opts = [{"summary": "Just explain, change nothing", "changes": []},
            {"summary": "Show fewer scam stories", "changes": [{"op": "adjust", "target": HEALTH, "value": "-0.2"}]}]
    _model_propose(monkeypatch, app, _reply(message="It ranks first because the ranker scores it highest.", alternatives=opts,
                                            status="needs_input"))
    assert c.post("/api/propose", json={"user_id": 5, "request": "why is that at the top?"}).json()["draft"] is None
    r = c.post("/api/draft", json={"user_id": 5, "from_question": True, "alternative_index": 0, "summary": "Just explain, change nothing"})
    assert r.status_code == 200 and r.json()["draft"] is None and "ranker scores it highest" in r.json()["message"]
    s = c.get("/api/state?user_id=5").json()
    assert s["latest_draft"] is None and s["pending_question"] is None


def test_a1_f8_the_draft_names_items_and_the_time_taken(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model_propose(monkeypatch, app, _reply([{"op": "hide", "target": PETS, "except": [{"kind": "item", "value": 1}]}], "x"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "no pets except the first"}).json()["draft"]
    assert d["titles"].get("1") or d["titles"].get(1)
    assert isinstance(d["elapsed_s"], float)


def test_a1_f10_the_check_round_sees_stacked_boosts(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    plan = _reply([{"op": "adjust", "target": PETS, "value": "0.5"}, {"op": "adjust", "target": {"kind": "tag", "value": "cat"}, "value": "0.5"}], "x")
    _model_propose(monkeypatch, app, plan)
    payloads = []
    real = app.state.llm.complete
    monkeypatch.setattr(app.state.llm, "complete", lambda task, system, payload, schema: (payloads.append((task, payload)) or real(task, system, payload, schema)))
    c.post("/api/propose", json={"user_id": 5, "request": "more pets and cats"})
    chk = next(p for t, p in payloads if t == "check")
    assert any(s["total"] == 1.0 and len(s["changes"]) == 2 for s in chk["computed_result"]["stacked"])


def test_an_optional_request_log_records_each_call_for_audit(files, monkeypatch, tmp_path):  # noqa: F811
    log = tmp_path / "requests.jsonl"
    monkeypatch.setenv("FEEDCTRL_REQUEST_LOG", str(log))
    c, _ = client(files)
    assert c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "hide", "target": PETS}]}).status_code == 200
    c.get("/api/search?user_id=5&q=pets")
    import json
    rows = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert [(r["method"], r["path"], r["status"]) for r in rows] == [("POST", "/api/draft", 200), ("GET", "/api/search", 200)]
    assert rows[0]["body"]["user_id"] == 5 and "q=pets" in rows[1]["query"]


# ---- independent review B2 of 7f62b50
def test_b2_f1_a_follow_ups_new_category_gets_its_own_new_item(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model_propose(monkeypatch, app, _reply([{"op": "add_item", "item": {"title": "Grandma dumpling recipe", "description": "food"}}], "x"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "add my dumpling clip"}).json()["draft"]
    dumpling = d["changes"][0]["item"]["item_id"]
    _model_propose(monkeypatch, app, _reply([{"op": "add_item", "item": {"title": "Kayak trip", "description": "river"}},
                                             {"op": "define", "label": "Kayak", "definition": "kayak videos"},
                                             {"op": "adjust", "target": {"kind": "custom", "value": "Kayak"}, "value": "0.3"}], "y"))
    r = c.post("/api/propose", json={"user_id": 5, "request": "add Kayak trip, group kayak videos, more of them", "draft_id": d["draft_id"]})
    assert r.status_code == 200, r.json()
    ch = r.json()["draft"]["changes"]
    kayak = next(x for x in ch if x["op"] == "add_item" and x["item"]["title"] == "Kayak trip")["item"]["item_id"]
    members = {m["item_id"] for m in next(x for x in ch if x["op"] == "define")["members"]}
    assert kayak in members and dumpling not in members


def test_b2_f2_redefining_a_category_keeps_the_drafts_own_new_items_in_view(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "add_item", "item": {"title": "Kayak fun", "description": "river"}},
                                                             {"op": "define", "label": "Kayak", "definition": "boats", "members": ["new:1"]}]}).json()
    kayak = d["changes"][0]["item"]["item_id"]
    did = next(x for x in d["changes"] if x["op"] == "define")["id"]
    _model_propose(monkeypatch, app, _reply(message="redefined", edits=[{"change_id": did, "set": {"definition": "kayak videos"}}]))
    r = c.post("/api/propose", json={"user_id": 5, "request": "make it kayak videos", "draft_id": d["draft_id"]})
    assert r.status_code == 200, r.json()
    assert kayak in {m["item_id"] for m in next(x for x in r.json()["draft"]["changes"] if x["op"] == "define")["members"]}


def test_b2_f3_a_check_stays_with_its_category_through_a_swap_and_later_follow_ups(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    plan = _reply([{"op": "define", "label": "A", "definition": "a", "members": None},
                   {"op": "define", "label": "B", "definition": "b", "members": None}], "x")
    d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "define", "label": "A", "definition": "a", "members": [1, 2, 3]},
                                                             {"op": "define", "label": "B", "definition": "b", "members": [29]}]}).json()
    store = app.state.store
    dd = store.user(5).drafts[d["draft_id"]]
    dd["expect"] = F.bind_expect(dd, [{"what": "count", "target": {"kind": "custom", "value": "A"}, "max": 0, "says": "none of A"}])
    ida, idb = dd["changes"][0]["id"], dd["changes"][1]["id"]
    _model_propose(monkeypatch, app, _reply(message="swapped", edits=[{"change_id": ida, "set": {"label": "B"}}, {"change_id": idb, "set": {"label": "A"}}]))
    c.post("/api/propose", json={"user_id": 5, "request": "swap the names", "draft_id": d["draft_id"]})
    _model_propose(monkeypatch, app, _reply([{"op": "sort", "by": "score"}], "sorted"))
    r = c.post("/api/propose", json={"user_id": 5, "request": "and sort by score", "draft_id": d["draft_id"]}).json()["draft"]
    g = next(x for x in r["goal_checks"] if x["says"] == "none of A")
    assert "'B'" in g["observed"] and g["ok"] is False          # still the category with items 1-3, now called B
    del plan


def test_b2_f4_two_at_least_rules_do_not_undo_each_other(store):
    d = store.new_draft(7, [{"op": "count", "target": {"kind": "category", "value": "Pets"}, "within": 5, "min": 2},
                            {"op": "count", "target": {"kind": "category", "value": "Travel"}, "within": 5, "min": 3}], source="manual")
    p = store.preview(7, d["draft_id"])
    top = store.ranking(7, draft_id=d["draft_id"], side="after", offset=0, limit=5)["items"]
    cats = [i["categories"][0] for i in top]
    assert cats.count("Pets") >= 2 and cats.count("Travel") >= 3, cats
    assert not [n for n in p["after"]["notes"] if "not met" in n]


def test_b2_f6_the_model_only_suggests_a_lasting_preference(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model_propose(monkeypatch, app, _reply([{"op": "hide", "target": HEALTH, "remember": True}], "from now on, no health"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "from now on no health videos"}).json()["draft"]
    assert d["changes"][0]["remember"] is False and d["changes"][0]["suggest_remember"] is True and d["will_save"] == []
    e = c.post("/api/draft/edit", json={"user_id": 5, "draft_id": d["draft_id"], "change_id": d["changes"][0]["id"], "values": {"remember": True}}).json()
    assert [w["kind"] for w in e["will_save"]] == ["preference"]


# ---- independent review A2 of 7f62b50
def test_a2_f1_a_part_the_app_cannot_do_is_listed_as_not_met(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}}], source="model", request="r",
                        expect=[{"what": "count", "target": {"kind": "category", "value": "News"}, "max": 0, "says": "no news"},
                                {"what": "unsupported", "says": "keep clips over a minute out", "why": "videos have no length"}])
    g = store.preview(7, d["draft_id"])["goal_checks"]
    assert [x["ok"] for x in g] == [True, False] and "cannot be done: videos have no length" in g[1]["observed"]


def test_a2_f3_a_lasting_preference_keeps_its_change_to_apply_again(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}, "remember": True}], source="manual")
    s = store.apply(7, d["draft_id"])
    spec = s["memory"][0]["spec"]
    assert spec == {"op": "hide", "target": {"kind": "category", "value": "News"}, "except": []}
    store.reset(7)
    again = store.new_draft(7, [{**spec, "remember": True}], source="manual")
    assert again["changes"][0]["text"] == s["changes"][0]["text"]


def test_a2_f9_a_redefinition_in_words_keeps_the_members_evidence(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "define", "label": "Pets clip", "definition": "x", "members": [1]}]}).json()
    _model_propose(monkeypatch, app, _reply(message="redefined", edits=[{"change_id": d["changes"][0]["id"], "set": {"definition": "pets clips"}}]))
    r = c.post("/api/propose", json={"user_id": 5, "request": "make it pets clips", "draft_id": d["draft_id"]}).json()["draft"]
    m = r["changes"][0]["members"]
    assert m and all(x.get("quote") for x in m)


def test_a_fresh_start_reset_cannot_be_undone_past(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}}], source="manual")
    store.apply(7, d["draft_id"])
    open_draft = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "Food"}}], source="manual")
    store.reset(7, memory=True, clear_history=True)
    with pytest.raises(F.FeedError, match="Nothing to undo"):
        store.undo(7)
    with pytest.raises(F.FeedError):
        store.apply(7, open_draft["draft_id"])
    assert store.state(7)["changes"] == []


# ---- independent review B3 of c335380
def test_b3_f1_a_model_follow_up_cannot_tick_a_lasting_preference(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model_propose(monkeypatch, app, _reply([{"op": "hide", "target": HEALTH}], "x"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "no health"}).json()["draft"]
    _model_propose(monkeypatch, app, _reply(message="kept", edits=[{"change_id": d["changes"][0]["id"], "set": {"remember": True}}]))
    d2 = c.post("/api/propose", json={"user_id": 5, "request": "from now on keep it that way", "draft_id": d["draft_id"]}).json()["draft"]
    ch = d2["changes"][0]
    assert ch["remember"] is False and ch.get("suggest_remember") is True and d2["will_save"] == []
    s = c.post("/api/apply", json={"user_id": 5, "draft_id": d["draft_id"]}).json()
    assert s["memory"] == []


def test_b3_f2_recompute_keeps_the_persons_tick(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}, "remember": True, "source": "model"}],
                        source="model", request="never news")
    store.edit_draft(7, d["draft_id"], change_id=d["changes"][0]["id"], values={"remember": True})
    o = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "Food"}}], source="manual")
    store.apply(7, o["draft_id"])
    nd = store.rebase(7, d["draft_id"])
    assert nd["changes"][0]["remember"] is True and [w["kind"] for w in nd["will_save"]] == ["preference"]


def test_b3_f3_count_rules_that_can_both_be_met_are_met(store):
    # Pets items carry the tag "petstag"; "at least 3 Pets" and "at most 0 petstag-and-Pets via the tag" conflict, so use
    # two labels that overlap partly: Food items, and the "spicy" tag carried by odd Food items.
    d = store.new_draft(7, [{"op": "count", "target": {"kind": "category", "value": "Food"}, "within": 10, "min": 3},
                            {"op": "count", "target": {"kind": "tag", "value": "spicy"}, "within": 10, "max": 0}], source="manual")
    p = store.preview(7, d["draft_id"])
    top = store.ranking(7, draft_id=d["draft_id"], side="after", offset=0, limit=10)["items"]
    assert sum(1 for i in top if "Food" in i["categories"]) >= 3 and not any("spicy" in i["tags"] for i in top), top
    assert not [n for n in p["after"]["notes"] if "not met" in n or "remain" in n]


def test_b3_f4_a_preference_records_the_category_it_needs(store):
    d = store.new_draft(7, [{"op": "define", "label": "Mine", "definition": "mine", "members": [1, 2]},
                            {"op": "adjust", "target": {"kind": "custom", "value": "Mine"}, "value": "0.3", "remember": True}], source="manual")
    s = store.apply(7, d["draft_id"])
    assert s["memory"][0]["needs"] == [{"op": "define", "label": "Mine", "definition": "mine", "members": [1, 2]}]


def test_b3_f5_a_follow_up_can_put_an_item_into_a_new_category(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "define", "label": "Home cooking", "definition": "x", "members": [1]}]}).json()
    did = d["changes"][0]["id"]
    rep = _reply([{"op": "add_item", "item": {"title": "My dumplings", "description": "d"}}], "added",
                 edits=[{"change_id": did, "set": {}, "add_members": ["new:1"]}])
    _model_propose(monkeypatch, app, rep)
    r = c.post("/api/propose", json={"user_id": 5, "request": "add My dumplings, it belongs in Home cooking too", "draft_id": d["draft_id"]})
    assert r.status_code == 200, r.json()
    ch = r.json()["draft"]["changes"]
    new = next(x for x in ch if x["op"] == "add_item")["item"]["item_id"]
    assert {m["item_id"] for m in next(x for x in ch if x["op"] == "define")["members"]} == {1, new}


def test_b3_f6_apply_is_refused_after_an_undo_in_another_tab(store):
    p = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "Food"}, "remember": True}], source="manual")
    mid = store.apply(7, p["draft_id"])["memory"][0]["id"]
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}}], source="manual")
    seen = store.state(7)["history_rev"]
    store.edit_memory(7, mid, delete=True)              # another tab: a memory-only step and its Undo (the feed is the same)
    store.undo(7)
    with pytest.raises(F.FeedError, match="another tab"):
        store.apply(7, d["draft_id"], expect=seen)


def test_b3_f7_a_check_on_a_label_that_does_not_exist_is_not_met(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}}], source="model", request="r",
                        expect=[{"what": "count", "target": {"kind": "category", "value": "Dogs"}, "max": 0, "says": "no dog videos"}])
    g = store.preview(7, d["draft_id"])["goal_checks"][0]
    assert g["ok"] is False and "no label" in g["observed"]


def test_b3_f8_drafting_a_preference_again_replaces_the_entry_not_in_force(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}, "remember": True}], source="manual")
    s = store.apply(7, d["draft_id"])
    store.reset(7)
    again = store.new_draft(7, [{**s["memory"][0]["spec"], "remember": True}], source="manual")
    s2 = store.apply(7, again["draft_id"])
    assert [m["kind"] for m in s2["memory"]] == ["preference"] and s2["memory"][0]["change_id"] == s2["changes"][0]["id"]


def test_b3_f9_a_check_listed_again_is_not_reported_as_retired():
    from feedctrl.feed_llm import merge_checks
    old = [{"what": "count", "target": {"kind": "custom", "value": "A"}, "max": 0, "says": "none of A"}]
    new = [{"what": "count", "target": {"kind": "custom", "value": "B"}, "max": 0, "says": "none of A"}]
    kept, gone = merge_checks(old, new, ["none of A"])
    assert gone == [] and [e["says"] for e in kept] == ["none of A"]


def test_b3_f10_removing_a_new_category_says_what_went_with_it(store):
    d = store.new_draft(7, [{"op": "define", "label": "Mine", "definition": "m", "members": [1]},
                            {"op": "adjust", "target": {"kind": "custom", "value": "Mine"}, "value": "0.2"}], source="manual")
    e = store.edit_draft(7, d["draft_id"], remove=d["changes"][0]["id"])
    assert e["changes"] == [] and any("Removed together with" in n and "your category 'Mine'" in n for n in e["notes"])


def test_b3_f11_members_found_again_keep_a_summary(store):
    d = store.new_draft(7, [{"op": "define", "label": "C", "definition": "x", "members": [5]}], source="manual")
    e = store.edit_draft(7, d["draft_id"], change_id=d["changes"][0]["id"],
                         values={"members": [{"item_id": 6, "quote": "about pets", "field": "description", "reason": "r"}]})
    assert "1 item found" in e["changes"][0]["matches_note"]


# ---- independent review A3 of c335380
def test_a3_m1_a_new_item_can_join_a_category_of_mine(store):
    d = store.new_draft(7, [{"op": "define", "label": "Hands at work", "definition": "crafts", "members": [1, 2]}], source="manual")
    store.apply(7, d["draft_id"])
    e = store.new_draft(7, [{"op": "add_item", "item": {"title": "My pottery", "description": "d", "your_categories": ["Hands at work"]}},
                            {"op": "adjust", "target": {"kind": "custom", "value": "Hands at work"}, "value": "1"}], source="model", request="r")
    new = e["changes"][0]["item"]["item_id"]
    assert "in your category 'Hands at work'" in e["changes"][0]["text"]
    after = store.ranking(7, draft_id=e["draft_id"], side="after", offset=0, limit=5)["items"]
    assert new in [i["item_id"] for i in after]                 # boosted with the category: it is a member in the preview
    s = store.apply(7, e["draft_id"])
    assert new in {m["item_id"] if isinstance(m, dict) else m for m in s["custom"]["Hands at work"]["members"]}
    s2 = store.undo(7)
    assert new not in {m["item_id"] if isinstance(m, dict) else m for m in s2["custom"]["Hands at work"]["members"]}


def test_a3_m3_the_page_knows_which_draft_the_models_words_describe(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model_propose(monkeypatch, app, _reply([{"op": "adjust", "target": PETS, "value": "0.2"}], "x"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "more pets"}).json()["draft"]
    assert d["words_rev"] == d["rev"]
    e = c.post("/api/draft/edit", json={"user_id": 5, "draft_id": d["draft_id"], "change_id": d["changes"][0]["id"], "values": {"value": "0.3"}}).json()
    assert e["words_rev"] == d["words_rev"] and e["rev"] != e["words_rev"]


def test_a3_m5_every_language_reply_says_its_cost_and_a_reading_keeps_the_checks(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model_propose(monkeypatch, app, _reply(message="It is first because the ranker likes it.", status="draft"))
    r = c.post("/api/propose", json={"user_id": 5, "request": "why is that first?"}).json()
    assert r["draft"] is None and r["calls_this_request"] >= 1 and "cost_usd_this_request" in r
    alt = {"summary": "Hide pets instead", "changes": [{"op": "hide", "target": PETS}]}
    plan = _reply([{"op": "adjust", "target": PETS, "value": "-0.2"}], "fewer pets", alternatives=[alt])
    plan["expect"] = [{"what": "count", "target": PETS, "max": 1, "says": "fewer pets"}]
    _model_propose(monkeypatch, app, plan)
    d = c.post("/api/propose", json={"user_id": 5, "request": "fewer pets"}).json()["draft"]
    a = c.post("/api/draft", json={"user_id": 5, "alternative_of": d["draft_id"], "alternative_index": 0, "summary": "Hide pets instead"}).json()
    assert [g["says"] for g in a["goal_checks"]] == ["fewer pets"] and a["goal_checks"][0]["ok"] is True and a["calls"]


def test_audit_aids_full_call_ledger_and_request_log_flag(files, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("FEEDCTRL_REQUEST_LOG", str(tmp_path / "r.jsonl"))
    c, app = client(files)
    assert c.get("/api/status").json()["request_log"] is True
    app.state.ledger.calls.extend({"task": "x", "cost_usd": 0.0} for _ in range(250))
    assert len(c.get("/api/calls").json()["calls"]) == 200 and len(c.get("/api/calls?all=1").json()["calls"]) == 250


# ---- independent review B4 of 83ed5b0
def test_b4_f1_apply_forgets_only_what_the_page_listed(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}, "remember": True}], source="manual")
    s = store.apply(7, d["draft_id"])
    mid = s["memory"][0]["id"]
    store.edit_memory(7, mid, delete=True)                        # tab B forgets it
    r = store.new_draft(7, [{"op": "revoke", "change_id": s["changes"][0]["id"]}], source="manual")
    shown = [m["id"] for m in store.preview(7, r["draft_id"])["will_forget"]]
    assert shown == []                                            # the page lists nothing to forget
    store.undo(7)                                                 # tab B: the preference is back
    with pytest.raises(F.FeedError, match="would forget"):
        store.apply(7, r["draft_id"], forget=shown)
    assert [m["id"] for m in store.state(7)["memory"]] == [mid]


def test_b4_f2_count_rules_with_different_windows_are_all_met(store):
    # "first 2: exactly 2 Food" with "first 5: at least 1 Travel" (rule by rule, the second undid the first)
    d = store.new_draft(7, [{"op": "count", "target": {"kind": "category", "value": "Food"}, "within": 2, "min": 2, "max": 2},
                            {"op": "count", "target": {"kind": "category", "value": "Travel"}, "within": 5, "min": 2}], source="manual")
    p = store.preview(7, d["draft_id"])
    top = [i["categories"][0] for i in store.ranking(7, draft_id=d["draft_id"], side="after", offset=0, limit=5)["items"]]
    assert top[:2] == ["Food", "Food"] and top.count("Travel") >= 2, top
    assert not [n for n in p["after"]["notes"] if "not met" in n or "can be shown" in n]


def test_b4_f3_a_preference_on_a_category_with_an_added_item_needs_the_item_too(store):
    d = store.new_draft(7, [{"op": "add_item", "item": {"title": "Mine", "description": "d"}},
                            {"op": "define", "label": "Mix", "definition": "m", "members": [1, "new:1"]},
                            {"op": "adjust", "target": {"kind": "custom", "value": "Mix"}, "value": "0.3", "remember": True}], source="manual")
    s = store.apply(7, d["draft_id"])
    needs = s["memory"][0]["needs"]
    assert [n["op"] for n in needs] == ["define", "add_item"] and needs[1]["item"]["title"] == "Mine"


def test_b4_f4_a_reading_keeps_a_check_on_its_own_new_item(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    alt = {"summary": "At #1 instead", "changes": [{"op": "add_item", "item": {"title": "My clip", "description": "d"}},
                                                   {"op": "place", "item_id": "new:1", "position": 1}]}
    plan = _reply([{"op": "add_item", "item": {"title": "My clip", "description": "d"}}, {"op": "place", "item_id": "new:1", "position": 3}],
                  "at #3", alternatives=[alt])
    plan["expect"] = [{"what": "rank", "item_id": "new:1", "max_rank": 3, "says": "my clip near the top"}]
    _model_propose(monkeypatch, app, plan)
    d = c.post("/api/propose", json={"user_id": 5, "request": "add my clip near the top"}).json()["draft"]
    a = c.post("/api/draft", json={"user_id": 5, "alternative_of": d["draft_id"], "alternative_index": 0, "summary": "At #1 instead"}).json()
    g = a["goal_checks"][0]
    assert g["ok"] is True and g["observed"].startswith("rank 1")


def test_b4_f5_a_model_edit_of_my_change_does_not_show_my_values_as_my_edits(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "adjust", "target": PETS, "value": "0.2"}]}).json()
    c.post("/api/draft/edit", json={"user_id": 5, "draft_id": d["draft_id"], "change_id": d["changes"][0]["id"], "values": {"value": "0.3"}})
    _model_propose(monkeypatch, app, _reply(message="kept item 1", edits=[{"change_id": d["changes"][0]["id"], "set": {"except": [{"kind": "item", "value": 1}]}}]))
    r = c.post("/api/propose", json={"user_id": 5, "request": "but keep item 1", "draft_id": d["draft_id"]}).json()["draft"]
    ch = r["changes"][0]
    # the page shows "Edited by you" for a model change whose shown value differs from the model's proposal
    assert ch["value"] == "0.30000" and ch["proposed"]["value"] == ch["value"] and ch["edited"] is False and r["will_save"] == []


def test_b4_f6_replacing_an_old_preference_is_listed_as_forgotten(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}, "remember": True}], source="manual")
    s = store.apply(7, d["draft_id"])
    store.reset(7)
    again = store.new_draft(7, [{**s["memory"][0]["spec"], "remember": True}], source="manual")
    p = store.preview(7, again["draft_id"])
    assert [m["id"] for m in p["will_forget"]] == [s["memory"][0]["id"]]


def test_b4_f7_a_check_on_an_item_that_does_not_exist_is_not_met(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}}], source="model", request="r",
                        expect=[{"what": "gone", "item_id": 987654, "says": "that one gone"}])
    g = store.preview(7, d["draft_id"])["goal_checks"][0]
    assert g["ok"] is False and "no item" in g["observed"]


def test_b4_f8_a_redefinition_keeps_the_new_item_the_request_put_in(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "add_item", "item": {"title": "Zz unrelated", "description": "x"}},
                                                             {"op": "define", "label": "Mine", "definition": "a", "members": [1, "new:1"]}]}).json()
    new = d["changes"][0]["item"]["item_id"]
    did = next(x for x in d["changes"] if x["op"] == "define")["id"]
    _model_propose(monkeypatch, app, _reply(message="redefined", edits=[{"change_id": did, "set": {"definition": "pets clips"}}]))
    r = c.post("/api/propose", json={"user_id": 5, "request": "make it about pets", "draft_id": d["draft_id"]}).json()["draft"]
    assert new in {m["item_id"] for m in next(x for x in r["changes"] if x["op"] == "define")["members"]}


# ---- independent review A4 of 83ed5b0
def test_a4_f1_a_reply_without_a_draft_says_how_long_it_took(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model_propose(monkeypatch, app, _reply(message="Thanks!", status="draft"))
    r = c.post("/api/propose", json={"user_id": 5, "request": "love it"}).json()
    assert r["draft"] is None and isinstance(r["elapsed_s"], float)


def test_a4_f2_a_suggested_preference_says_nothing_is_saved_without_a_tick(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model_propose(monkeypatch, app, _reply([{"op": "hide", "target": HEALTH, "remember": True}], "saved as a lasting preference"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "from now on no health"}).json()["draft"]
    assert d["will_save"] == [] and any("Nothing is saved to memory unless you tick" in n for n in d["notes"])


def test_a4_f3_a_rule_for_later_arrivals_needs_a_label_arrivals_carry(store):
    d = store.new_draft(7, [{"op": "define", "label": "Scams", "definition": "scams", "members": [1]}], source="manual")
    store.apply(7, d["draft_id"])
    with pytest.raises(F.FeedError, match="later arrivals needs a KuaiRec"):
        store.new_draft(7, [{"op": "watch", "target": {"kind": "custom", "value": "Scams"}, "then": {"op": "hide"}}], source="manual")


def test_each_model_call_in_the_ledger_has_its_time():
    from feedctrl.llm_providers import Ledger
    led = Ledger()
    r = led.reserve(0.01)
    c = led.settle(r, {"task": "propose", "error": "provider down"})
    assert isinstance(c["at"], float)


# ---- independent review A5 of 1cbbefd
def test_a5_f2_a_card_names_only_the_rules_that_moved_it(store):
    d = store.new_draft(7, [{"op": "count", "target": {"kind": "category", "value": "Travel"}, "within": 5, "min": 3},
                            {"op": "count", "target": {"kind": "category", "value": "Health"}, "within": 5, "max": 0}], source="manual")
    store.apply(7, d["draft_id"])
    texts = {c["id"]: c["text"] for c in store.state(7)["changes"]}
    for card in store.state(7)["feed"]["items"][:5]:
        for line in card["changes"]:
            if line.startswith("Moved by the rule") and "Health" in line:
                assert "Health" in card["categories"] or card["rank"] > 5, card
            if line.startswith("Moved by the rule") and "Travel" in line:
                assert "Travel" in card["categories"], card
    assert texts


def test_a5_f1_the_model_sees_what_acts_on_each_visible_item_and_its_categories(store):
    from feedctrl.feed_llm import evidence
    d = store.new_draft(7, [{"op": "define", "label": "Mine", "definition": "m", "members": [1]},
                            {"op": "adjust", "target": {"kind": "custom", "value": "Mine"}, "value": "0.3", "remember": True}], source="manual")
    store.apply(7, d["draft_id"])
    p = evidence(store, 7, "why is item 1 first?")
    top = next(x for x in p["feed_top20"] if x["item_id"] == 1)
    assert top["your_categories"] == ["Mine"] and any("your category 'Mine'" in t for t in top["changes_acting_on_it"])
    assert [a["saved_as_lasting_preference"] for a in p["applied_changes"]] == [True]


def test_a5_f6_change_ids_in_the_models_words_become_their_text(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    m = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "hide", "target": HEALTH}]}).json()
    st = c.post("/api/apply", json={"user_id": 5, "draft_id": m["draft_id"]}).json()
    hid = st["changes"][0]["id"]
    _model_propose(monkeypatch, app, _reply([{"op": "revoke", "change_id": hid}], f"I removed change {hid}.",
                                            assumptions=[f"You meant {hid}."]))
    r = c.post("/api/propose", json={"user_id": 5, "request": "health back"}).json()
    assert hid not in r["message"] and hid not in " ".join(r["draft"]["assumptions"]) and "Hide: KuaiRec category 'Health'" in r["message"]
    assert r["draft"]["calls_this_request"] >= 1


# ---- independent review B5 of 1cbbefd
def test_b5_f1_the_most_count_rules_that_fit_together_are_met(store):
    # three rules: the first two fit together, the third conflicts with them
    d = store.new_draft(7, [{"op": "count", "target": {"kind": "category", "value": "Travel"}, "within": 5, "min": 2},
                            {"op": "count", "target": {"kind": "category", "value": "Food"}, "within": 5, "min": 2},
                            {"op": "count", "target": {"kind": "category", "value": "Pets"}, "within": 5, "min": 3}], source="manual")
    top = [i["categories"][0] for i in store.ranking(7, draft_id=d["draft_id"], side="after", offset=0, limit=5)["items"]]
    assert top.count("Travel") >= 2 and top.count("Food") >= 2, top
    notes = store.preview(7, d["draft_id"])["after"]["notes"]
    assert any("Pets" in n and "cannot be met together" in n for n in notes) and not any("can be shown" in n for n in notes)


def test_b5_f2_f6_memory_and_dials_name_the_step_the_page_saw(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}, "remember": True}], source="manual")
    seen = store.apply(7, d["draft_id"])["history_rev"]
    store.set_dials(7, {"like_weight": "0.3"}, expect=seen)          # another tab
    with pytest.raises(F.FeedError, match="another tab"):
        store.edit_memory(7, reset=True, expect=seen)
    with pytest.raises(F.FeedError, match="another tab"):
        store.set_dials(7, {"dislike_weight": "0.3"}, expect=seen)


def test_b5_f3_a_gone_check_is_met_when_the_new_item_is_removed(store):
    d = store.new_draft(7, [{"op": "add_item", "item": {"title": "A", "description": "a"}}], source="model", request="r",
                        expect=[{"what": "gone", "item_id": "new:1", "says": "remove the first video I added"}])
    e = store.edit_draft(7, d["draft_id"], remove=d["changes"][0]["id"])
    assert e["goal_checks"][0]["ok"] is True


def test_b5_f4_drafting_a_preference_again_replaces_its_entry_even_with_a_new_item_id(store):
    d = store.new_draft(7, [{"op": "add_item", "item": {"title": "Mine", "description": "d"}},
                            {"op": "place", "item_id": "new:1", "position": 1, "remember": True}], source="manual")
    s = store.apply(7, d["draft_id"])
    mid = s["memory"][0]["id"]
    store.reset(7)
    again = store.new_draft(7, [{"op": "add_item", "item": {"title": "Mine", "description": "d"}},
                                {"op": "place", "item_id": "new:1", "position": 1, "remember": True, "replaces_memory": mid}], source="manual")
    assert [m["id"] for m in store.preview(7, again["draft_id"])["will_forget"]] == [mid]
    s2 = store.apply(7, again["draft_id"])
    assert len([m for m in s2["memory"] if m["kind"] == "preference"]) == 1


def test_b5_f7_a_reading_is_chosen_from_the_revision_the_page_showed(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    alt = {"summary": "Hide pets", "changes": [{"op": "hide", "target": PETS}]}
    _model_propose(monkeypatch, app, _reply([{"op": "adjust", "target": PETS, "value": "-0.2"}], "x", alternatives=[alt]))
    d = c.post("/api/propose", json={"user_id": 5, "request": "fewer pets"}).json()["draft"]
    c.post("/api/draft/edit", json={"user_id": 5, "draft_id": d["draft_id"], "change_id": d["changes"][0]["id"], "values": {"value": "-0.3"}})
    r = c.post("/api/draft", json={"user_id": 5, "alternative_of": d["draft_id"], "alternative_index": 0, "summary": "Hide pets", "draft_rev": d["rev"]})
    assert r.status_code == 409


def test_b5_f8_a_check_without_a_limit_checks_nothing(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}}], source="model", request="r",
                        expect=[{"what": "count", "target": {"kind": "category", "value": "Food"}, "says": "some food"},
                                {"what": "keep", "says": "keep the rest"}])
    assert [g["ok"] for g in store.preview(7, d["draft_id"])["goal_checks"]] == [False, False]


# ---- independent review A6 of faf8d1a
def test_a6_f1_the_draft_states_what_the_preview_shows_in_the_apps_words(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "Food"}, "remember": True}], source="manual")
    p = store.preview(7, d["draft_id"])
    assert p["facts"][0].startswith(f"Top ten after Apply: {len(p['entered'])} enter") and f"{len(p['left'])} leave" in p["facts"][0]
    assert "Apply saves to memory: Hide: KuaiRec category 'Food'" in p["facts"][2]
    e = store.edit_draft(7, d["draft_id"], change_id=d["changes"][0]["id"], values={"remember": False})
    assert "Apply saves to memory: nothing" in e["facts"][2]


def test_a6_f6_the_model_sees_ranks_21_to_50(store):
    from feedctrl.feed_llm import evidence
    p = evidence(store, 7, "what is in my top fifty?")
    assert [x["rank"] for x in p["feed_ranks_21_to_50"]] == list(range(21, 41))     # the test catalogue has 40 items


def test_a6_f7_the_undo_notice_does_not_cut_a_word(store):
    changes = [{"op": "adjust", "target": {"kind": "category", "value": c}, "value": "0.1"} for c in ("Food", "Pets", "News", "Health", "Travel")] * 3
    d = store.new_draft(7, changes[:12], source="manual")
    store.apply(7, d["draft_id"])
    label = store.undo(7)["undone"]
    assert label.endswith("…") and not label[:-2].endswith("Kuai")


# ---- independent review B6 of faf8d1a
def test_b6_f2_two_impossible_parts_are_two_checks():
    from feedctrl.feed_llm import merge_checks
    old = [{"what": "unsupported", "says": "shorter than 20 seconds", "why": "no length"}]
    kept, gone = merge_checks(old, [{"what": "unsupported", "says": "only 4K", "why": "no resolution"}], [])
    assert [e["says"] for e in kept] == ["shorter than 20 seconds", "only 4K"] and gone == []


def test_b6_f3_running_out_of_search_is_not_called_a_conflict(store, monkeypatch):
    monkeypatch.setattr(F._solve_counts, "__defaults__", (1,))          # a search budget of one step
    d = store.new_draft(7, [{"op": "count", "target": {"kind": "category", "value": "Travel"}, "within": 10, "min": 3},
                            {"op": "count", "target": {"kind": "category", "value": "Food"}, "within": 10, "min": 3}], source="manual")
    notes = store.preview(7, d["draft_id"])["after"]["notes"]
    assert not any("cannot be met together" in n or "conflicts with the other count rules" in n for n in notes)
    top = [i["categories"][0] for i in store.ranking(7, draft_id=d["draft_id"], side="after", offset=0, limit=10)["items"]]
    assert top.count("Travel") >= 3 and top.count("Food") >= 3          # the rule-by-rule method still meets them here


def test_b6_f4_checks_that_always_pass_check_nothing(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}}], source="model", request="r",
                        expect=[{"what": "rank", "item_id": 1, "says": "item 1 somewhere"},
                                {"what": "keep", "keep": 0, "says": "keep nothing"},
                                {"what": "count", "target": {"kind": "category", "value": "Food"}, "min": 0, "says": "any food"},
                                {"what": "eligible", "says": "no item"}])
    g = store.preview(7, d["draft_id"])["goal_checks"]
    assert [x["ok"] for x in g] == [False] * 4 and all("checks nothing" in x["observed"] for x in g)


def test_b6_f5_a_later_arrival_names_the_step_the_page_saw(store):
    seen = store.state(7)["history_rev"]
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}}], source="manual")
    store.apply(7, d["draft_id"])
    with pytest.raises(F.FeedError, match="another tab"):
        store.replay_next(7, expect=seen)


def test_b6_f7_an_option_is_chosen_from_the_question_the_page_showed(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    opt = {"summary": "Hide pets", "changes": [{"op": "hide", "target": PETS}]}
    _model_propose(monkeypatch, app, _reply(message="Which?", alternatives=[opt], status="needs_input"))
    c.post("/api/propose", json={"user_id": 5, "request": "the animal ones"})
    q1 = c.get("/api/state?user_id=5").json()["pending_question"]["id"]
    c.post("/api/propose", json={"user_id": 5, "request": "the animal ones again"})   # another tab asks again
    r = c.post("/api/draft", json={"user_id": 5, "from_question": True, "alternative_index": 0, "summary": "Hide pets", "question_id": q1})
    assert r.status_code == 409


def test_b6_f1_a_preference_keeps_its_items_categories(store):
    d = store.new_draft(7, [{"op": "add_item", "item": {"title": "Mine", "description": "d", "categories": ["Pets"], "tags": ["x"]}},
                            {"op": "place", "item_id": "new:1", "position": 1, "remember": True}], source="manual")
    s = store.apply(7, d["draft_id"])
    item = s["memory"][0]["needs"][0]["item"]
    assert item["categories"] == ["Pets"] and item["tags"] == ["x"]


def test_b6_f3_the_search_says_unknown_when_it_runs_out():
    rows = [{"item_id": i, "score": 1 - i / 100} for i in range(1, 31)]
    rules = [{"id": "a", "within": 10, "min": 3}, {"id": "b", "within": 10, "min": 3}]
    match = {"a": lambda r: r["item_id"] % 3 == 0, "b": lambda r: r["item_id"] % 5 == 0}
    assert F._solve_counts(rows, set(), rules, match, budget=1) == F.UNKNOWN
    assert F._solve_counts(rows, set(), rules, match) not in (None, F.UNKNOWN)


def test_status_shows_the_call_limit_and_timeout(files):  # noqa: F811
    c, _ = client(files, max_calls=7)
    p = c.get("/api/status").json()["provider"]
    assert p["max_calls"] == 7 and "call_timeout_s" in p


# ---- independent review B7 of 34efa87
def test_b7_f1_a_heavy_computation_for_one_user_does_not_block_another(store, monkeypatch):
    import threading
    import time as _t
    store.users.setdefault(8, {"train": [], "request_history": []})
    started, release = threading.Event(), threading.Event()
    real = store.compute

    def slow(user_id, *a, **k):
        if user_id == 7:
            started.set()
            release.wait(5)
        return real(user_id, *a, **k)
    monkeypatch.setattr(store, "compute", slow)
    th = threading.Thread(target=lambda: store.state(7))
    th.start()
    assert started.wait(5)
    t0 = _t.time()
    store.state(8)                                     # another user while user 7's feed is being computed
    waited = _t.time() - t0
    release.set()
    th.join(5)
    assert waited < 1.0, waited


def test_b7_f2_a_dropped_rule_is_still_met_as_far_as_it_can_be(store):
    # Travel has 8 items; "at least 3 Travel in the first 4" conflicts with "at least 3 Food in the first 4"
    d = store.new_draft(7, [{"op": "count", "target": {"kind": "category", "value": "Food"}, "within": 4, "min": 3},
                            {"op": "count", "target": {"kind": "category", "value": "Travel"}, "within": 4, "min": 3}], source="manual")
    top = [i["categories"][0] for i in store.ranking(7, draft_id=d["draft_id"], side="after", offset=0, limit=4)["items"]]
    assert top.count("Food") >= 3 and top.count("Travel") == 1, top     # the dropped rule keeps the one slot left


def test_b7_f4_state_says_which_item_a_recreated_one_stands_for(store):
    d = store.new_draft(7, [{"op": "add_item", "item": {"title": "Hike", "description": "d"}, "was": 9000001}], source="manual")
    s = store.apply(7, d["draft_id"])
    assert s["added"][0]["was"] == 9000001


def test_b7_f5_checks_that_cannot_fail_check_nothing(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}}], source="model", request="r",
                        expect=[{"what": "count", "target": {"kind": "category", "value": "Food"}, "max": 10, "says": "not all food"},
                                {"what": "rank", "item_id": 1, "max_rank": 5000, "says": "item 1 in the feed"}])
    g = store.preview(7, d["draft_id"])["goal_checks"]
    assert [x["ok"] for x in g] == [False, False] and all("checks nothing" in x["observed"] for x in g)


def test_b7_f10_apply_of_a_recomputed_draft_says_so(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}}], source="manual")
    o = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "Food"}}], source="manual")
    store.apply(7, o["draft_id"])
    store.rebase(7, d["draft_id"])
    with pytest.raises(F.FeedError, match="recomputed"):
        store.apply(7, d["draft_id"])


# ---- independent review A7 of 34efa87
def test_a7_f1_a_check_already_true_before_the_draft_is_marked(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "item", "value": 2}}], source="model", request="r",
                        expect=[{"what": "count", "target": {"kind": "tag", "value": "spicy"}, "max": 0, "within": 2, "says": "no spicy up top"},
                                {"what": "gone", "item_id": 2, "says": "item 2 gone"}])
    g = store.preview(7, d["draft_id"])["goal_checks"]
    assert g[0]["ok"] is True and g[0]["already"] is True          # no spicy item was in the first 2 before either
    assert g[1]["ok"] is True and g[1]["already"] is False         # the draft did this


def test_a7_f9_an_item_without_text_is_named_as_such(store):
    store.catalog[2] = {**store.catalog[2], "title": "", "caption": ""}
    d2 = store.new_draft(7, [{"op": "hide", "target": {"kind": "item", "value": 2}}], source="manual")
    assert "item 2 (no text)" in store.preview(7, d2["draft_id"])["facts"][0]


# ---- independent review B8 of 5256f63
def test_b8_f5_filling_a_dropped_rule_never_breaks_a_kept_one(store):
    d = store.new_draft(7, [{"op": "count", "target": {"kind": "tag", "value": "spicy"}, "min": 4},
                            {"op": "count", "target": {"kind": "category", "value": "Food"}, "max": 0}], source="manual")
    top = store.ranking(7, draft_id=d["draft_id"], side="after", offset=0, limit=10)["items"]
    assert sum(1 for i in top if "spicy" in i["tags"]) >= 4                      # the kept rule holds
    notes = d["after"]["notes"]
    assert any("Food" in n and "cannot be met together" in n for n in notes) and not any("spicy" in n for n in notes)


def test_b8_f5_a_search_out_of_time_is_said_so(store, monkeypatch):
    monkeypatch.setattr(F._solve_counts, "__defaults__", (1,))
    d = store.new_draft(7, [{"op": "count", "target": {"kind": "category", "value": "Travel"}, "within": 3, "min": 3},
                            {"op": "count", "target": {"kind": "category", "value": "Food"}, "within": 3, "min": 3}], source="manual")
    notes = d["after"]["notes"]
    assert notes and all("could not search every order" in n for n in notes if "Travel" in n or "Food" in n), notes


def test_b8_f6_a_check_on_an_item_already_in_the_feed_is_already_so(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}}], source="model", request="r",
                        expect=[{"what": "eligible", "item_id": 1, "says": "keep item 1"}])
    g = store.preview(7, d["draft_id"])["goal_checks"][0]
    assert g["ok"] is True and g["already"] is True


def test_b8_f7_a_draft_holds_at_most_thirty_count_rules(store):
    rules = [{"op": "count", "target": {"kind": "category", "value": "Food"}, "within": 10 + i, "min": 1} for i in range(31)]
    with pytest.raises(F.FeedError, match="at most 30 count rules"):
        store.new_draft(7, rules, source="manual")


def test_b8_f8_a_rule_is_named_only_for_items_it_moved(store):
    d = store.new_draft(7, [{"op": "count", "target": {"kind": "category", "value": "Travel"}, "within": 5, "min": 3},
                            {"op": "count", "target": {"kind": "category", "value": "Health"}, "within": 5, "max": 0}], source="manual")
    s = store.apply(7, d["draft_id"])
    for card in s["feed"]["items"][:5]:
        for line in card["changes"]:
            if line.startswith("Moved by the rule") and "Travel" in line:
                assert "Travel" in card["categories"], card


# ---- independent review A8 of 5256f63
def test_a8_f2_a_reading_keeps_only_checks_it_can_answer(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    alt = {"summary": "Hide pets instead", "changes": [{"op": "hide", "target": PETS}]}
    plan = _reply([{"op": "define", "label": "Selfpromo", "definition": "x"},
                   {"op": "hide", "target": {"kind": "custom", "value": "Selfpromo"}}], "x", alternatives=[alt])
    plan["expect"] = [{"what": "count", "target": {"kind": "custom", "value": "Selfpromo"}, "max": 0, "says": "no self promo"},
                      {"what": "count", "target": PETS, "max": 0, "says": "no pets"}]
    _model_propose(monkeypatch, app, plan)
    d = c.post("/api/propose", json={"user_id": 5, "request": "no self promo"}).json()["draft"]
    a = c.post("/api/draft", json={"user_id": 5, "alternative_of": d["draft_id"], "alternative_index": 0, "summary": "Hide pets instead"}).json()
    assert [g["says"] for g in a["goal_checks"]] == ["no pets"] and any("not listed" in n for n in a["notes"])
    assert c.get(f"/api/draft?user_id=5&draft_id={d['draft_id']}").json()["used"] is False


def test_a8_f3_a_rank_check_is_already_so_only_if_the_item_did_not_move(store):
    d = store.new_draft(7, [{"op": "place", "item_id": 9, "position": 6}], source="model", request="r",
                        expect=[{"what": "rank", "item_id": 9, "max_rank": 10, "says": "leave it where it was"}])
    g = store.preview(7, d["draft_id"])["goal_checks"][0]
    assert g["ok"] is True and g["already"] is False


def test_a8_f5_the_model_sees_each_visible_items_rank_before_any_changes(store):
    from feedctrl.feed_llm import evidence
    d = store.new_draft(7, [{"op": "place", "item_id": 9, "position": 1}], source="manual")
    store.apply(7, d["draft_id"])
    p = evidence(store, 7, "where was the first one before?")
    first = p["feed_top20"][0]
    assert first["item_id"] == 9 and first["rank_before_any_changes"] == 9


# ---- independent review B9 of 58339c2
def test_b9_f1_a_preference_follows_an_item_that_joined_its_category_later(store):
    d = store.new_draft(7, [{"op": "define", "label": "Peaks", "definition": "p", "members": [1, 2]},
                            {"op": "adjust", "target": {"kind": "custom", "value": "Peaks"}, "value": "0.3", "remember": True}], source="manual")
    store.apply(7, d["draft_id"])
    j = store.new_draft(7, [{"op": "add_item", "item": {"title": "Lake", "description": "d", "your_categories": ["Peaks"]}}], source="manual")
    s = store.apply(7, j["draft_id"])
    lake = s["added"][0]["item_id"]
    needs = s["memory"][0]["needs"]
    assert lake in needs[0]["members"] and any(n["op"] == "add_item" and n["was"] == lake for n in needs)


def test_b9_f3_the_page_reopens_the_reading_it_went_back_to(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    alt = {"summary": "Hide pets", "changes": [{"op": "hide", "target": PETS}]}
    _model_propose(monkeypatch, app, _reply([{"op": "adjust", "target": PETS, "value": "-0.2"}], "x", alternatives=[alt]))
    d = c.post("/api/propose", json={"user_id": 5, "request": "fewer pets"}).json()["draft"]
    c.post("/api/draft", json={"user_id": 5, "alternative_of": d["draft_id"], "alternative_index": 0, "summary": "Hide pets"})
    assert c.post("/api/draft/open", json={"user_id": 5, "draft_id": d["draft_id"]}).status_code == 200
    assert c.get("/api/state?user_id=5").json()["latest_draft"] == d["draft_id"]


def test_b9_f5_f7_already_so_only_when_unchanged_and_a_missing_item_checks_nothing(store):
    d = store.new_draft(7, [{"op": "count", "target": {"kind": "category", "value": "Travel"}, "within": 10, "min": 4}], source="model", request="r",
                        expect=[{"what": "count", "target": {"kind": "category", "value": "Travel"}, "max": 8, "says": "not too much travel"},
                                {"what": "rank", "item_id": 987654, "max_rank": 3, "says": "that one near the top"}])
    g = store.preview(7, d["draft_id"])["goal_checks"]
    assert g[0]["ok"] is True and g[0]["already"] is False
    assert g[1]["ok"] is False and g[1]["void"] is True


def test_b9_f8_an_option_opens_beside_the_open_draft(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    m = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "hide", "target": HEALTH}]}).json()
    opt = {"summary": "Hide pets", "changes": [{"op": "hide", "target": PETS}]}
    _model_propose(monkeypatch, app, _reply(message="Which?", alternatives=[opt], status="needs_input"))
    st = c.get("/api/state?user_id=5").json()
    app.state.store.user(5).latest_draft = m["draft_id"]
    c.post("/api/propose", json={"user_id": 5, "request": "the animal ones"})
    o = c.post("/api/draft", json={"user_id": 5, "from_question": True, "alternative_index": 0, "summary": "Hide pets"}).json()
    assert o["parent"] == m["draft_id"] and st is not None


def test_apply_of_a_stale_draft_gives_the_feed_changed_reason_first(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}}], source="manual")
    seen = store.state(7)["history_rev"]
    o = store.new_draft(7, [{"op": "sort", "by": "ranker"}], source="manual")
    store.apply(7, o["draft_id"])                       # another tab
    with pytest.raises(F.FeedError, match="feed changed"):
        store.apply(7, d["draft_id"], expect=seen)


def test_a9_f7_an_item_id_typed_in_full_is_found_first(store):
    store.catalog[3] = {**store.catalog[3], "caption": "about 12 things"}
    r = store.search(7, "12", kinds=["item"])
    assert r["items"][0]["item_id"] == 12


def test_a_failed_calls_reserved_estimate_is_not_reported_as_spend(files, monkeypatch):  # noqa: F811
    from feedctrl.llm_providers import ProviderError
    c, app = client(files)

    def boom(*a, **k):
        raise ProviderError("You've hit your weekly limit")
    monkeypatch.setattr(app.state.llm, "complete", boom)
    monkeypatch.setattr(app.state.llm, "estimate_usd", lambda *a: 2.24)
    r = c.post("/api/propose", json={"user_id": 5, "request": "more pets"})
    assert r.status_code == 502
    assert "1 model call (failed; cost unknown)" in r.json()["detail"] and "$2.24" not in r.json()["detail"]


def test_c10_f6_a_provider_failure_in_a_follow_ups_check_round_fails_the_request(files, monkeypatch):  # noqa: F811
    from feedctrl.llm_providers import ProviderError
    c, app = client(files)
    _model_propose(monkeypatch, app, _reply([{"op": "adjust", "target": PETS, "value": "0.2"}], "x"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "more pets"}).json()["draft"]
    edit = _reply(message="less", edits=[{"change_id": d["changes"][0]["id"], "set": {"value": "0.1"}}])

    revised = _reply([{"op": "define", "label": "Softer", "definition": "pets clips"}], "with a group", edits=edit["edits"])

    def fake(task, system, payload, schema):
        if task == "classify":                  # the check's revision needs members: the provider fails there
            raise ProviderError("You've hit your weekly limit")
        reply = revised if task == "check" else edit
        return reply, {"task": task, "provider": "mock", "model": "m", "cost_usd": 0.0}
    monkeypatch.setattr(app.state.llm, "complete", fake)
    r = c.post("/api/propose", json={"user_id": 5, "request": "a bit less", "draft_id": d["draft_id"]})
    assert r.status_code == 502 and "model call failed" in r.json()["detail"]
    assert c.get(f"/api/draft?user_id=5&draft_id={d['draft_id']}").json()["changes"][0]["value"] == "0.20000"


def test_c10_f9_status_reports_known_spend_apart_from_reserved_estimates(files, monkeypatch):  # noqa: F811
    from feedctrl.llm_providers import ProviderError
    c, app = client(files)
    monkeypatch.setattr(app.state.llm, "complete", lambda *a, **k: (_ for _ in ()).throw(ProviderError("down")))
    monkeypatch.setattr(app.state.llm, "estimate_usd", lambda *a: 2.24)
    c.post("/api/propose", json={"user_id": 5, "request": "more pets"})
    p = c.get("/api/status").json()["provider"]
    assert p["spent_usd_known"] == 0 and p["failed_calls_cost_unknown"] == 1
    assert c.get("/api/calls").json()["total_usd_known"] == 0


# ---- independent review B10b of 6c90eb1
def test_b10_f1_a_saved_preference_is_drafted_again_once(store):
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "0.7", "remember": True}], source="manual")
    s = store.apply(7, d["draft_id"])
    m = s["memory"][0]
    store.reset(7)
    again = store.new_draft(7, [{**m["spec"], "remember": True, "replaces_memory": m["id"]}], source="manual")
    with pytest.raises(F.FeedError, match="already drafted again"):
        store.edit_draft(7, again["draft_id"], add=[{**m["spec"], "remember": True, "replaces_memory": m["id"]}])


def test_b10_f2_a_rule_for_later_arrivals_is_named_as_such(store):
    d = store.new_draft(7, [{"op": "watch", "target": {"kind": "category", "value": "Pets"}, "then": {"op": "adjust", "value": "-0.5"}}],
                        source="manual")
    assert any("offline demo replay" in f for f in store.preview(7, d["draft_id"])["facts"])
    store.apply(7, d["draft_id"])
    s = store.replay_next(7)
    texts = [c["text"] for c in s["changes"] if c["source"] == "watch"]
    assert all(not t.startswith("Thumbs") for t in texts)


def test_b10_f4_no_text_means_no_letters_or_digits(store):
    store.catalog[4] = {**store.catalog[4], "title": "😀😀", "caption": "  "}
    assert F.missing(store.catalog[4], "no text") is True


# ---- independent review A10b of 6c90eb1
def test_a10_f2_checks_that_only_test_what_stays_are_named(store):
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "0.1"}], source="model",
                        expect=[{"what": "keep", "min": 7, "says": "a bit more grown-up"}])
    assert any("only test what stays" in f for f in store.preview(7, d["draft_id"])["facts"])


def test_a10_f7_an_answer_keeps_the_original_request(files, monkeypatch):  # noqa: F811
    c, app = client(files)

    def fake(task, system, payload, schema):
        st = "needs_input" if payload["request"] == "less of this one" else "draft"
        ch = [] if st == "needs_input" else [{"op": "adjust", "target": PETS, "value": "-0.1"}]
        return ({"status": st, "message": "Which one?", "changes": ch, "edits": [], "removes": [], "assumptions": [],
                 "alternatives": [], "search": []}, {"task": task, "provider": "mock", "model": "m", "cost_usd": 0.0})
    monkeypatch.setattr(app.state.llm, "complete", fake)
    c.post("/api/propose", json={"user_id": 5, "request": "less of this one"})
    d = c.post("/api/propose", json={"user_id": 5, "request": "the cat one", "answer": True}).json()["draft"]
    assert "less of this one" in d["request"] and "the cat one" in d["request"]


# ---- development diagnostics round 2 (b7af653): language plans overfilled the top ten
def test_diag2_trial_flags_a_boost_that_fills_most_of_the_top_ten(store):
    t = store.trial(7, [{"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "1"}])
    assert any("more than half" in w for w in t["proportion"]) or any("stay" in w for w in t["proportion"])
    small = store.trial(7, [{"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "0.001"}])
    assert small["proportion"] == []


# ---- independent review A11 of 0e156ce
def test_a11_m2_a_draft_that_changes_nothing_it_checks_says_so(store):
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "0.00001"}], source="model",
                        expect=[{"what": "count", "target": {"kind": "category", "value": "Food"}, "within": 10, "min": 10,
                                 "says": "all food"}])
    p = store.preview(7, d["draft_id"])
    assert p["facts"][0].startswith("This draft leaves your top ten as it is and meets none of the request checks")


def test_a11_watch_rule_text_names_the_demo_replay(store):
    d = store.new_draft(7, [{"op": "watch", "target": {"kind": "category", "value": "Pets"}, "then": {"op": "hide"}}], source="manual")
    assert d["changes"][0]["text"].startswith("Rule for later demo arrivals")


# ---- independent review B11 of 0e156ce
def test_b11_l1_proportion_counts_only_what_today_holds(store):
    ids = store.compute(7, store.user(7), [])["ranked_ids"][:3]
    d = store.new_draft(7, [{"op": "define", "label": "Three", "definition": "three", "members": list(ids)},
                            {"op": "only", "targets": [{"kind": "custom", "value": "Three"}]}], source="manual")
    s = store.apply(7, d["draft_id"])
    assert len(s["feed"]["ranked_ids"]) == 3
    t = store.trial(7, [{"op": "adjust", "target": {"kind": "custom", "value": "Three"}, "value": "0.00001"}])
    assert not any("stay" in w for w in t["proportion"]), t["proportion"]


# ---- independent review R12 of a070ca9
def test_r12_m1_a_discarded_draft_is_not_called_applied(store):
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "0.1"}], source="manual")
    store.discard(7, d["draft_id"])
    with pytest.raises(F.FeedError, match="discarded"):
        store.edit_draft(7, d["draft_id"], add=[{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.1"}])


def test_r12_m2_a_new_item_draft_states_there_is_no_upload(store):
    d = store.new_draft(7, [{"op": "add_item", "item": {"title": "Grandpa on a jet ski", "description": "first go"}}], source="model")
    assert any("no upload" in f for f in store.preview(7, d["draft_id"])["facts"])


# ---- independent review R13 of ffa4b28
def test_r13_m1_discarding_an_applied_draft_is_refused(store):
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "0.1"}], source="manual")
    store.apply(7, d["draft_id"])
    with pytest.raises(F.FeedError, match="already applied") as e:
        store.discard(7, d["draft_id"])
    assert e.value.status == 409


def test_r13_l1_a_recomputed_draft_is_named_as_such(store):
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "0.1"}], source="manual")
    o = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.1"}], source="manual")
    store.apply(7, o["draft_id"])
    store.rebase(7, d["draft_id"])
    with pytest.raises(F.FeedError, match="recomputed"):
        store.edit_draft(7, d["draft_id"], add=[{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.1"}])


def test_r13_m3_an_upload_claim_in_the_models_words_is_corrected(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model_propose(monkeypatch, app, _reply([{"op": "add_item", "item": {"title": "Jet ski", "description": "first go"}}],
                                            "I added it near the top. You will need to upload the video file separately."))
    d = c.post("/api/propose", json={"user_id": 5, "request": "add my cousin's clip"}).json()["draft"]
    words = " ".join(d["notes"])
    assert "App correction: this app has no upload" in words


# ---- independent review R14 of 149cd88
def test_r14_m1_an_answer_without_a_draft_says_nothing_is_kept(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model_propose(monkeypatch, app, _reply([], "It is already at #1. I added a check that it stays in your top three."))
    r = c.post("/api/propose", json={"user_id": 5, "request": "make sure item 3 stays in my top three"}).json()
    assert r["draft"] is None and "the app keeps no check or rule from this reply" in r["message"]


def test_r14_l2_the_upload_correction_never_cuts_the_models_words(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model_propose(monkeypatch, app, _reply([{"op": "add_item", "item": {"title": "Jet ski", "description": "x"}}],
                                            "I boosted Pets by 0.12 and added the clip; upload it later."))
    d = c.post("/api/propose", json={"user_id": 5, "request": "add my cousin's clip"}).json()["draft"]
    assert any("Pets by 0.12 and added the clip" in n for n in d["notes"])


def test_r14_l1_discard_of_a_newer_revision_is_refused(store):
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "0.1"}], source="manual")
    store.edit_draft(7, d["draft_id"], add=[{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.1"}])
    with pytest.raises(F.FeedError, match="changed in another tab"):
        store.discard(7, d["draft_id"], draft_rev=0)


# ---- independent review R15 of 42db279
def test_r15_m1_the_no_draft_note_reaches_a_reply_with_options(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    opt = {"summary": "Pin item 3 at #1", "changes": [{"op": "place", "item_id": 3, "position": 1}]}
    _model_propose(monkeypatch, app, _reply(message="It is already at #1. I added a check that it stays there.", alternatives=[opt]))
    c.post("/api/propose", json={"user_id": 5, "request": "make sure item 3 stays first"})
    q = c.get("/api/state?user_id=5").json()["pending_question"]
    assert "the app keeps no check or rule from this reply" in q["reply"]


# ---- devC diagnosis D1 (T10) and its review: a removal on a label with nothing in sight is named, for the person
# and for the model's check step; a removal whose items are already out of the feed is named as such
def _far(store):
    d = store.new_draft(7, [{"op": "define", "label": "Far", "definition": "the last two items", "members": [39, 40]},
                            {"op": "hide", "target": {"kind": "custom", "value": "Far"}}], source="model")
    return d, next(c["text"] for c in d["changes"] if c["op"] == "hide")


def test_d1_devc_a_removal_that_touches_nothing_in_sight_is_named(store, monkeypatch):
    monkeypatch.setattr(F, "SEEN_WINDOW", 12)          # the test catalogue has 40 items; a window wider than the top ten
    far, text = _far(store)
    facts = store.preview(7, far["draft_id"])["facts"]
    assert any(f.startswith(text + ": acts on none of the first 12 items") and "say so" in f for f in facts)
    u = store.user(7)
    t = store._trial_result(7, u, u.drafts[far["draft_id"]])
    assert t["unseen_removals"] == [text] and t["already_out_removals"] == [] and t["labels_in_first_50"]
    near = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "Pets"}},
                               {"op": "adjust", "target": {"kind": "category", "value": "Travel"}, "value": "0.2"}], source="model")
    assert not any("acts on none of the first" in f for f in store.preview(7, near["draft_id"])["facts"])
    assert store._trial_result(7, u, u.drafts[near["draft_id"]])["unseen_removals"] == []


def test_d1_review_items_the_same_draft_brings_back_are_not_flagged(store, monkeypatch):
    monkeypatch.setattr(F, "SEEN_WINDOW", 12)
    h = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "Food"}}], source="manual")
    store.apply(7, h["draft_id"])
    hid = store.state(7)["changes"][0]["id"]
    d = store.new_draft(7, [{"op": "revoke", "change_id": hid},
                            {"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "-0.00001"}], source="model")
    p = store.preview(7, d["draft_id"])
    assert any(i in p["entered"] for i in (5, 10))
    assert not any("acts on none of the first" in f or "already out" in f for f in p["facts"])


def test_d1_review_a_removal_of_items_already_out_is_named_as_such(store, monkeypatch):
    monkeypatch.setattr(F, "SEEN_WINDOW", 12)
    o = store.new_draft(7, [{"op": "only", "targets": [{"kind": "category", "value": "Pets"}]}], source="manual")
    store.apply(7, o["draft_id"])
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "tag", "value": "spicy"}}], source="manual")
    facts = store.preview(7, d["draft_id"])["facts"]
    assert any("its items are already out of your feed" in f for f in facts)
    assert not any("broader" in f for f in facts)
    u = store.user(7)
    t = store._trial_result(7, u, u.drafts[d["draft_id"]])
    assert t["unseen_removals"] == [] and len(t["already_out_removals"]) == 1


def test_d1_review_manual_wording_and_window(store, monkeypatch):
    monkeypatch.setattr(F, "SEEN_WINDOW", 12)
    d = store.new_draft(7, [{"op": "define", "label": "Far", "definition": "the last two items", "members": [39, 40]},
                            {"op": "hide", "target": {"kind": "custom", "value": "Far"}}], source="manual")
    facts = store.preview(7, d["draft_id"])["facts"]
    assert any("pick a broader label" in f for f in facts) and not any("say so" in f for f in facts)
    from feedctrl import feed_llm as FL
    monkeypatch.undo()
    assert F.SEEN_WINDOW >= store.feed_size and f"first {F.SEEN_WINDOW} of the person's feed" in FL.CHECK_PROMPT
    assert "labels_in_first_50" in FL.CHECK_PROMPT and "do not broaden it" in FL.CHECK_PROMPT


# ---- second review of df8aa22: the note compares each part with the same draft without it; applied drafts get none
def test_d1_review2_replacing_a_hide_with_an_exception_is_not_called_already_out(store, monkeypatch):
    monkeypatch.setattr(F, "SEEN_WINDOW", 12)
    h = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "Food"}}], source="manual")
    store.apply(7, h["draft_id"])
    hid = store.state(7)["changes"][0]["id"]
    d = store.new_draft(7, [{"op": "revoke", "change_id": hid},
                            {"op": "hide", "target": {"kind": "category", "value": "Food"},
                             "except": [{"kind": "item", "value": 5}]}], source="model")
    p = store.preview(7, d["draft_id"])
    assert 5 in p["entered"]
    assert not any("already out" in f or "acts on none of the first" in f for f in p["facts"])
    u = store.user(7)
    t = store._trial_result(7, u, u.drafts[d["draft_id"]])
    assert t["already_out_removals"] == [] and t["unseen_removals"] == []


def test_d1_review2_revoking_show_only_and_hiding_is_not_called_already_out(store, monkeypatch):
    monkeypatch.setattr(F, "SEEN_WINDOW", 12)
    o = store.new_draft(7, [{"op": "only", "targets": [{"kind": "category", "value": "Pets"}]}], source="manual")
    store.apply(7, o["draft_id"])
    oid = store.state(7)["changes"][0]["id"]
    d = store.new_draft(7, [{"op": "revoke", "change_id": oid},
                            {"op": "hide", "target": {"kind": "category", "value": "Food"}}], source="model")
    assert not any("already out" in f for f in store.preview(7, d["draft_id"])["facts"])


def test_d1_review2_an_applied_draft_gets_no_note(store, monkeypatch):
    monkeypatch.setattr(F, "SEEN_WINDOW", 12)
    for change in ({"op": "hide", "target": {"kind": "category", "value": "Food"}},
                   {"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "-1"}):
        d = store.new_draft(7, [change], source="manual")
        store.apply(7, d["draft_id"])
        facts = store.preview(7, d["draft_id"])["facts"]
        assert not any("already out" in f or "acts on none of the first" in f for f in facts)
        store.undo(7)


def test_d1_review2_wording_follows_the_change_source_and_followups_are_told():
    from feedctrl import feed_llm as FL
    assert "unseen_removals" in FL.FOLLOWUP_CHECK_PROMPT and "do not broaden it" in FL.FOLLOWUP_CHECK_PROMPT


# ---- third review of 9b31945: overlapping parts that matter together are not named; a label with no items is not
# "already out"; the wording does not blame an earlier change for this draft's own parts
def test_d1_review3_overlapping_parts_that_matter_together_are_not_named(store, monkeypatch):
    monkeypatch.setattr(F, "SEEN_WINDOW", 12)
    u = store.user(7)
    for parts in ([{"op": "hide", "target": {"kind": "category", "value": "Food"}},
                   {"op": "hide", "target": {"kind": "tag", "value": "foodtag"}}],
                  [{"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "-1"},
                   {"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "-1"}]):
        d = store.new_draft(7, parts, source="model")
        p = store.preview(7, d["draft_id"])
        assert 5 in p["left"]
        assert not any("already out" in f or "acts on none of the first" in f for f in p["facts"])
        t = store._trial_result(7, u, u.drafts[d["draft_id"]])
        assert t["unseen_removals"] == [] and t["already_out_removals"] == []
        store.discard(7, d["draft_id"])


def test_d1_review3_a_label_with_no_items_is_not_called_already_out(store):
    d = store.new_draft(7, [{"op": "define", "label": "Gods", "definition": "videos about gods", "members": []},
                            {"op": "hide", "target": {"kind": "custom", "value": "Gods"}}], source="model")
    assert not any("already out" in f for f in store.preview(7, d["draft_id"])["facts"])
    u = store.user(7)
    assert store._trial_result(7, u, u.drafts[d["draft_id"]])["already_out_removals"] == []


def test_d1_review3_wording_names_this_draft_or_an_earlier_change():
    from feedctrl import feed_llm as FL
    assert "with or\n  without that change" in FL.CHECK_PROMPT
    import inspect
    assert "in this draft or" in inspect.getsource(F.FeedStore._facts)


# ---- fourth review of 8d8cdad: the note's cost is bounded (a draft of hundreds of removals stays fast)
def test_d1_review4_a_huge_draft_of_removals_stays_fast(store, monkeypatch):
    import time
    monkeypatch.setattr(F, "SEEN_WINDOW", 12)
    parts = [{"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "-0.00001"} for _ in range(300)]
    d = store.new_draft(7, parts, source="model")
    t = time.perf_counter()
    facts = store.preview(7, d["draft_id"])["facts"]
    assert time.perf_counter() - t < 5
    assert not any("acts on none of the first" in f for f in facts)


def test_d1_review4_only_parts_out_of_sight_after_the_draft_are_tested(store, monkeypatch):
    monkeypatch.setattr(F, "SEEN_WINDOW", 12)
    calls = []
    real = store.compute
    monkeypatch.setattr(store, "compute", lambda *a, **k: calls.append(1) or real(*a, **k))
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "-0.00001"}], source="model")
    calls.clear()
    u = store.user(7)
    after = store.compute(7, u, store._policy_with(u, u.drafts[d["draft_id"]]))
    calls.clear()
    store._unseen_removals(7, u, u.drafts[d["draft_id"]], after, after, store.items_for(u), u.custom, [])
    assert len(calls) == 0          # Pets is in sight, so no extra feed computation is made


def test_d1_review4_several_unseen_hides_are_all_named(store, monkeypatch):
    monkeypatch.setattr(F, "SEEN_WINDOW", 12)
    d = store.new_draft(7, [{"op": "define", "label": "Far", "definition": "last two", "members": [39, 40]},
                            {"op": "define", "label": "Farther", "definition": "two more", "members": [37, 38]},
                            {"op": "hide", "target": {"kind": "custom", "value": "Far"}},
                            {"op": "hide", "target": {"kind": "custom", "value": "Farther"}}], source="model")
    facts = store.preview(7, d["draft_id"])["facts"]
    assert sum("acts on none of the first 12" in f for f in facts) == 2


# ---- fifth review of 9759d25: a part is named only if the first SEEN_WINDOW is the same with and without it; drafts
# with count rules get no note (a count rule can reorder what is in sight through items further down, and costs more)
def test_d1_review5_a_count_rule_in_the_draft_means_no_note(store, monkeypatch):
    monkeypatch.setattr(F, "SEEN_WINDOW", 12)
    d = store.new_draft(7, [{"op": "count", "target": {"kind": "category", "value": "Pets"}, "within": 35, "min": 3, "max": 3},
                            {"op": "hide", "target": {"kind": "tag", "value": "spicy"}},
                            {"op": "adjust", "target": {"kind": "tag", "value": "healthtag"}, "value": "-0.5"},
                            {"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "-0.5"}], source="model")
    assert not any("acts on none of the first" in f or "already out" in f for f in store.preview(7, d["draft_id"])["facts"])
    u = store.user(7)
    t = store._trial_result(7, u, u.drafts[d["draft_id"]])
    assert t["unseen_removals"] == [] and t["already_out_removals"] == []


def test_d1_review5_a_named_part_leaves_the_first_window_identical():
    import inspect
    src = inspect.getsource(F.FeedStore._unseen_removals)
    assert 'without[:SEEN_WINDOW] != after["ranked_ids"][:SEEN_WINDOW]' in src and '"count"' in src


# ---- sixth review of 20934f8: a label in sight now is never called unseen; the budget weighs each change's targets
def test_d1_review6_a_label_in_sight_now_is_never_called_unseen(store, monkeypatch):
    monkeypatch.setattr(F, "SEEN_WINDOW", 12)
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "-1"},
                            {"op": "hide", "target": {"kind": "tag", "value": "spicy"}}], source="model")
    assert 5 in store.state(7)["feed"]["ranked_ids"][:12]
    assert not any("acts on none of the first" in f for f in store.preview(7, d["draft_id"])["facts"])
    u = store.user(7)
    assert store._trial_result(7, u, u.drafts[d["draft_id"]])["unseen_removals"] == []


def test_d1_review6_the_budget_weighs_targets_and_exceptions(store, monkeypatch):
    monkeypatch.setattr(F, "SEEN_WINDOW", 12)
    monkeypatch.setattr(F, "UNSEEN_MAX_WORK", 30)
    far = [{"op": "define", "label": "Far", "definition": "last two", "members": [39, 40]},
           {"op": "hide", "target": {"kind": "custom", "value": "Far"}}]
    d = store.new_draft(7, far, source="model")
    assert any("acts on none of the first 12" in f for f in store.preview(7, d["draft_id"])["facts"])
    store.discard(7, d["draft_id"])
    heavy = {"op": "only", "targets": [{"kind": "item", "value": i} for i in range(1, 39)]}
    d2 = store.new_draft(7, far + [heavy], source="model")
    assert not any("acts on none of the first" in f for f in store.preview(7, d2["draft_id"])["facts"])


# ---- devD diagnosis (build a5d9c31): duplicate uploads are named; a request check that fails is stated by the app
def test_e1_devd_t09_other_uploads_with_the_same_title_are_named(store):
    for i in (12, 30):
        store.catalog[i] = {**store.catalog[i], "title": "The cat that opens a bottle of wine",
                            "caption": "The cat that opens a bottle of wine and plays piano " + str(i)}
    store.__dict__.pop("_title_index", None)
    d = store.new_draft(7, [{"op": "place", "item_id": 12, "position": 1}], source="model")
    facts = store.preview(7, d["draft_id"])["facts"]
    assert any(f.startswith("Item 12 has another copy with the same title and caption start (item 30, rank") for f in facts)
    u = store.user(7)
    dup = store._trial_result(7, u, u.drafts[d["draft_id"]])["duplicate_copies"]
    assert dup and dup[0]["item_id"] == 12 and [o["item_id"] for o in dup[0]["same_title"]] == [30]
    both = store.new_draft(7, [{"op": "place", "item_id": 12, "position": 1}, {"op": "place", "item_id": 30, "position": 2}],
                           source="model")
    assert not any("with the same title" in f for f in store.preview(7, both["draft_id"])["facts"])


def test_e1_devd_t11_a_failing_request_check_is_stated_by_the_app(store):
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "0.00001"}], source="model",
                        expect=[{"what": "count", "target": {"kind": "category", "value": "Food"}, "min": 5, "says": "a few cooking videos"}])
    facts = store.preview(7, d["draft_id"])["facts"]
    assert any(f.startswith("Not met on this preview: a few cooking videos") for f in facts)
    ok = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "1"}], source="model",
                         expect=[{"what": "count", "target": {"kind": "category", "value": "Food"}, "min": 2, "says": "some food"}])
    assert not any(f.startswith("Not met on this preview") for f in store.preview(7, ok["draft_id"])["facts"])


def test_e1_check_prompts_explain_duplicate_copies():
    from feedctrl import feed_llm as FL
    assert "duplicate_copies" in FL.CHECK_PROMPT and "duplicate_copies" in FL.FOLLOWUP_CHECK_PROMPT


def test_e1_a_rejected_check_revision_goes_back_to_the_model_once(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    good = {"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.1"}
    bad = {"op": "adjust", "target": {"kind": "category", "value": "No such label"}, "value": "0.2"}
    better = {"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.3"}
    seen = []

    def reply(task, payload):
        seen.append((task, payload.get("application_error")))
        if task == "propose":
            return _reply(changes=[good], message="first plan")
        n = sum(1 for t, _ in seen if t == "check")
        return _reply(changes=[bad] if n == 1 else [better], message="check %d" % n)
    _calls(monkeypatch, app, reply)
    r = c.post("/api/propose", json={"user_id": 5, "request": "more pets"}).json()
    assert "draft" in r, r
    texts = [ch["text"] for ch in r["draft"]["changes"]]
    assert any("+0.30000" in t for t in texts), texts
    assert [t for t, _ in seen] == ["propose", "check", "check"]
    assert seen[2][1] and "No such label" in seen[2][1]
    assert not any("revision was rejected" in n for n in r.get("checks") or [])


# ---- challenge of a5d9c31 (16 fresh goals): the app checks the model's words; lowerings report how deep they push;
# the planner asks one question when readings diverge and keeps what the person calls fine
def test_e2_a_lowering_reports_how_deep_it_pushes_visible_items(store):
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "-0.5"}], source="model")
    u = store.user(7)
    rows = store._trial_result(7, u, u.drafts[d["draft_id"]])["value_effects"][0]["at_other_values"]
    assert all("its_first50_items_pushed_below_200" in r for r in rows)
    up = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.5"}], source="model")
    rows = store._trial_result(7, u, u.drafts[up["draft_id"]])["value_effects"][0]["at_other_values"]
    assert not any("its_first50_items_pushed_below_200" in r for r in rows)


def test_e2_the_planner_asks_when_readings_diverge_and_keeps_what_is_fine():
    from feedctrl import feed_llm as FL
    assert "two sensible readings would lead to clearly different changes" in FL.PROPOSE_PROMPT
    assert "keeps at least its current place" in FL.PROPOSE_PROMPT
    assert "its_first50_items_pushed_below_200" in FL.CHECK_PROMPT



# ---- review of e752c19: memory correction only on affirmative claims in new drafts; copies need a long shared title
# and caption start; every item the draft names counts; revision sentences removed in place
def test_e3_short_shared_titles_and_items_already_acted_on_are_not_called_copies(store):
    for i in (12, 30):
        store.catalog[i] = {**store.catalog[i], "title": "I'm here", "caption": "different " + str(i)}
    store.__dict__.pop("_title_index", None)
    d = store.new_draft(7, [{"op": "place", "item_id": 12, "position": 1}], source="model")
    assert not any("same title" in f for f in store.preview(7, d["draft_id"])["facts"])
    for i in (12, 30):
        store.catalog[i] = {**store.catalog[i], "title": "The cat that opens a bottle of wine", "caption": "The cat that opens wine " + str(i)}
    store.__dict__.pop("_title_index", None)
    d2 = store.new_draft(7, [{"op": "place", "item_id": 12, "position": 1}, {"op": "hide", "target": {"kind": "item", "value": 30}}],
                         source="model")
    assert not any("same title" in f for f in store.preview(7, d2["draft_id"])["facts"])


def test_e3_duplicate_wording_does_not_say_upload():
    from feedctrl import feed_llm as FL
    import inspect
    assert "upload" not in FL.CHECK_PROMPT.split("duplicate_copies", 1)[1][:300]
    assert "upload" not in inspect.getsource(F.FeedStore._facts).split("same title", 1)[0][-200:]



# ---- review of 5002c97: regex checks on the model's text stated false corrections; they are removed. The model's
# words reach the person unchanged; the app's computed facts (what Apply saves, the preview) stay authoritative.
def test_e4_the_models_message_reaches_the_person_unchanged(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    msg = "Cooking is boosted to +0.20. My first plan used +0.50. It is saved as a lasting preference from now on."
    _calls(monkeypatch, app, lambda task, payload: _reply(changes=[{"op": "adjust", "target": {"kind": "category",
                                                                    "value": "Pets"}, "value": "0.2"}], message=msg))
    r = c.post("/api/propose", json={"user_id": 5, "request": "more pets"}).json()
    assert r["message"].startswith(msg) and "[App correction: nothing in this draft" not in r["message"]
    assert "[App note: the model mentions an earlier version" not in r["message"]
    assert any(f.startswith("Apply saves to memory: nothing") for f in r["draft"]["facts"])


# ---- strategy review (devD/devE): every preview states how the top ten's mix of kinds changes
def test_e5_the_preview_states_how_the_mix_of_kinds_changes(store):
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "1"}], source="manual")
    p = store.preview(7, d["draft_id"])
    line = next(f for f in p["facts"] if f.startswith("Kinds in the top ten:"))
    assert "Pets 2 to" in line and " now, " in line
    u = store.user(7)
    mix = store._trial_result(7, u, u.drafts[d["draft_id"]])["top10_mix"]
    assert mix["kinds_before"] == 5 and any(m["kind"] == "Pets" and m["after"] > m["before"] for m in mix["changed"])
    same = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.00001"}], source="manual")
    assert not any(f.startswith("Kinds in the top ten:") for f in store.preview(7, same["draft_id"])["facts"])
    from feedctrl import feed_llm as FL
    assert "top10_mix" in FL.CHECK_PROMPT


# ---- devE T12: a new item gets only the labels the person asked for, enforced by the app on a new draft
def test_e6_unasked_labels_are_removed_from_a_new_item(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    add = {"op": "add_item", "item": {"title": "Mum's dumplings", "description": "my first cooking video",
                                       "categories": ["Pets", "Health"], "tags": []}}
    _calls(monkeypatch, app, lambda task, payload: _reply(changes=[add], message="Added."))
    r = c.post("/api/propose", json={"user_id": 5, "request": "add my first video Mum's dumplings, I love my pets"}).json()
    item = next(ch for ch in r["draft"]["changes"] if ch["op"] == "add_item")["item"]
    assert item.get("kuairec_categories", item.get("categories")) == ["Pets"], item
    assert any("removed labels the request did not ask for from the new item: Health" in n for n in r["draft"]["notes"])
    from feedctrl import feed_llm as FL
    assert FL.unasked_item_labels([{"op": "add_item", "item": {"categories": ["Food tutorial"]}}], "my cooking video") == ["Food tutorial"]


# ---- devE diagnosis: sizing from the request's band, boosts that must stand without a count rule, one kind taking
# half the top ten flagged, follow-ups sized like first drafts, protection without boosting a whole kind
def test_e7_value_effects_show_top20_and_the_boost_without_its_count_rule(store):
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "0.02"},
                            {"op": "count", "target": {"kind": "category", "value": "Food"}, "within": 10, "min": 3}], source="model")
    u = store.user(7)
    rows = store._trial_result(7, u, u.drafts[d["draft_id"]])["value_effects"][0]["at_other_values"]
    assert all("its_items_in_top20" in r and "its_items_in_top10_without_count_rule" in r for r in rows)
    assert rows[0]["its_items_in_top10"] >= 3 > rows[0]["its_items_in_top10_without_count_rule"]


def test_e7_one_kind_filling_half_the_top_ten_is_flagged(store):
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.6"}], source="model")
    u = store.user(7)
    t = store._trial_result(7, u, u.drafts[d["draft_id"]])
    pets = sum(1 for x in t["top10_after"] if "Pets" in x["categories"])
    assert pets >= 5 and any(p.startswith("kind 'Pets' fills") for p in t["proportion"]), (pets, t["proportion"])


def test_e7_prompts_size_from_the_band_and_guard_follow_ups():
    from feedctrl import feed_llm as FL
    assert "not the bare minimum of your own check" in FL.CHECK_PROMPT
    assert "its_items_in_top10_without_count_rule" in FL.CHECK_PROMPT
    assert "never by boosting its whole kind" in FL.PROPOSE_PROMPT
    assert 'a follow-up asking\nfor "more" means about two more of the top ten' in FL.FOLLOWUP_CHECK_PROMPT


# ---- review of 67e4590: labels the person names (short, plural, other forms, other scripts, earlier turns) are kept
def test_e8_labels_the_person_names_are_kept():
    from feedctrl import feed_llm as FL
    item = lambda *cats: [{"op": "add_item", "item": {"categories": list(cats)}}]
    for label, request in (("Pet dog", "add a video of my pet dog"), ("Art", "put it under art"), ("Recipe", "label it recipes"),
                           ("Dance", "my dancing video"), ("Cars", "my new car video"), ("美食", "我的美食视频"),
                           ("Delicious food", "earlier: add it to delicious food. now: call it Mum's dumplings")):
        assert FL.unasked_item_labels(item(label), request) == [], (label, request)
    assert FL.unasked_item_labels(item("Food tutorial"), "my first cooking video") == ["Food tutorial"]
    assert FL.unasked_item_labels(item("Health"), "my pets video") == ["Health"]


def test_e8_the_kind_flag_needs_a_boost(store):
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": v}, "value": "-0.5"}
                            for v in ("Pets", "Health", "Travel")], source="model")
    u = store.user(7)
    assert not any(p.startswith("kind '") for p in store._trial_result(7, u, u.drafts[d["draft_id"]])["proportion"])


# ---- review of 73c4f99: any meaningful word of a longer category keeps it; matching is by whole words
def test_e9_one_named_word_keeps_a_longer_category_and_substrings_do_not():
    from feedctrl import feed_llm as FL
    item = lambda *cats: [{"op": "add_item", "item": {"categories": list(cats)}}]
    for label, request in (("Travel / Tourism", "add my video in the category travel"), ("Cute kids aged 4 to 12", "my kid video under kids"),
                           ("Pet cat", "add my cat video"), ("Technology digital products", "my video about technology")):
        assert FL.unasked_item_labels(item(label), request) == [], (label, request)
    for label, request in (("Art", "my birthday party"), ("Other", "a video for my mother"), ("Pets", "cleaning carpets"),
                           ("Delicious food", "my first cooking video"), ("Food tutorial", "my first cooking video")):
        assert FL.unasked_item_labels(item(label), request) == [label], (label, request)


# ---- review of c2d7509: the kind flag counts only gains made by the boosted items
def test_e10_the_kind_flag_ignores_gains_the_boosts_did_not_make(store):
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Travel"}, "value": "-0.5"},
                            {"op": "adjust", "target": {"kind": "category", "value": "Health"}, "value": "-0.5"},
                            {"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "-0.5"},
                            {"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "0.00001"}], source="model")
    u = store.user(7)
    t = store._trial_result(7, u, u.drafts[d["draft_id"]])
    assert not any(p.startswith("kind 'News'") for p in t["proportion"]), t["proportion"]
    boost = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.6"}], source="model")
    t2 = store._trial_result(7, u, u.drafts[boost["draft_id"]])
    assert any(p.startswith("kind 'Pets'") and "from your boosts" in p for p in t2["proportion"])


# ---- review of 6685f42: a kind already at half or more before the draft is never flagged; both prompts agree
def test_e11_a_kind_already_at_half_is_not_flagged_and_prompts_agree(store):
    from feedctrl import feed_llm as FL
    first = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.6"}], source="manual")
    store.apply(7, first["draft_id"])
    more = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.1"}], source="model")
    u = store.user(7)
    assert not any(p.startswith("kind 'Pets'") for p in store._trial_result(7, u, u.drafts[more["draft_id"]])["proportion"])
    assert "a boost or kind already at half or more before is listed only when it gains more than two" in FL.CHECK_PROMPT
    assert "not your doing" not in FL.FOLLOWUP_CHECK_PROMPT and "past half of the top ten" in FL.FOLLOWUP_CHECK_PROMPT


# ---- review of b3bb9f5: "more X" from 4 to 5 of the top ten is not flagged; past half is
def test_e12_the_kind_flag_fires_past_half_only(store):
    u = store.user(7)
    flags = lambda v: store._trial_result(7, u, u.drafts[store.new_draft(7, [{"op": "adjust", "target": {"kind": "category",
              "value": "Pets"}, "value": v}], source="model")["draft_id"]])["proportion"]
    vals = {v: [p for p in flags(v) if p.startswith("kind 'Pets'")] for v in ("0.25", "0.6", "1")}
    pets = lambda v: sum(1 for x in store._trial_result(7, u, u.drafts[store.new_draft(7, [{"op": "adjust", "target": {"kind": "category",
              "value": "Pets"}, "value": v}], source="model")["draft_id"]])["top10_after"] if "Pets" in x["categories"])
    for v, f in vals.items():
        assert bool(f) == (pets(v) > 5), (v, pets(v), f)


def _pets_after(store, u, v):
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": v}], source="manual")
    t = store._trial_result(7, u, u.drafts[d["draft_id"]])
    store.discard(7, d["draft_id"])
    return sum(1 for x in t["top10_after"] if "Pets" in x["categories"]), t["proportion"]


# ---- review of f96e025: "more X" when X already fills half or more is not flagged by either line
def test_e13_more_of_a_kind_already_at_half_is_not_flagged(store):
    u = store.user(7)

    vals = [f"{x / 100:.2f}" for x in range(1, 61)]
    start = next(v for v in vals if _pets_after(store, u, v)[0] == 5)
    first = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": start}], source="manual")
    store.apply(7, first["draft_id"])
    n, flags = next((r for r in (_pets_after(store, u, v) for v in vals) if r[0] == 6), (None, None))
    assert n == 6
    assert not any("Pets" in p for p in flags), flags


# ---- review of 2fce6a6: something already at half is still flagged once it gains more than two
def test_e14_a_kind_at_half_is_flagged_when_it_gains_more_than_two(store):
    u = store.user(7)

    vals = [f"{x / 100:.2f}" for x in range(1, 101)]
    start = next(v for v in vals if _pets_after(store, u, v)[0] == 5)
    first = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": start}], source="manual")
    store.apply(7, first["draft_id"])
    n, flags = next(r for r in (_pets_after(store, u, v) for v in vals) if r[0] >= 8)
    assert any("Pets" in p for p in flags), (n, flags)
    assert 0.01 in F.EFFECT_VALUES


# ---- review of 17ac0ca: a follow-up "more" is measured from the draft the person saw
def test_e15_followup_size_guards_start_from_the_draft_the_person_saw(store):
    from feedctrl import feed_llm as FL
    u = store.user(7)
    vals = [f"{x / 100:.2f}" for x in range(1, 101)]

    def trial(v, seen=None):
        d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": v}], source="model")
        t = store._trial_result(7, u, u.drafts[d["draft_id"]], seen=seen)
        return d, sum(1 for x in t["top10_after"] if "Pets" in x["categories"]), t["proportion"]
    seen = next(d for d, n, _ in (trial(v) for v in vals) if n == 5)
    for v in vals:
        _, n, prop = trial(v, seen=u.drafts[seen["draft_id"]])
        if n == 6:
            assert not any("Pets" in p for p in prop), prop
            _, n0, prop0 = trial(v)
            assert any("Pets" in p for p in prop0), prop0          # measured from the applied feed it would be listed
            break
    else:
        raise AssertionError("no value gives 6")
    assert "measured from the draft the person saw" in " ".join(FL.FOLLOWUP_CHECK_PROMPT.split())



# ---- review of 7952ed3: the seen draft is measured with its own items (a revision may drop an added item)
def test_e16_the_seen_draft_is_measured_with_its_own_items(store):
    u = store.user(7)
    vals = [f"{x / 100:.2f}" for x in range(1, 101)]
    add = {"op": "add_item", "item": {"title": "My cat", "description": "my cat", "categories": ["Pets"]}}

    def pets(t):
        return sum(1 for x in t["top10_after"] if "Pets" in x["categories"])
    seen = None
    for v in vals:
        d = store.new_draft(7, [add, {"op": "place", "item_id": "new:1", "position": 1},
                                {"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": v}], source="model")
        if pets(store._trial_result(7, u, u.drafts[d["draft_id"]])) == 5:
            seen = d
            break
    assert seen
    for v in vals:
        r = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": v}], source="model")
        t = store._trial_result(7, u, u.drafts[r["draft_id"]], seen=u.drafts[seen["draft_id"]])
        if pets(t) == 6:
            assert not any("Pets" in p for p in t["proportion"]), t["proportion"]
            break
    else:
        raise AssertionError("no value gives 6")


# ---- review of d0089e5: the check prompt sizes "a bit"/"more" as items brought in, not a total, and is self-contained
def test_e17_check_prompt_sizes_by_items_brought_in():
    from feedctrl import feed_llm as FL
    text = " ".join(FL.CHECK_PROMPT.split())
    assert '"a bit" brings about two or three more of its items into the top ten than now' in text
    assert "(rule 18:" not in text



# ---- devF diagnosis (A-C across devD-devF): depth below the top ten; count rule plus boost; no unasked lowering
def test_e18_depth_below_the_top_ten_and_sizing_rules(store):
    from feedctrl import feed_llm as FL
    d = store.new_draft(7, [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.2"}], source="model")
    u = store.user(7)
    rows = store._trial_result(7, u, u.drafts[d["draft_id"]])["value_effects"][0]["at_other_values"]
    assert all("its_items_in_top30" in r for r in rows)
    check = " ".join(FL.CHECK_PROMPT.split())
    assert "A count rule moves items only inside its window" in check
    assert "do not offer to in \"message\"" in " ".join(FL.PROPOSE_PROMPT.split())


# ---- review of 59dc0be: variety and mood requests may still thin what crowds the top ten; follow-ups get depth guidance
def test_e19_mood_and_variety_exception_and_followup_depth():
    from feedctrl import feed_llm as FL
    prop = " ".join(FL.PROPOSE_PROMPT.split())
    assert "Exception: a variety or mood request" in prop
    assert "A count rule moves items only inside its window" in " ".join(FL.FOLLOWUP_CHECK_PROMPT.split())



# ---- review of bc0b0c4: proportion may be met by a count cap; mood/variety thinning follows rule 18; rule 19 points at 19a
def test_e20_proportion_cap_and_rule_19_consistency():
    from feedctrl import feed_llm as FL
    check = " ".join(FL.CHECK_PROMPT.split())
    prop = " ".join(FL.PROPOSE_PROMPT.split())
    assert "by a small amount" not in prop and "as rule 18 describes" in prop
    assert "did not ask about (except as rule 19a allows)" in prop



# ---- review of dae9c80: the "keep the boost, cap the top ten" route contradicted three sizing rules; it is removed
def test_e21_no_cap_route_that_contradicts_sizing():
    from feedctrl import feed_llm as FL
    for p in (FL.CHECK_PROMPT, FL.FOLLOWUP_CHECK_PROMPT, FL.PROPOSE_PROMPT):
        text = " ".join(p.split())
        assert "cap the top ten with a count rule" not in text and "top-ten cap" not in text
    assert "still within the size and proportion rules for the top ten" in " ".join(FL.CHECK_PROMPT.split())



# ---- devG receipts: a hide covered by another hide changes nothing; a revision's unseen preview result is stated
def test_e22_hide_inside_another_hide_is_named(store):
    u = store.user(7)
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "Food"}},
                            {"op": "hide", "target": {"kind": "tag", "value": "spicy"}}], source="model")
    t = store._trial_result(7, u, u.drafts[d["draft_id"]])
    sp = set(store._affected_ids({"op": "hide", "target": {"kind": "tag", "value": "spicy"}}, store.items_for(u, {}), u.custom))
    fd = set(store._affected_ids({"op": "hide", "target": {"kind": "category", "value": "Food"}}, store.items_for(u, {}), u.custom))
    assert sp and sp <= fd
    assert any("spicy" in r.lower() for r in t["already_out_removals"]), t["already_out_removals"]
    assert not any("food" in r.lower() for r in t["already_out_removals"])


def test_e23_unmet_goal_after_unseen_revision_is_stated(files, monkeypatch):
    from tests.test_app_api import client
    c, app = client(files)
    pets = {"kind": "category", "value": "Pets"}
    first = [{"op": "adjust", "target": pets, "value": "0.5"}]
    later = [{"op": "hide", "target": pets}]                  # every check round revises to a plan that misses the goal
    def fake(task, system, payload, schema):
        ch = first if task == "propose" else later
        return ({"status": "draft", "message": "Pets now fill your top ten." if task == "check" else "", "changes": ch,
                 "edits": [], "removes": [], "assumptions": [], "alternatives": [], "search": [],
                 "expect": [{"what": "count", "target": pets, "within": 10, "min": 3, "says": "more pets in my top ten"}]},
                {"task": task, "provider": "mock", "model": "m", "cost_usd": 0.0})
    monkeypatch.setattr(app.state.llm, "complete", fake)
    d = c.post("/api/propose", json={"user_id": 5, "request": "more pets"}).json()["draft"]
    assert any("written before it saw the preview of its last revision" in n and "more pets in my top ten" in n
               for n in d["notes"]), d["notes"]



# ---- delegation review M6: a hide that partly overlaps another states what it newly removes, by category
def test_e24_partial_overlap_hide_states_what_it_newly_removes(store):
    u = store.user(7)
    items = store.items_for(u, {})
    spicy = set(store._affected_ids({"op": "hide", "target": {"kind": "tag", "value": "spicy"}}, items, u.custom))
    food = set(store._affected_ids({"op": "hide", "target": {"kind": "category", "value": "Food"}}, items, u.custom))
    assert spicy and spicy <= food
    # hide Food except one spicy item, then hide spicy: the spicy hide newly removes exactly that one item
    keep = sorted(spicy)[0]
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "Food"},
                             "except": [{"kind": "item", "value": keep}]},
                            {"op": "hide", "target": {"kind": "tag", "value": "spicy"}}], source="model")
    t = store._trial_result(7, u, u.drafts[d["draft_id"]])
    eff = {h["change"]: h for h in t["hide_effects"]}
    sp = next(h for k, h in eff.items() if "spicy" in k)
    assert sp["matches"] == len(spicy) and sp["newly_removed"] == 1, sp
    facts = store.preview(7, d["draft_id"])["facts"]
    assert any("spicy" in f and f"matches {len(spicy)} items, but only 1 of them" in f for f in facts), facts

def test_label_hide_does_not_recount_individually_hidden_items(store):
    u = store.user(7)
    items = store.items_for(u, {})
    tag = {"kind": "tag", "value": "spicy"}
    matches = store._affected_ids({"op": "hide", "target": tag}, items, u.custom)
    assert len(matches) > 1
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "item", "value": matches[0]}},
                            {"op": "hide", "target": tag}], source="manual")
    result = store._trial_result(7, u, u.drafts[d["draft_id"]])
    [effect] = result["hide_effects"]
    assert effect["matches"] == len(matches)
    assert effect["newly_removed"] == len(matches) - 1
    assert sum(effect["newly_removed_by_first_category"].values()) == len(matches) - 1
