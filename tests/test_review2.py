"""Regression tests for the second independent review (R1-1 to R1-9) of candidate b61d637."""
import pytest

from feedctrl import feed as F
from test_app_api import client, files  # noqa: F401  (fixture)
from test_feed import store  # noqa: F401  (fixture)


def _model(monkeypatch, app, fn):
    monkeypatch.setattr(app.state.llm, "complete", lambda task, system, payload, schema: (
        fn(task, payload), {"task": task, "provider": "mock", "model": "m", "cost_usd": 0.0, "latency_s": 0}))


def _model_propose(monkeypatch, app, reply):
    """The model's propose/check replies are scripted; classification uses the test provider (members need quotes)."""
    real = app.state.llm.complete
    monkeypatch.setattr(app.state.llm, "complete", lambda task, system, payload, schema: (
        (reply, {"task": task, "provider": "mock", "model": "m", "cost_usd": 0.0}) if task in ("propose", "check")
        else real(task, system, payload, schema)))


def _reply(changes=(), message="", alternatives=(), edits=(), removes=(), assumptions=(), status="draft"):
    return {"status": status, "message": message, "changes": list(changes), "edits": list(edits), "removes": list(removes),
            "assumptions": list(assumptions), "alternatives": list(alternatives), "search": []}


def test_r1_1_remove_button_forgets_the_lasting_preference_and_undo_restores_it(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}, "remember": True}], source="manual")
    s = store.apply(7, d["draft_id"])
    cid = s["changes"][0]["id"]
    assert len(s["memory"]) == 1
    s2 = store.remove_change(7, cid)
    assert s2["changes"] == [] and s2["memory"] == []
    s3 = store.undo(7)
    assert s3["changes"][0]["id"] == cid and [m["change"] for m in s3["memory"]] == ["Hide: KuaiRec category 'News'"]


def test_r1_2_a_reading_chosen_after_the_feed_changed_is_stale(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    alt = {"summary": "Less health instead", "changes": [{"op": "adjust", "target": {"kind": "category", "value": "Health"}, "value": "-0.1"}]}
    _model(monkeypatch, app, lambda task, p: _reply([{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.2"}],
                                                     "more pets", [alt]))
    d = c.post("/api/propose", json={"user_id": 5, "request": "more pets"}).json()["draft"]
    m = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "adjust", "target": {"kind": "category", "value": "Health"}, "value": "0.5"}]}).json()
    assert c.post("/api/apply", json={"user_id": 5, "draft_id": m["draft_id"]}).status_code == 200
    a = c.post("/api/draft", json={"user_id": 5, "alternative_of": d["draft_id"], "alternative_index": 0}).json()
    assert a["stale"] is True
    assert c.post("/api/apply", json={"user_id": 5, "draft_id": a["draft_id"]}).status_code == 409


def test_r1_2_an_option_chosen_after_the_feed_changed_is_stale(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    opt = {"summary": "Hide pets", "changes": [{"op": "hide", "target": {"kind": "category", "value": "Pets"}}]}
    _model(monkeypatch, app, lambda task, p: _reply(message="Which?", alternatives=[opt], status="needs_input"))
    assert c.post("/api/propose", json={"user_id": 5, "request": "the animal ones"}).json()["draft"] is None
    m = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "hide", "target": {"kind": "category", "value": "Health"}}]}).json()
    assert c.post("/api/apply", json={"user_id": 5, "draft_id": m["draft_id"]}).status_code == 200
    o = c.post("/api/draft", json={"user_id": 5, "from_question": True, "alternative_index": 0}).json()
    assert o["stale"] is True
    assert c.post("/api/apply", json={"user_id": 5, "draft_id": o["draft_id"]}).status_code == 409


def test_r1_3_a_discarded_or_undone_drafts_after_side_has_no_new_item(store):
    for undo in (False, True):
        live = store.state(7)["feed"]
        d = store.new_draft(7, [{"op": "add_item", "item": {"title": "Mine", "description": "d"}}], source="manual")
        if undo:
            store.apply(7, d["draft_id"])
            store.undo(7)
        else:
            store.discard(7, d["draft_id"])
        page = store.ranking(7, draft_id=d["draft_id"], side="after", offset=0, limit=500)
        assert page["eligible"] == live["eligible"]
        assert [i["item_id"] for i in page["items"]] == live["ranked_ids"]


def test_r1_4_a_revision_removing_a_change_not_in_the_draft_is_refused(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    hide = [{"op": "hide", "target": {"kind": "category", "value": "Pets"}}]
    _model(monkeypatch, app, lambda task, p: _reply(hide, "hidden"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "no pets"}).json()["draft"]
    _model(monkeypatch, app, lambda task, p: _reply(message="I removed the comedy hide", removes=["nope1234"]))
    r = c.post("/api/propose", json={"user_id": 5, "request": "drop the comedy one", "draft_id": d["draft_id"]})
    assert r.status_code == 409 and "left as it was" in r.json()["detail"]
    after = c.get(f"/api/draft?user_id=5&draft_id={d['draft_id']}").json()
    assert after["changes"] == d["changes"] and after.get("notes") == d.get("notes")


def test_r1_5_the_models_revision_is_not_saved_as_the_persons_correction(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model(monkeypatch, app, lambda task, p: _reply([{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.15"}], "more"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "more pets"}).json()["draft"]
    pid = d["changes"][0]["id"]
    _model(monkeypatch, app, lambda task, p: _reply(message="twice as strong", edits=[{"change_id": pid, "set": {"value": "0.30000"}}]))
    d2 = c.post("/api/propose", json={"user_id": 5, "request": "twice as strong", "draft_id": d["draft_id"]}).json()["draft"]
    ch = d2["changes"][0]
    assert ch["text"] == "Show more +0.30000: KuaiRec category 'Pets'"
    assert ch["why"] != "Edited by you." and not ch["edited"]
    assert not [w for w in d2["will_save"] if w["kind"] == "correction"]
    s = c.post("/api/apply", json={"user_id": 5, "draft_id": d["draft_id"]}).json()
    assert not [m for m in s["memory"] if m["kind"] == "correction"]
    # the person's own edit is still saved as a correction
    _model(monkeypatch, app, lambda task, p: _reply([{"op": "adjust", "target": {"kind": "category", "value": "Health"}, "value": "0.15"}], "more"))
    e = c.post("/api/propose", json={"user_id": 5, "request": "more health"}).json()["draft"]
    e2 = c.post("/api/draft/edit", json={"user_id": 5, "draft_id": e["draft_id"], "change_id": e["changes"][0]["id"], "values": {"value": "0.4", "keep_correction": True}}).json()
    assert [w["kind"] for w in e2["will_save"]] == ["correction"]


@pytest.mark.parametrize("extra", [{"file": "x.mp4"}, {"media_url": "http://x/y.mp4"}])
def test_r1_7_unknown_fields_beside_a_new_item_are_refused(store, extra):
    with pytest.raises(F.FeedError, match="title and a description only"):
        store.new_draft(7, [{"op": "add_item", "item": {"title": "t", "description": "d"}, **extra}], source="manual")


def test_r1_8_a_boolean_is_not_a_rank(store):
    with pytest.raises(F.FeedError, match="whole number"):
        store.new_draft(7, [{"op": "place", "item_id": 5, "position": True}], source="manual")


def test_r1_9_an_accepted_revision_without_words_never_keeps_the_old_wording(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    alt = {"summary": "Old reading: +0.3 on pets", "changes": [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.3"}]}
    def fn(task, p):
        if task == "propose":
            return _reply([{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.3"}], "Pets +0.3",
                          [alt], assumptions=["+0.3 is enough"])
        return _reply([{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.1"}], "")
    _model(monkeypatch, app, fn)
    r = c.post("/api/propose", json={"user_id": 5, "request": "a few more pets"}).json()
    d = r["draft"]
    assert [x["text"] for x in d["changes"]] == ["Show more +0.10000: KuaiRec category 'Pets'"]
    assert "+0.3" not in (r["message"] or "") and not any("+0.3" in a for a in d["assumptions"])
    assert d["alternatives"] == []


def test_r2_1_a_draft_edited_elsewhere_cannot_be_applied_from_an_older_view(store):
    d = store.new_draft(7, [{"op": "item", "item_id": 6, "direction": "up", "weight": "0.25"}], source="manual")
    seen = d["rev"]
    e = store.edit_draft(7, d["draft_id"], add=[{"op": "hide", "target": {"kind": "item", "value": 2}}])   # another tab
    assert e["rev"] != seen
    before = store.state(7)
    with pytest.raises(F.FeedError, match="changed after this page showed it") as exc:
        store.apply(7, d["draft_id"], rev=seen)
    assert exc.value.status == 409 and store.state(7)["feed"] == before["feed"]
    s = store.apply(7, d["draft_id"], rev=e["rev"])           # the view that shows both changes can apply them
    assert [c["op"] for c in s["changes"]] == ["item", "hide"]


def test_r2_1_a_failed_edit_does_not_change_the_revision(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}}], source="manual")
    with pytest.raises(F.FeedError):
        store.edit_draft(7, d["draft_id"], add=[{"op": "hide", "target": {"kind": "category", "value": "No such"}}])
    assert store.apply(7, d["draft_id"], rev=d["rev"])["changes"]


# ---- independent recheck of cc9af41 (N1-N5)
def test_n1_the_persons_correction_survives_a_model_revision_that_leaves_the_value(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model(monkeypatch, app, lambda task, p: _reply([{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.12"},
                                                      {"op": "hide", "target": {"kind": "category", "value": "Health"}}], "more"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "more pets, no health"}).json()["draft"]
    pid = d["changes"][0]["id"]
    e = c.post("/api/draft/edit", json={"user_id": 5, "draft_id": d["draft_id"], "change_id": pid, "values": {"value": "0.08", "keep_correction": True}}).json()
    assert [w["kind"] for w in e["will_save"]] == ["correction"]
    for same in ({"value": "0.08000"}, {}):   # the model "keeps" the value, explicitly or by an empty edit
        _model(monkeypatch, app, lambda task, p: _reply(message="kept", edits=[{"change_id": pid, "set": same}]))
        r = c.post("/api/propose", json={"user_id": 5, "request": "keep the pets boost as it is now", "draft_id": d["draft_id"]})
        assert r.status_code == 200, r.json()
        d2 = r.json()["draft"]
        ch = d2["changes"][0]
        assert ch["text"] == "Show more +0.08000: KuaiRec category 'Pets'" and ch["why"] == "Edited by you." and ch["edited"]
        assert [w["kind"] for w in d2["will_save"]] == ["correction"]


def test_n2_dropping_a_new_item_and_its_placement_in_one_revision_works(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model(monkeypatch, app, lambda task, p: _reply([{"op": "add_item", "item": {"title": "Morning run", "description": "by the river"}},
                                                      {"op": "place", "item_id": "new:1", "position": 3},
                                                      {"op": "hide", "target": {"kind": "category", "value": "Health"}}], "added"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "add my morning run at #3 and no health"}).json()["draft"]
    add_id, place_id, hide_id = [x["id"] for x in d["changes"]]
    _model(monkeypatch, app, lambda task, p: _reply(message="dropped", removes=[add_id, place_id]))
    r = c.post("/api/propose", json={"user_id": 5, "request": "forget the morning run video completely", "draft_id": d["draft_id"]})
    assert r.status_code == 200, r.json()
    assert [x["id"] for x in r.json()["draft"]["changes"]] == [hide_id]


def test_n3_a_manual_change_the_model_revises_is_marked_as_the_models(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model(monkeypatch, app, lambda task, p: _reply([{"op": "hide", "target": {"kind": "category", "value": "Health"}}], "x"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "no health"}).json()["draft"]
    e = c.post("/api/draft/edit", json={"user_id": 5, "draft_id": d["draft_id"], "add": [
        {"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.2"}]}).json()
    mid = e["changes"][1]["id"]
    assert e["changes"][1]["source"] == "manual"
    _model(monkeypatch, app, lambda task, p: _reply(message="stronger", edits=[{"change_id": mid, "set": {"value": "0.40000"}}]))
    d2 = c.post("/api/propose", json={"user_id": 5, "request": "pets stronger", "draft_id": d["draft_id"]}).json()["draft"]
    assert d2["changes"][1]["source"] == "model" and d2["changes"][1]["text"] == "Show more +0.40000: KuaiRec category 'Pets'"


@pytest.mark.parametrize("change", [{"op": "place", "item_id": 5, "position": 2, "file": "x.mp4"},
                                    {"op": "hide", "target": {"kind": "category", "value": "News"}, "url": "http://x"}])
def test_n5_unknown_fields_on_any_change_are_refused(store, change):
    with pytest.raises(F.FeedError, match="does not take"):
        store.new_draft(7, [change], source="manual")


# ---- independent recheck 2 of 15af193 (D1-D3)
def test_rc2_d1_removing_a_new_item_also_removes_a_show_only_of_it(store):
    d = store.new_draft(7, [{"op": "add_item", "item": {"title": "Live clip"}},
                            {"op": "only", "targets": [{"kind": "item", "value": "new:1"}]}], source="manual")
    add_id = d["changes"][0]["id"]
    e = store.edit_draft(7, d["draft_id"], remove=add_id)
    assert e["changes"] == [] and not e["applicable"]
    d2 = store.new_draft(7, [{"op": "add_item", "item": {"title": "Live clip"}},
                             {"op": "only", "targets": [{"kind": "item", "value": "new:1"}, {"kind": "category", "value": "Pets"}]}], source="manual")
    e2 = store.edit_draft(7, d2["draft_id"], remove=d2["changes"][0]["id"])
    assert [c["text"] for c in e2["changes"]] == ["Show only: KuaiRec category 'Pets'"] and e2["after"]["eligible"] > 0


def test_rc2_d2_a_hand_made_value_is_never_saved_as_a_correction_of_the_model(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.3"}]}).json()
    cid = d["changes"][0]["id"]
    c.post("/api/draft/edit", json={"user_id": 5, "draft_id": d["draft_id"], "change_id": cid, "values": {"value": "0.5"}})
    _model(monkeypatch, app, lambda task, p: _reply(message="except health", edits=[{"change_id": cid, "set": {"except": [{"kind": "category", "value": "Health"}]}}]))
    d2 = c.post("/api/propose", json={"user_id": 5, "request": "but not health ones", "draft_id": d["draft_id"]}).json()["draft"]
    assert not [w for w in d2["will_save"] if w["kind"] == "correction"]
    s = c.post("/api/apply", json={"user_id": 5, "draft_id": d["draft_id"]}).json()
    assert not [m for m in s["memory"] if m["kind"] == "correction"]


@pytest.mark.parametrize("change", [
    {"op": "adjust", "target": {"kind": "category", "value": "News"}, "targets": [{"kind": "category", "value": "Pets"}], "value": "0.3"},
    {"op": "hide", "target": {"kind": "category", "value": "News"}, "value": "0.3"},
    {"op": "adjust", "target": {"kind": "category", "value": "News"}, "value": "0.3", "position": 2},
    {"op": "sort", "by": "ranker", "target": {"kind": "category", "value": "News"}},
    {"op": "only", "targets": [{"kind": "category", "value": "News"}], "max": 3},
    {"op": "item", "item_id": 5, "direction": "up", "weight": "0.2", "position": 1},
    {"op": "hide", "target": {"kind": "category", "value": "News", "extra": 1}},
    {"op": "watch", "target": {"kind": "category", "value": "News"}, "then": {"op": "hide", "file": "x"}}])
def test_rc2_d3_a_field_of_another_change_type_is_refused(store, change):
    with pytest.raises(F.FeedError, match="does not take|only; "):
        store.new_draft(7, [change], source="manual")


# ---- independent recheck 3 of 4289587 (N1, N3)
def test_rc3_n1_removing_a_new_category_removes_what_refers_to_it(store):
    d = store.new_draft(7, [{"op": "define", "label": "PY", "definition": "my picks", "members": [5]},
                            {"op": "only", "targets": [{"kind": "custom", "value": "PY"}]},
                            {"op": "adjust", "target": {"kind": "custom", "value": "PY"}, "value": "0.2"},
                            {"op": "hide", "target": {"kind": "category", "value": "News"}, "except": [{"kind": "custom", "value": "PY"}]}],
                        source="manual")
    e = store.edit_draft(7, d["draft_id"], remove=d["changes"][0]["id"])
    assert [c["text"] for c in e["changes"]] == ["Hide: KuaiRec category 'News'"]
    assert e["after"]["eligible"] > 0


def test_rc3_n1_apply_refuses_a_show_only_on_a_category_that_no_longer_exists(store):
    d = store.new_draft(7, [{"op": "define", "label": "PZ", "definition": "x", "members": [5]}], source="manual")
    store.apply(7, d["draft_id"])
    d2 = store.new_draft(7, [{"op": "only", "targets": [{"kind": "custom", "value": "PZ"}, {"kind": "category", "value": "Pets"}]}], source="manual")
    store.user(7).custom.pop("PZ")           # the category is gone by the time of Apply
    with pytest.raises(F.FeedError, match="no longer exists"):
        store.apply(7, d2["draft_id"])


def test_rc3_n3_a_follow_up_that_changes_a_change_type_is_refused(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model(monkeypatch, app, lambda task, p: _reply([{"op": "hide", "target": {"kind": "category", "value": "Health"}}], "x"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "no health"}).json()["draft"]
    _model(monkeypatch, app, lambda task, p: _reply(message="Now it is a boost", edits=[{"change_id": d["changes"][0]["id"],
                                                     "set": {"op": "adjust", "value": "0.2"}}]))
    r = c.post("/api/propose", json={"user_id": 5, "request": "boost it instead", "draft_id": d["draft_id"]})
    assert r.status_code == 400 and "left as it was" in r.json()["detail"]
    after = c.get(f"/api/draft?user_id=5&draft_id={d['draft_id']}").json()
    assert after["changes"] == d["changes"] and after["rev"] == d["rev"]


# ---- independent recheck 4 of cb54f13
def test_rc4_d1_a_draft_that_empties_the_feed_is_not_applicable_and_apply_refuses_it(store):
    d = store.new_draft(7, [{"op": "add_item", "item": {"title": "Mine", "description": "d", "your_categories": ["Mine"]}},
                            {"op": "define", "label": "Mine", "definition": "mine", "members": []},
                            {"op": "only", "targets": [{"kind": "custom", "value": "Mine"}]}], source="manual")
    assert d["applicable"]
    e = store.edit_draft(7, d["draft_id"], remove=d["changes"][0]["id"])
    assert e["after"]["eligible"] == 0 and e["empty"] and not e["applicable"]
    before = store.state(7)["feed"]
    with pytest.raises(F.FeedError, match="no item in the feed"):
        store.apply(7, d["draft_id"])
    assert store.state(7)["feed"] == before


def test_rc4_d2_an_item_removed_by_the_app_is_not_a_correction(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model(monkeypatch, app, lambda task, p: _reply([{"op": "add_item", "item": {"title": "Mine", "description": "d"}},
                                                      {"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.2",
                                                       "except": [{"kind": "item", "value": "new:1"}]}], "x"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "more pets but not my clip"}).json()["draft"]
    add_id, adj_id = d["changes"][0]["id"], d["changes"][1]["id"]
    _model(monkeypatch, app, lambda task, p: _reply(message="dropped", removes=[add_id]))
    c.post("/api/propose", json={"user_id": 5, "request": "forget my clip", "draft_id": d["draft_id"]})
    e = c.post("/api/draft/edit", json={"user_id": 5, "draft_id": d["draft_id"], "change_id": adj_id, "values": {"value": "0.3", "keep_correction": True}}).json()
    corr = [w for w in e["will_save"] if w["kind"] == "correction"]
    assert len(corr) == 1 and set(corr[0]["corrected"]) == {"value"}


def test_rc4_d3_renaming_a_new_category_carries_its_uses_along(store):
    # recheck 4 found the uses left pointing at the old name; recheck 5 found a refusal unhelpful: the uses follow
    d = store.new_draft(7, [{"op": "define", "label": "Ren", "definition": "x", "members": [5]},
                            {"op": "adjust", "target": {"kind": "custom", "value": "Ren"}, "value": "0.2"},
                            {"op": "only", "targets": [{"kind": "custom", "value": "Ren"}, {"kind": "category", "value": "Pets"}]}],
                        source="manual")
    e = store.edit_draft(7, d["draft_id"], change_id=d["changes"][0]["id"], values={"label": "Other"})
    assert e["changes"][1]["target"] == {"kind": "custom", "value": "Other"}
    assert {"kind": "custom", "value": "Other"} in e["changes"][2]["targets"] and e["after"]["eligible"] > 0
    s = store.apply(7, d["draft_id"])
    assert "Other" in s["custom"] and "Ren" not in s["custom"]


def test_rc4_d4_two_new_categories_with_one_name_are_refused(store):
    with pytest.raises(F.FeedError, match="both called"):
        store.new_draft(7, [{"op": "define", "label": "Twin", "definition": "a", "members": [5]},
                            {"op": "define", "label": "Twin", "definition": "b", "members": [6]}], source="manual")
    d = store.new_draft(7, [{"op": "define", "label": "Twin", "definition": "a", "members": [5]}], source="manual")
    with pytest.raises(F.FeedError, match="both called"):
        store.edit_draft(7, d["draft_id"], add=[{"op": "define", "label": "Twin", "definition": "b", "members": [6]}])
    assert len(store.preview(7, d["draft_id"])["changes"]) == 1


@pytest.mark.parametrize("change", [
    {"op": "watch", "target": {"kind": "category", "value": "News"}, "then": {"op": "hide", "value": "0.5"}},
    {"op": "watch", "target": {"kind": "category", "value": "News"}, "then": {"op": "place", "position": 2, "value": "0.5"}},
    {"op": "watch", "target": {"kind": "category", "value": "News"}, "then": {"op": "adjust", "value": "0.5", "position": 2}},
    {"op": "define", "label": "M", "definition": "x", "members": [{"item_id": 5, "colour": "red"}]}])
def test_rc4_d5_misplaced_fields_are_refused(store, change):
    with pytest.raises(F.FeedError, match="not supported"):
        store.new_draft(7, [change], source="manual")


def test_rc4_d5_a_new_items_id_or_categories_cannot_be_edited(store):
    d = store.new_draft(7, [{"op": "add_item", "item": {"title": "t", "description": "d"}}], source="manual")
    for bad in ({"item_id": 5}, {"your_categories": ["Nope"]}, {"origin": "kuairec"}):
        with pytest.raises(F.FeedError, match="cannot be edited"):
            store.edit_draft(7, d["draft_id"], change_id=d["changes"][0]["id"], values={"item": bad})


def test_rc4_d7_a_hand_made_value_the_model_never_proposed_is_never_a_correction(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.2"}]}).json()
    cid = d["changes"][0]["id"]
    _model(monkeypatch, app, lambda task, p: _reply(message="health instead", edits=[{"change_id": cid, "set": {"target": {"kind": "category", "value": "Health"}}}]))
    c.post("/api/propose", json={"user_id": 5, "request": "make that health", "draft_id": d["draft_id"]})
    e = c.post("/api/draft/edit", json={"user_id": 5, "draft_id": d["draft_id"], "change_id": cid, "values": {"value": "0.4"}}).json()
    assert not [w for w in e["will_save"] if w["kind"] == "correction"]
    # a target is not a field the page edits in the change row, so it is never saved as a correction (recheck 6)
    e2 = c.post("/api/draft/edit", json={"user_id": 5, "draft_id": d["draft_id"], "change_id": cid,
                                         "values": {"target": {"kind": "category", "value": "Pets"}}}).json()
    assert not [w for w in e2["will_save"] if w["kind"] == "correction"]


def test_rc4_d6_a_follow_up_is_refused_if_the_draft_changed_while_the_model_answered(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model(monkeypatch, app, lambda task, p: _reply([{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.2"}], "x"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "more pets"}).json()["draft"]
    cid = d["changes"][0]["id"]
    def answer(task, p):     # the person edits the draft by hand while the model is answering
        c.post("/api/draft/edit", json={"user_id": 5, "draft_id": d["draft_id"], "change_id": cid, "values": {"value": "0.4"}})
        return _reply(message="stronger", edits=[{"change_id": cid, "set": {"value": "0.9"}}])
    _model(monkeypatch, app, answer)
    r = c.post("/api/propose", json={"user_id": 5, "request": "much stronger", "draft_id": d["draft_id"]})
    assert r.status_code == 409 and "while the model was answering" in r.json()["detail"]
    assert c.get(f"/api/draft?user_id=5&draft_id={d['draft_id']}").json()["changes"][0]["text"] == "Show more +0.40000: KuaiRec category 'Pets'"


# ---- independent recheck 5 of 1785dfa
def test_rc5_1_adding_an_item_to_a_models_new_category_is_not_a_correction(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    real = app.state.llm.complete
    plan = _reply([{"op": "define", "label": "Dogs", "definition": "videos about pets"},
                   {"op": "adjust", "target": {"kind": "custom", "value": "Dogs"}, "value": "0.2"}], "x")
    monkeypatch.setattr(app.state.llm, "complete", lambda task, system, payload, schema: (
        (plan, {"task": task, "provider": "mock", "model": "m", "cost_usd": 0.0}) if task == "propose" else real(task, system, payload, schema)))
    d = c.post("/api/propose", json={"user_id": 5, "request": "more dog videos"}).json()["draft"]
    e = c.post("/api/draft/edit", json={"user_id": 5, "draft_id": d["draft_id"], "add": [
        {"op": "add_item", "item": {"title": "My dog", "description": "d", "your_categories": ["Dogs"]}}]}).json()
    assert not [w for w in e["will_save"] if w["kind"] == "correction"]


def test_rc5_2_recompute_keeps_hand_made_values_out_of_corrections(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "count", "target": {"kind": "category", "value": "Pets"}, "within": 10, "min": 2}]}).json()
    cid = d["changes"][0]["id"]
    _model(monkeypatch, app, lambda task, p: _reply(message="at least 3", edits=[{"change_id": cid, "set": {"min": 3}}]))
    c.post("/api/propose", json={"user_id": 5, "request": "at least three", "draft_id": d["draft_id"]})
    e = c.post("/api/draft/edit", json={"user_id": 5, "draft_id": d["draft_id"], "change_id": cid, "values": {"max": 5}}).json()
    assert not [w for w in e["will_save"] if w["kind"] == "correction"]
    o = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "hide", "target": {"kind": "category", "value": "Health"}}]}).json()
    c.post("/api/apply", json={"user_id": 5, "draft_id": o["draft_id"]})
    r = c.post("/api/draft/rebase", json={"user_id": 5, "draft_id": d["draft_id"]}).json()
    assert not [w for w in r["will_save"] if w["kind"] == "correction"], r["will_save"]


def test_rc5_3_recompute_works_when_a_placement_is_listed_before_its_new_item(store):
    d = store.new_draft(7, [{"op": "place", "item_id": "new:1", "position": 2},
                            {"op": "add_item", "item": {"title": "Mine", "description": "d"}}], source="manual")
    other = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}}], source="manual")
    store.apply(7, other["draft_id"])
    n = len(store.user(7).drafts)
    r = store.rebase(7, d["draft_id"])
    assert not r["stale"] and r["applicable"] and len(store.user(7).drafts) == n + 1
    s = store.apply(7, r["draft_id"])
    assert s["feed"]["items"][1]["title"] == "Mine"


def test_rc5_3_a_failed_recompute_leaves_no_orphan_draft(store, monkeypatch):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}}], source="manual")
    other = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "Food"}}], source="manual")
    store.apply(7, other["draft_id"])
    n = len(store.user(7).drafts)
    monkeypatch.setattr(store, "_check_draft", lambda u, d: (_ for _ in ()).throw(F.FeedError("x")))
    with pytest.raises(F.FeedError):
        store.rebase(7, d["draft_id"])
    assert len(store.user(7).drafts) == n


def test_rc5_5_values_the_model_never_gave_are_not_corrections(store):
    d = store.new_draft(7, [{"op": "count", "target": {"kind": "category", "value": "Food"}, "within": 10, "min": 2, "source": "model"},
                            {"op": "item", "item_id": 6, "direction": "up", "source": "model"}], source="model", request="r")
    store.edit_draft(7, d["draft_id"], change_id=d["changes"][0]["id"], values={"max": 4})
    e = store.edit_draft(7, d["draft_id"], change_id=d["changes"][1]["id"], values={"weight": "0.9"})
    assert not [w for w in e["will_save"] if w["kind"] == "correction"]
    e2 = store.edit_draft(7, d["draft_id"], change_id=d["changes"][0]["id"], values={"min": 3, "keep_correction": True})   # a model value: a correction
    corr = [w for w in e2["will_save"] if w["kind"] == "correction"]
    assert len(corr) == 1 and set(corr[0]["corrected"]) == {"min"}


def test_rc5_6_a_new_definition_does_not_keep_claiming_the_old_check(store):
    d = store.new_draft(7, [{"op": "define", "label": "Cook", "definition": "cooking",
                             "members": [{"item_id": 5, "quote": "about food", "field": "caption", "reason": "food"}]}], source="manual")
    e = store.edit_draft(7, d["draft_id"], change_id=d["changes"][0]["id"], values={"definition": "cars"})
    ch = e["changes"][0]
    assert "earlier definition" in ch["matches_note"] and all(set(m) == {"item_id"} for m in ch["members"])


def test_rc5_7_removing_a_change_not_in_the_draft_is_refused(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}}], source="manual")
    with pytest.raises(F.FeedError) as exc:
        store.edit_draft(7, d["draft_id"], remove="nope")
    assert exc.value.status == 404 and store.preview(7, d["draft_id"])["rev"] == d["rev"]


# ---- independent recheck 6 of dceebaa
def test_rc6_d1_renaming_a_models_category_saves_no_correction(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    real = app.state.llm.complete
    plan = _reply([{"op": "define", "label": "Cooking", "definition": "videos about pets"},
                   {"op": "adjust", "target": {"kind": "custom", "value": "Cooking"}, "value": "0.3"}], "x")
    monkeypatch.setattr(app.state.llm, "complete", lambda task, system, payload, schema: (
        (plan, {"task": task, "provider": "mock", "model": "m", "cost_usd": 0.0}) if task == "propose" else real(task, system, payload, schema)))
    d = c.post("/api/propose", json={"user_id": 5, "request": "cooking at home, more"}).json()["draft"]
    did, aid = d["changes"][0]["id"], d["changes"][1]["id"]
    _model(monkeypatch, app, lambda task, p: _reply(message="renamed, smaller", edits=[{"change_id": did, "set": {"label": "Home kitchen"}},
                                                                                      {"change_id": aid, "set": {"value": "0.1"}}]))
    d2 = c.post("/api/propose", json={"user_id": 5, "request": "rename it Home kitchen and boost less", "draft_id": d["draft_id"]}).json()["draft"]
    assert d2["changes"][1]["target"] == {"kind": "custom", "value": "Home kitchen"}
    assert not [w for w in d2["will_save"] if w["kind"] == "correction"]
    e = c.post("/api/draft/edit", json={"user_id": 5, "draft_id": d["draft_id"], "change_id": did, "values": {"label": "Kitchen"}}).json()
    assert not [w for w in e["will_save"] if w["kind"] == "correction"]


def test_rc6_d2_a_follow_up_can_edit_a_change_to_use_what_it_adds(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    real = app.state.llm.complete
    _model_propose(monkeypatch, app, _reply([{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.2"}], "x"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "more pets"}).json()["draft"]
    aid = d["changes"][0]["id"]
    monkeypatch.setattr(app.state.llm, "complete", real)
    _model_propose(monkeypatch, app, _reply([{"op": "define", "label": "Cats", "definition": "videos about pets"},
                                             {"op": "hide", "target": {"kind": "category", "value": "Health"}}],
                                            "cats instead", edits=[{"change_id": aid, "set": {"target": {"kind": "custom", "value": "Cats"}}}]))
    r = c.post("/api/propose", json={"user_id": 5, "request": "use a new Cats category for that boost, and hide health", "draft_id": d["draft_id"]})
    assert r.status_code == 200, r.json()
    t = [x["text"] for x in r.json()["draft"]["changes"]]
    assert any("your category 'Cats'" in x and x.startswith("Show more") for x in t) and any(x.startswith("Hide") for x in t), t


def test_rc6_d3_a_follow_up_can_clear_a_limit(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    _model(monkeypatch, app, lambda task, p: _reply([{"op": "count", "target": {"kind": "category", "value": "Pets"}, "within": 10, "min": 2, "max": 4}], "x"))
    d = c.post("/api/propose", json={"user_id": 5, "request": "2 to 4 pets in my top ten"}).json()["draft"]
    _model(monkeypatch, app, lambda task, p: _reply(message="I removed the minimum", edits=[{"change_id": d["changes"][0]["id"], "set": {}, "clear": ["min"]}]))
    d2 = c.post("/api/propose", json={"user_id": 5, "request": "drop the minimum", "draft_id": d["draft_id"]}).json()["draft"]
    assert d2["changes"][0]["min"] is None and d2["changes"][0]["max"] == 4


def test_rc6_d5_removing_and_adding_a_category_again_keeps_what_uses_it(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "define", "label": "Cats", "definition": "cats", "members": [1]},
                                                             {"op": "adjust", "target": {"kind": "custom", "value": "Cats"}, "value": "0.2"}]}).json()
    did = d["changes"][0]["id"]
    _model_propose(monkeypatch, app, _reply([{"op": "define", "label": "Cats", "definition": "videos about pets"}], "redefined", removes=[did]))
    r = c.post("/api/propose", json={"user_id": 5, "request": "redefine cats to include kittens, keep the boost", "draft_id": d["draft_id"]})
    assert r.status_code == 200, r.json()
    ch = r.json()["draft"]["changes"]
    assert [x["op"] for x in ch] == ["define", "adjust"] and ch[0]["definition"] == "videos about pets"


def test_rc6_d8_a_new_item_or_a_removal_cannot_be_a_lasting_preference(store):
    d = store.new_draft(7, [{"op": "add_item", "item": {"title": "t", "description": "d"}}], source="manual")
    with pytest.raises(F.FeedError, match="not saved as a lasting preference"):
        store.edit_draft(7, d["draft_id"], change_id=d["changes"][0]["id"], values={"remember": True})


# ---- independent recheck 7 of f9954ad
def test_rc7_d1_a_follow_up_can_rename_a_category_and_use_the_new_name(files, monkeypatch):  # noqa: F811
    c, app = client(files)
    d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "define", "label": "Cats", "definition": "cats", "members": [1]},
                                                             {"op": "adjust", "target": {"kind": "custom", "value": "Cats"}, "value": "0.2"}]}).json()
    did = d["changes"][0]["id"]
    _model(monkeypatch, app, lambda task, p: _reply([{"op": "count", "target": {"kind": "custom", "value": "Kitty clips"}, "within": 10, "min": 1}],
                                                     "renamed", edits=[{"change_id": did, "set": {"label": "Kitty clips"}}]))
    r = c.post("/api/propose", json={"user_id": 5, "request": "call it Kitty clips and keep at least one", "draft_id": d["draft_id"]})
    assert r.status_code == 200, r.json()
    ch = r.json()["draft"]["changes"]
    assert ch[0]["label"] == "Kitty clips" and ch[1]["target"]["value"] == "Kitty clips" and ch[2]["target"]["value"] == "Kitty clips"


def test_rc7_d2_the_page_is_told_which_edits_would_be_saved(store):
    d = store.new_draft(7, [{"op": "item", "item_id": 6, "direction": "up", "source": "model"},
                            {"op": "adjust", "target": {"kind": "category", "value": "Food"}, "value": "0.2", "source": "model"}],
                        source="model", request="r")
    store.edit_draft(7, d["draft_id"], change_id=d["changes"][0]["id"], values={"weight": "0.9"})     # app-filled weight
    e = store.edit_draft(7, d["draft_id"], change_id=d["changes"][1]["id"], values={"value": "0.4", "keep_correction": True})  # the model's value
    assert e["changes"][0]["correctable"] == [] and e["changes"][1]["correctable"] == ["value"]
    assert [w["change_id"] for w in e["will_save"] if w["kind"] == "correction"] == [e["changes"][1]["id"]]


def test_rc7_d5_new_members_drop_the_earlier_checks_note(store):
    d = store.new_draft(7, [{"op": "define", "label": "C", "definition": "x",
                             "members": [{"item_id": 5, "quote": "q", "field": "caption", "reason": "r"}]}], source="manual")
    store.user(7).drafts[d["draft_id"]]["changes"][0]["matches_note"] = "Members: 79 items, confirmed"
    e = store.edit_draft(7, d["draft_id"], change_id=d["changes"][0]["id"], values={"members": [6]})
    assert "matches_note" not in e["changes"][0] and "report" not in e["changes"][0]


def test_rc7_d7_a_stale_draft_is_not_edited(store):
    d = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "News"}}], source="manual")
    o = store.new_draft(7, [{"op": "hide", "target": {"kind": "category", "value": "Food"}}], source="manual")
    store.apply(7, o["draft_id"])
    with pytest.raises(F.FeedError, match="out of date") as exc:
        store.edit_draft(7, d["draft_id"], add=[{"op": "sort", "by": "ranker"}])
    assert exc.value.status == 409 and len(store.preview(7, d["draft_id"])["changes"]) == 1
