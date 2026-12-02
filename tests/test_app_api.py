"""The HTTP routes on a small fixture: both input routes, provider failure and timeout, no model, stale and repeat."""
import json

import pytest
from fastapi.testclient import TestClient

from feedctrl import app as A
from feedctrl.kuairec_catalog import ENGLISH_LABEL
from feedctrl.llm_providers import ProviderError

CATS = ["Delicious food", "Pets", "Social incident", "Health"]


@pytest.fixture()
def files(tmp_path):
    items = [{"item_id": i, "categories": [f"category_{i % 3}"]} for i in range(1, 31)]
    users = [{"user_id": 5, "train": [1, 2, 3], "request_history": [4, 5], "test": [6]},
             {"user_id": 9, "train": [7, 8, 9], "request_history": [10, 11], "test": [12]}]
    (tmp_path / "p.json").write_text(json.dumps({"metadata": {}, "items": items, "users": users}))
    en = {"label": ENGLISH_LABEL, "version": "test", "items": {str(i): {
        "caption": f"{CATS[i % 4].lower()} clip {i}" + (" scam money" if i % 7 == 0 else ""), "manual_cover_text": "",
        "first_level_category_name": CATS[i % 4], "second_level_category_name": "", "third_level_category_name": "",
        "topic_tag": ["cat"] if i % 4 == 1 else []} for i in range(1, 31)}}
    (tmp_path / "en.json").write_text(json.dumps(en))
    return tmp_path


def client(files, provider="mock", **kw):
    app = A.create_app(data_path=files / "p.json", english_path=files / "en.json", provider=provider, use_model=False,
                       replay_path=files / "none.json", **kw)
    return TestClient(app), app


def test_manual_and_language_routes_make_the_same_change(files):
    c, _ = client(files)
    m = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.25"}]}).json()
    l = c.post("/api/propose", json={"user_id": 5, "request": "more pets"}).json()["draft"]
    assert [x["text"] for x in m["changes"]] == [x["text"] for x in l["changes"]]
    assert m["after"]["items"] == l["after"]["items"]
    assert l["changes"][0]["source"] == "model" and m["changes"][0]["source"] == "manual"


def test_follow_up_revises_one_part_of_the_same_draft(files, monkeypatch):
    c, app = client(files)
    d = c.post("/api/propose", json={"user_id": 5, "request": "more pets"}).json()["draft"]
    d = c.post("/api/draft/edit", json={"user_id": 5, "draft_id": d["draft_id"], "add": [{"op": "hide", "target": {"kind": "category", "value": "Health"}}]}).json()
    pets_id = d["changes"][0]["id"]
    answer = {"status": "draft", "message": "stronger", "changes": [], "edits": [{"change_id": pets_id, "set": {"value": "0.75000"}}],
              "removes": [], "assumptions": [], "alternatives": [], "search": []}
    monkeypatch.setattr(app.state.llm, "complete", lambda task, system, payload, schema: (answer, {"task": task, "provider": "mock", "model": "m", "cost_usd": 0.0, "latency_s": 0}))
    d2 = c.post("/api/propose", json={"user_id": 5, "request": "make the pets one stronger", "draft_id": d["draft_id"]}).json()["draft"]
    assert d2["draft_id"] == d["draft_id"]
    assert [x["text"] for x in d2["changes"]] == ["Show more +0.75000: KuaiRec category 'Pets'", "Hide: KuaiRec category 'Health'"]


def test_no_model_explains_and_manual_still_works(files):
    c, _ = client(files, provider="none")
    r = c.post("/api/propose", json={"user_id": 5, "request": "more pets"})
    assert r.status_code == 503 and "manual controls" in r.json()["detail"]
    assert c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "hide", "target": {"kind": "category", "value": "Pets"}}]}).status_code == 200


@pytest.mark.parametrize("message,needle", [("The Claude CLI did not answer within 600 s.", "Try again, or use the manual controls"),
                                            ("The Claude CLI reported an error: overloaded", "Check that the model provider")])
def test_provider_failure_and_timeout_are_reported_without_a_fake_answer(files, monkeypatch, message, needle):
    c, app = client(files)
    def boom(*a, **k):
        raise ProviderError(message)
    monkeypatch.setattr(app.state.llm, "complete", boom)
    keep = lambda st: {k: v for k, v in st.items() if k not in ("last_language_error", "latest_draft", "pending_question", "language_running")}
    before = c.get("/api/state?user_id=5").json()
    r = c.post("/api/propose", json={"user_id": 5, "request": "more pets"})
    assert r.status_code == 502 and needle in r.json()["detail"] and "Nothing was changed" in r.json()["detail"]
    after = c.get("/api/state?user_id=5").json()
    assert keep(after) == keep(before) and needle in after["last_language_error"]      # kept to show after a reload


def test_malformed_model_reply_is_rejected(files, monkeypatch):
    c, app = client(files)
    monkeypatch.setattr(app.state.llm, "complete", lambda *a, **k: ({"status": "draft"}, {"task": "propose", "provider": "mock", "model": "m", "cost_usd": 0.0}))
    r = c.post("/api/propose", json={"user_id": 5, "request": "more pets"})
    assert r.status_code == 502 and "did not match the expected format" in r.json()["detail"]


def test_model_invented_label_is_refused(files, monkeypatch):
    c, app = client(files)
    ans = {"status": "draft", "message": "", "changes": [{"op": "hide", "target": {"kind": "category", "value": "Invented"}}],
           "edits": [], "removes": [], "assumptions": [], "alternatives": [], "search": []}
    monkeypatch.setattr(app.state.llm, "complete", lambda *a, **k: (ans, {"task": "propose", "provider": "mock", "model": "m", "cost_usd": 0.0}))
    r = c.post("/api/propose", json={"user_id": 5, "request": "hide invented"})
    assert r.status_code == 400 and "does not exist" in r.json()["detail"]


def test_needs_input_returns_the_question_and_no_draft(files):
    c, _ = client(files)
    r = c.post("/api/propose", json={"user_id": 5, "request": "put it at #"}).json()
    assert r["draft"] is None and r["status"] == "needs_input" and r["message"]


def test_empty_request_and_unknown_user(files):
    c, _ = client(files)
    assert c.post("/api/propose", json={"user_id": 5, "request": "  "}).status_code == 400
    assert c.get("/api/state?user_id=4242").status_code == 404


def test_new_category_from_language_is_classified_with_checked_quotes(files, monkeypatch):
    c, app = client(files)
    ans = {"status": "draft", "message": "category only", "changes": [{"op": "define", "label": "Scam", "definition": "videos about a scam"}],
           "edits": [], "removes": [], "assumptions": [], "alternatives": [], "search": []}
    real = app.state.llm.complete
    monkeypatch.setattr(app.state.llm, "complete", lambda task, system, payload, schema: (ans, {"task": task, "provider": "mock", "model": "m", "cost_usd": 0.0}) if task == "propose" else real(task, system, payload, schema))
    d = c.post("/api/propose", json={"user_id": 5, "request": "scam"}).json()["draft"]
    members = d["changes"][0]["members"]
    assert sorted(m["item_id"] for m in members) == [7, 14, 21, 28] and all(m["quote"] for m in members)
    assert [i["item_id"] for i in d["after"]["items"]] == [i["item_id"] for i in d["before"]["items"]]   # no feed action guessed


def test_apply_twice_and_stale_over_http(files):
    c, _ = client(files)
    mk = lambda v: c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": v}]}).json()
    a, b = mk("0.1"), mk("0.2")
    assert c.post("/api/apply", json={"user_id": 5, "draft_id": a["draft_id"]}).status_code == 200
    assert c.post("/api/apply", json={"user_id": 5, "draft_id": a["draft_id"]}).status_code == 409
    assert c.post("/api/apply", json={"user_id": 5, "draft_id": b["draft_id"]}).status_code == 409
    assert len(c.get("/api/state?user_id=5").json()["changes"]) == 1


def test_users_are_independent(files):
    c, _ = client(files)
    d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "hide", "target": {"kind": "category", "value": "Pets"}}]}).json()
    c.post("/api/apply", json={"user_id": 5, "draft_id": d["draft_id"]})
    assert c.get("/api/state?user_id=9").json()["changes"] == []


def test_one_box_takes_a_long_list_but_not_more_than_the_limit(files):
    from feedctrl.feed_llm import MAX_REQUEST
    c, _ = client(files)
    long_ok = ("more pets\n" + "x" * (MAX_REQUEST - 20))[:MAX_REQUEST]
    assert c.post("/api/propose", json={"user_id": 5, "request": long_ok}).status_code != 400
    r = c.post("/api/propose", json={"user_id": 5, "request": "x" * (MAX_REQUEST + 1)})
    assert r.status_code == 400 and "longer than" in r.json()["detail"]


def test_answering_the_models_question_sends_the_earlier_turn(files, monkeypatch):
    c, app = client(files)
    seen = {}
    def fake(task, system, payload, schema):
        seen.update(payload)
        return ({"status": "needs_input", "message": "Which part?", "changes": [], "edits": [], "removes": [], "assumptions": [], "alternatives": [], "search": []},
                {"task": task, "provider": "mock", "model": "m", "cost_usd": 0.0})
    monkeypatch.setattr(app.state.llm, "complete", fake)
    c.post("/api/propose", json={"user_id": 5, "request": "drop that part", "context": [{"request": "more and less pets", "reply": "Which part?"}]})
    assert seen["earlier_turns"] == [{"request": "more and less pets", "your_reply": "Which part?"}]


def test_revision_replaces_the_old_message_and_readings(files, monkeypatch):
    c, app = client(files)
    d = c.post("/api/propose", json={"user_id": 5, "request": "more pets"}).json()["draft"]
    pid = d["changes"][0]["id"]
    ans = {"status": "draft", "message": "Now exactly 0.12345.", "changes": [], "edits": [{"change_id": pid, "set": {"value": "0.12345"}, "why": "exact value"}],
           "removes": [], "assumptions": [], "alternatives": [], "search": []}
    monkeypatch.setattr(app.state.llm, "complete", lambda *a, **k: (ans, {"task": "propose", "provider": "mock", "model": "m", "cost_usd": 0.0}))
    d2 = c.post("/api/propose", json={"user_id": 5, "request": "exactly 0.12345", "draft_id": d["draft_id"]}).json()["draft"]
    assert d2["notes"][0] == "Now exactly 0.12345." and d2["alternatives"] == [] and d2["changes"][0]["why"] == "exact value"
    assert d2["notes"][1:] == ["The model checked its revision against the app's preview and kept it."]


def test_malformed_edit_is_a_400_not_a_500(files):
    c, _ = client(files)
    d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "place", "item_id": 3, "position": 1}]}).json()
    r = c.post("/api/draft/edit", json={"user_id": 5, "draft_id": d["draft_id"], "change_id": d["changes"][0]["id"], "values": {"op": "sort", "by": "ranker"}})
    assert r.status_code == 400 and "type cannot be edited" in r.json()["detail"]
    r = c.post("/api/draft/edit", json={"user_id": 5, "draft_id": d["draft_id"], "add": "not a list"})
    assert r.status_code == 400


def _answer(changes, message=""):
    return ({"status": "draft", "message": message, "changes": changes, "edits": [], "removes": [], "assumptions": [], "alternatives": [], "search": []},
            {"task": "propose", "provider": "mock", "model": "m", "cost_usd": 0.0})


@pytest.mark.parametrize("request_text,place", [("Create a video about repairing a torn jacket and put it first", 1),
                                                ("Make a short clip on pour-over coffee and slot it in at number 2", 2),
                                                ("Add a video about a street magician", None)])
def test_language_new_item_uses_add_item_and_the_same_path_as_manual(files, monkeypatch, request_text, place):
    c, app = client(files)
    ch = [{"op": "add_item", "item": {"title": request_text[:40], "description": request_text, "categories": ["Pets"], "tags": []}}]
    if place:
        ch.append({"op": "place", "item_id": "new:1", "position": place})
    monkeypatch.setattr(app.state.llm, "complete", lambda *a, **k: _answer(ch))
    saved = lambda: {k: v for k, v in c.get("/api/state?user_id=5").json().items() if k not in ("latest_draft", "pending_question", "language_running")}
    before = saved()
    d = c.post("/api/propose", json={"user_id": 5, "request": request_text}).json()["draft"]
    m = c.post("/api/draft", json={"user_id": 9, "changes": ch}).json()                 # the manual route, other user
    assert [x["op"] for x in d["changes"]] == [x["op"] for x in m["changes"]]
    assert saved() == before                              # Preview: nothing saved (the open-draft pointer aside)
    s = c.post("/api/apply", json={"user_id": 5, "draft_id": d["draft_id"]}).json()
    nid = d["changes"][0]["item"]["item_id"]
    pos = s["feed"]["ranked_ids"].index(nid) + 1
    assert (pos == place) if place else pos > 1
    assert any("places the new item" in n for n in d["notes"]) == bool(place)
    c.post("/api/undo", json={"user_id": 5})
    assert c.get("/api/state?user_id=5").json()["feed"] == before["feed"]


def test_a_generate_op_from_the_model_is_refused(files, monkeypatch):
    c, app = client(files)
    monkeypatch.setattr(app.state.llm, "complete", lambda *a, **k: _answer([{"op": "generate", "prompt": "a jacket"}]))
    r = c.post("/api/propose", json={"user_id": 5, "request": "make a jacket video"})
    assert r.status_code == 502 and "did not match the expected format" in r.json()["detail"]
    assert "generation" not in c.get("/api/status").json()


def test_language_add_plus_new_category_classifies_the_new_item(files, monkeypatch):
    c, app = client(files)
    real = app.state.llm.complete
    ans = [{"op": "add_item", "item": {"title": "A scam phone call explained", "description": "How the scam money trick works"}},
           {"op": "define", "label": "Scam", "definition": "videos about a scam"}]
    monkeypatch.setattr(app.state.llm, "complete", lambda task, system, payload, schema: _answer(ans) if task == "propose" else real(task, system, payload, schema))
    d = c.post("/api/propose", json={"user_id": 5, "request": "add a scam video and make a scam category"}).json()["draft"]
    nid = next(x for x in d["changes"] if x["op"] == "add_item")["item"]["item_id"]
    members = next(x for x in d["changes"] if x["op"] == "define")["members"]
    assert nid in [m["item_id"] for m in members] and 7 in [m["item_id"] for m in members]


def test_an_oversized_body_is_refused_before_the_app_reads_it(files):
    _, app = client(files)
    c = TestClient(A.BodyLimit(app, limit=1000))
    r = c.post("/api/draft", content=b'{"user_id": 5, "changes": [' + b'{"op": "sort", "by": "score"},' * 100 + b'{}]}', headers={"content-type": "application/json"})
    assert r.status_code == 413
    assert c.get("/api/day-one?user_id=4242").status_code == 404


# ---- first-time-user review (26 Nov)
def test_undo_names_the_step_it_expects_and_reports_what_it_undid(files):
    c, _ = client(files)
    for v in ("0.1", "0.2"):
        d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": v}]}).json()
        c.post("/api/apply", json={"user_id": 5, "draft_id": d["draft_id"]})
    s = c.get("/api/state?user_id=5").json()
    c.post("/api/reset", json={"user_id": 5, "expect": s["history_rev"]})
    rev = c.get("/api/state?user_id=5").json()["history_rev"]
    first = c.post("/api/undo", json={"user_id": 5, "expect": rev})          # tab A
    second = c.post("/api/undo", json={"user_id": 5, "expect": rev})         # tab B, same view
    assert first.status_code == 200 and first.json()["undone"] == "Reset" and second.status_code == 409
    assert len(c.get("/api/state?user_id=5").json()["changes"]) == 2


def test_choosing_another_reading_keeps_the_first_open_and_is_a_model_draft(files, monkeypatch):
    c, app = client(files)
    alt = {"summary": "only pets", "changes": [{"op": "only", "targets": [{"kind": "category", "value": "Pets"}]}]}
    ans = ({"status": "draft", "message": "", "changes": [{"op": "hide", "target": {"kind": "category", "value": "Pets"}}], "edits": [], "removes": [],
            "assumptions": [], "alternatives": [alt], "search": []}, {"task": "propose", "provider": "mock", "model": "m", "cost_usd": 0.0})
    monkeypatch.setattr(app.state.llm, "complete", lambda *a, **k: ans)
    d = c.post("/api/propose", json={"user_id": 5, "request": "pets thing"}).json()["draft"]
    forged = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.2"}],
                                          "alternative_of": d["draft_id"]})
    assert forged.status_code == 400                                         # no reading index: the client cannot invent one
    a = c.post("/api/draft", json={"user_id": 5, "alternative_of": d["draft_id"], "alternative_index": 0}).json()
    assert [x["op"] for x in a["changes"]] == ["only"]
    assert a["changes"][0]["source"] == "model" and a["request"] == "pets thing"
    assert c.get("/api/state?user_id=5").json()["latest_draft"] == a["draft_id"] and a["parent"] == d["draft_id"]
    # review A8: the first reading stays open (the page can go back to it); applying one makes the other stale
    assert c.post("/api/apply", json={"user_id": 5, "draft_id": d["draft_id"]}).status_code == 200
    assert c.post("/api/apply", json={"user_id": 5, "draft_id": a["draft_id"]}).status_code == 409


def test_the_models_question_is_kept_on_the_server_and_sent_with_the_answer(files, monkeypatch):
    c, app = client(files)
    seen = []
    def fake(task, system, payload, schema):
        seen.append(payload.get("earlier_turns"))
        st = "needs_input" if payload["request"] == "pets or not" else "draft"
        ch = [] if st == "needs_input" else [{"op": "hide", "target": {"kind": "category", "value": "Pets"}}]
        return ({"status": st, "message": "Which one?", "changes": ch, "edits": [], "removes": [], "assumptions": [],
                 "alternatives": [{"summary": "hide pets", "changes": [{"op": "hide", "target": {"kind": "category", "value": "Pets"}}]}], "search": []},
                {"task": task, "provider": "mock", "model": "m", "cost_usd": 0.0})
    monkeypatch.setattr(app.state.llm, "complete", fake)
    c.post("/api/propose", json={"user_id": 5, "request": "pets or not"})
    q = c.get("/api/state?user_id=5").json()["pending_question"]            # after a reload, from the server
    assert q["reply"] == "Which one?" and q["alternatives"][0]["summary"] == "hide pets"
    d = c.post("/api/propose", json={"user_id": 5, "request": "the second one", "answer": True}).json()["draft"]
    assert seen[1] == [{"request": "pets or not", "your_reply": "Which one?"}] and d is not None
    assert c.get("/api/state?user_id=5").json()["pending_question"] is None
    c.post("/api/propose", json={"user_id": 5, "request": "pets or not"})
    o = c.post("/api/draft", json={"user_id": 5, "from_question": True, "alternative_index": 0}).json()
    assert o["changes"][0]["source"] == "model" and c.get("/api/state?user_id=5").json()["pending_question"] is None


def test_search_finds_the_open_drafts_new_items_and_categories(files):
    c, _ = client(files)
    d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "add_item", "item": {"title": "Zebrafinch care"}},
                                                             {"op": "define", "label": "Birds at home", "definition": "pet birds", "members": []}]}).json()
    r = c.get(f"/api/search?user_id=5&q=zebrafinch&draft_id={d['draft_id']}").json()
    assert r["items"][0]["in_draft"] is True
    r = c.get(f"/api/search?user_id=5&q=birds&draft_id={d['draft_id']}").json()
    assert r["labels"][0]["value"] == "Birds at home" and r["labels"][0]["in_draft"] is True
    assert c.get("/api/search?user_id=5&q=zebrafinch").json()["items"] == []


# ---- second API pass (26 Nov)
def test_an_old_question_is_not_used_unless_answered_and_reset_clears_it(files, monkeypatch):
    c, app = client(files)
    seen = []
    def fake(task, system, payload, schema):
        seen.append(payload.get("earlier_turns"))
        return ({"status": "needs_input", "message": "Which?", "changes": [], "edits": [], "removes": [], "assumptions": [], "alternatives": [], "search": []},
                {"task": task, "provider": "mock", "model": "m", "cost_usd": 0.0})
    monkeypatch.setattr(app.state.llm, "complete", fake)
    c.post("/api/propose", json={"user_id": 5, "request": "a or b"})
    c.post("/api/propose", json={"user_id": 5, "request": "unrelated"})            # not an answer
    assert seen[1] is None
    c.post("/api/reset", json={"user_id": 5})
    assert c.get("/api/state?user_id=5").json()["pending_question"] is None


def test_a_language_draft_made_for_an_older_feed_is_stale(files, monkeypatch):
    c, app = client(files)
    def fake(task, system, payload, schema):       # another tab applies a change while the model is working
        d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "place", "item_id": 3, "position": 3}]}).json()
        c.post("/api/apply", json={"user_id": 5, "draft_id": d["draft_id"]})
        return _answer([{"op": "place", "item_id": 1, "position": 1}])
    monkeypatch.setattr(app.state.llm, "complete", fake)
    d = c.post("/api/propose", json={"user_id": 5, "request": "move #3 to #1"}).json()["draft"]
    assert d["stale"] is True


def test_rebase_keeps_the_open_draft_pointer_and_undoing_dials_keeps_drafts_valid(files):
    c, app = client(files)
    store = app.state.store
    d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "hide", "target": {"kind": "category", "value": "Pets"}}]}).json()
    store.user(5).latest_draft = d["draft_id"]
    o = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "sort", "by": "ranker"}]}).json()
    c.post("/api/apply", json={"user_id": 5, "draft_id": o["draft_id"]})
    nd = c.post("/api/draft/rebase", json={"user_id": 5, "draft_id": d["draft_id"]}).json()
    assert c.get("/api/state?user_id=5").json()["latest_draft"] == nd["draft_id"]
    c.post("/api/dials", json={"user_id": 5, "dials": {"like_weight": "0.5"}})
    c.post("/api/undo", json={"user_id": 5})
    assert c.post("/api/apply", json={"user_id": 5, "draft_id": nd["draft_id"]}).status_code == 200


def test_body_limit_counts_a_chunked_body(files):
    import asyncio
    reached = []

    async def stub(scope, receive, send):          # records the body the app would receive
        body = b""
        while True:
            m = await receive()
            body += m.get("body", b"")
            if not m.get("more_body"):
                break
        reached.append(len(body))
        await send({"type": "http.response.start", "status": 200, "headers": []})
    guard = A.BodyLimit(stub, limit=100)
    sent = []

    async def run(path, chunks):
        msgs = [{"type": "http.request", "body": b, "more_body": i < len(chunks) - 1} for i, b in enumerate(chunks)]
        async def receive():
            return msgs.pop(0)
        async def send(m):
            sent.append(m)
        await guard({"type": "http", "path": path, "method": "POST", "headers": []}, receive, send)
    sent.clear(); asyncio.run(run("/api/draft", [b"x" * 60, b"x" * 60]))       # 120 bytes, no Content-Length
    assert sent[0]["status"] == 413
    sent.clear(); asyncio.run(run("/api/draft", [b"x" * 40, b"x" * 40]))       # within the limit: reaches the app whole
    assert sent[0]["status"] == 200 and reached == [80]


def test_held_out_item_kept_by_an_exception_or_your_category_is_flagged(files):
    c, app = client(files)
    from feedctrl import results as R
    nxt = app.state.store.test_items[5]
    d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "only", "targets": [{"kind": "category", "value": "Pets"}], "except": [{"kind": "item", "value": nxt}]}]}).json()
    c.post("/api/apply", json={"user_id": 5, "draft_id": d["draft_id"]})
    assert R.live(app.state.store, 5)["applied"]["touches_held_out"]



# ---- UI pass 2 (26 Nov)
def test_a_new_item_can_name_a_new_category_of_the_same_draft_in_either_order(files):
    c, _ = client(files)
    d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "define", "label": "Rooftop", "definition": "roof gardens", "members": []}]}).json()
    d = c.post("/api/draft/edit", json={"user_id": 5, "draft_id": d["draft_id"], "add": [{"op": "add_item", "item": {"title": "Bees", "your_categories": ["Rooftop"]}}]}).json()
    nid = d["changes"][1]["item"]["item_id"]
    assert [m["item_id"] for m in d["changes"][0]["members"]] == [nid]
    bad = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "add_item", "item": {"title": "X", "your_categories": ["Nope"]}}]})
    assert bad.status_code == 400


def test_an_option_after_the_question_was_answered_is_refused(files):
    c, _ = client(files)
    r = c.post("/api/draft", json={"user_id": 5, "from_question": True, "alternative_index": 0})
    assert r.status_code == 409 and "already answered" in r.json()["detail"]


# ---- API pass 3 (26 Nov)
def test_removing_a_new_item_takes_it_out_of_the_drafts_categories(files):
    c, _ = client(files)
    d = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "define", "label": "Dang", "definition": "d", "members": [3]},
                                                             {"op": "add_item", "item": {"title": "Dangle", "your_categories": ["Dang"]}},
                                                             {"op": "place", "item_id": "new:1", "position": 1}]}).json()
    add = next(x for x in d["changes"] if x["op"] == "add_item")
    d = c.post("/api/draft/edit", json={"user_id": 5, "draft_id": d["draft_id"], "remove": add["id"]}).json()
    assert [m["item_id"] for m in d["changes"][0]["members"]] == [3] and [x["op"] for x in d["changes"]] == ["define"]
    s = c.post("/api/apply", json={"user_id": 5, "draft_id": d["draft_id"]}).json()
    assert [m["item_id"] for m in s["custom"]["Dang"]["members"]] == [3]


def test_a_new_category_chosen_from_the_models_options_gets_members(files, monkeypatch):
    c, app = client(files)
    real = app.state.llm.complete
    opt = {"summary": "a scam category, shown less", "changes": [{"op": "define", "label": "Scam", "definition": "videos about a scam"},
                                                                  {"op": "adjust", "target": {"kind": "custom", "value": "Scam"}, "value": "-0.3"}]}
    def fake(task, system, payload, schema):
        if task == "propose":
            return ({"status": "needs_input", "message": "Which?", "changes": [], "edits": [], "removes": [], "assumptions": [], "alternatives": [opt], "search": []},
                    {"task": task, "provider": "mock", "model": "m", "cost_usd": 0.0})
        return real(task, system, payload, schema)
    monkeypatch.setattr(app.state.llm, "complete", fake)
    c.post("/api/propose", json={"user_id": 5, "request": "scams?"})
    d = c.post("/api/draft", json={"user_id": 5, "from_question": True, "alternative_index": 0}).json()
    assert sorted(m["item_id"] for m in d["changes"][0]["members"]) == [7, 14, 21, 28]


def test_after_the_body_the_app_sees_the_real_connection_not_a_made_up_disconnect():
    import asyncio
    seen = []

    async def stub(scope, receive, send):
        seen.append(await receive())      # the body
        seen.append(await receive())      # what a streaming response waits for
        await send({"type": "http.response.start", "status": 200, "headers": []})

    async def run():
        msgs = [{"type": "http.request", "body": b"{}", "more_body": False}, {"type": "sentinel-from-server"}]
        async def receive():
            return msgs.pop(0)
        async def send(m):
            pass
        await A.BodyLimit(stub)({"type": "http", "path": "/", "method": "GET", "headers": []}, receive, send)
    asyncio.run(run())
    assert seen[0]["body"] == b"{}" and seen[1]["type"] == "sentinel-from-server"


def test_the_memory_rule_limits_corrections_to_related_subjects():
    from feedctrl.feed_llm import PROPOSE_PROMPT
    assert "same or a closely related subject" in PROPOSE_PROMPT and "unrelated subject" in PROPOSE_PROMPT



# ---- scope (27 Nov): new items are a title and a description only; no files
def test_files_and_media_are_not_supported(files, monkeypatch):
    c, app = client(files)
    calls = []
    monkeypatch.setattr(app.state.llm, "complete", lambda *a, **k: calls.append(1))
    for body in ({"user_id": 5, "changes": [{"op": "add_item", "item": {"title": "t", "media": {"url": "/media/x.png"}}}]},):
        assert c.post("/api/draft", json=body).status_code == 400
    assert c.post("/api/propose", json={"user_id": 5, "request": "add it", "media": {"url": "/media/x.png"}}).status_code == 400 and calls == []
    assert c.post("/api/media", files={"file": ("x.png", b"\x89PNG", "image/png")}).status_code in (404, 405)
    assert c.get("/media/0123456789abcdef.png").status_code == 404


def test_the_model_checks_its_plan_against_the_preview_and_may_revise_it(files, monkeypatch):
    c, app = client(files)
    seen = []
    first = [{"op": "hide", "target": {"kind": "category", "value": "Pets"}}]
    second = [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "-0.3"}]
    def fake(task, system, payload, schema):
        seen.append((task, payload.get("computed_result")))
        ch = first if task == "propose" else second
        return ({"status": "draft", "message": "softer" if task == "check" else "", "changes": ch, "edits": [], "removes": [],
                 "assumptions": [], "alternatives": [], "search": []}, {"task": task, "provider": "mock", "model": "m", "cost_usd": 0.0})
    monkeypatch.setattr(app.state.llm, "complete", fake)
    before = c.get("/api/state?user_id=5").json()["feed"]
    d = c.post("/api/propose", json={"user_id": 5, "request": "fewer pets"}).json()["draft"]
    assert [t for t, _ in seen] == ["propose", "check", "check"] and seen[1][1]["eligible_after"] < seen[1][1]["eligible_before"]
    assert seen[2][1]["matches_per_change"][0]["in_top10_after"] >= 0          # the revision is checked once more
    assert [x["text"] for x in d["changes"]] == ["Show less -0.30000: KuaiRec category 'Pets'"]
    assert any("revised" in n for n in d["notes"]) and c.get("/api/state?user_id=5").json()["feed"] == before


def test_the_prompt_covers_praise_missing_evidence_and_lasting_preferences():
    from feedctrl.feed_llm import PROPOSE_PROMPT, CHECK_PROMPT
    for phrase in ("Praise or liking", "never set remember for praise alone", "Missing key evidence", "Lasting or one-off",
                   "Look beyond the visible feed", "only when the new request is about its subject"):
        assert phrase in PROPOSE_PROMPT
    assert "Nothing has been applied" in CHECK_PROMPT


def test_a_rejected_plan_goes_back_to_the_model_once(files, monkeypatch):
    c, app = client(files)
    seen = []
    bad = [{"op": "place", "position": 3}]                                   # no item: the application rejects it
    good = [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.2"}]
    def fake(task, system, payload, schema):
        seen.append((task, payload.get("application_error")))
        ch = bad if len(seen) == 1 else good
        return ({"status": "draft", "message": "", "changes": ch, "edits": [], "removes": [], "assumptions": [],
                 "alternatives": [], "search": []}, {"task": task, "provider": "mock", "model": "m", "cost_usd": 0.0})
    monkeypatch.setattr(app.state.llm, "complete", fake)
    d = c.post("/api/propose", json={"user_id": 5, "request": "more pets"}).json()["draft"]
    assert [t for t, _ in seen][:3] == ["propose", "propose", "check"] and seen[1][1] and "Pets" in d["changes"][0]["text"]


def test_the_check_message_and_assumptions_describe_the_final_plan(files, monkeypatch):
    c, app = client(files)
    def fake(task, system, payload, schema):
        ch = [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.5" if task == "propose" else "0.2"}]
        msg, ass = ("first guess", ["+0.5 for pets"]) if task == "propose" else ("This draft would add a few pets; nothing changes until you apply it.", ["+0.2 for pets"])
        return ({"status": "draft", "message": msg, "changes": ch, "edits": [], "removes": [], "assumptions": ass,
                 "alternatives": [], "search": []}, {"task": task, "provider": "mock", "model": "m", "cost_usd": 0.0})
    monkeypatch.setattr(app.state.llm, "complete", fake)
    r = c.post("/api/propose", json={"user_id": 5, "request": "a few more pets"}).json()
    assert r["message"].startswith("This draft would") and r["draft"]["assumptions"] == ["+0.2 for pets"]
    assert "Pets" in r["draft"]["changes"][0]["text"] and "0.20000" in r["draft"]["changes"][0]["text"]
    from feedctrl.feed_llm import CHECK_PROMPT
    assert "Do not add rules the person did not ask for" in CHECK_PROMPT and "nothing changes until you apply it" in CHECK_PROMPT
    assert "You cannot search" in CHECK_PROMPT and "nothing in the catalogue matches" in CHECK_PROMPT


def test_the_check_sees_off_screen_items_and_can_ask_instead(files, monkeypatch):
    c, app = client(files)
    top = c.get("/api/state?user_id=5").json()["feed"]["ranked_ids"]
    off = next(i for i in c.get("/api/state?user_id=5").json()["feed"]["ranked_ids"][10:] if i not in top[:10]) if len(top) > 10 else None
    seen = []
    def fake(task, system, payload, schema):
        seen.append(payload.get("computed_result"))
        if task == "propose":
            return ({"status": "draft", "message": "", "changes": [{"op": "item", "item_id": off, "direction": "down"}], "edits": [],
                     "removes": [], "assumptions": [], "alternatives": [], "search": []}, {"task": task, "provider": "mock", "model": "m", "cost_usd": 0.0})
        return ({"status": "needs_input", "message": "Which one: #3 or #8?", "changes": [], "edits": [], "removes": [],
                 "assumptions": [], "alternatives": [], "search": []}, {"task": task, "provider": "mock", "model": "m", "cost_usd": 0.0})
    monkeypatch.setattr(app.state.llm, "complete", fake)
    r = c.post("/api/propose", json={"user_id": 5, "request": "less of that one with the kid"}).json()
    assert seen[1]["item_changes_off_screen"] == [off] and len(seen[1]["rank_moves"]) == 10
    assert r["draft"] is None and r["status"] == "needs_input" and c.get("/api/state?user_id=5").json()["pending_question"]


def test_full_feed_route_matches_the_top_ten_and_reaches_every_item(files):
    c, _ = client(files)
    s = c.get("/api/state?user_id=5").json()
    p = c.get("/api/ranking?user_id=5&limit=500").json()
    assert p["eligible"] == s["feed"]["eligible"] == len(p["items"])
    assert [i["item_id"] for i in p["items"]] == s["feed"]["ranked_ids"]
    assert [i["item_id"] for i in p["items"][:10]] == [i["item_id"] for i in s["feed"]["items"]]
    assert c.get("/api/ranking?user_id=5&side=sideways").status_code == 400
    assert c.get("/api/ranking?user_id=4242").status_code == 404


def test_a_check_that_removes_every_change_returns_no_draft(files, monkeypatch):
    # Live stress L06: "more ice hockey in Antarctica" - the check said it removed both changes, but the draft kept a
    # 0-member category and its boost. An emptied plan is now no draft, and the message is shown as it is.
    c, app = client(files)
    plan = [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.3"}]
    def fake(task, system, payload, schema):
        return ({"status": "draft", "message": "Nothing in the catalogue matches; nothing changes." if task == "check" else "",
                 "changes": plan if task == "propose" else [], "edits": [], "removes": [], "assumptions": [],
                 "alternatives": [], "search": []}, {"task": task, "provider": "mock", "model": "m", "cost_usd": 0.0})
    monkeypatch.setattr(app.state.llm, "complete", fake)
    before = c.get("/api/state?user_id=5").json()
    r = c.post("/api/propose", json={"user_id": 5, "request": "more ice hockey in Antarctica"}).json()
    assert r["draft"] is None and r["status"] == "no_change" and "Nothing in the catalogue matches" in r["message"]
    after = c.get("/api/state?user_id=5").json()
    assert after["feed"] == before["feed"] and after["latest_draft"] is None
    # the plan the check emptied acts on real items (Pets), so it is offered as a choice, not applied or drafted
    assert [a["summary"] for a in r["alternatives"]][-1].startswith("The plan the model checked")
    o = c.post("/api/draft", json={"user_id": 5, "from_question": True, "alternative_index": len(r["alternatives"]) - 1}).json()
    assert [x["text"] for x in o["changes"]] == ["Show more +0.30000: KuaiRec category 'Pets'"]


def test_the_check_prompt_says_an_emptied_plan_is_not_a_draft():
    from feedctrl.feed_llm import CHECK_PROMPT
    assert "If you remove every change, there is no draft" in CHECK_PROMPT


def test_the_check_message_is_not_used_when_its_revision_is_rejected(files, monkeypatch):
    # Review D1: the check's message described a revision the application rejected; the earlier plan was kept.
    c, app = client(files)
    good = [{"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.2"}]
    bad = [{"op": "adjust", "target": {"kind": "item", "value": 3}, "value": "-0.3"}]          # a label is required
    def fake(task, system, payload, schema):
        ch, msg = (good, "This draft would show more pets.") if task == "propose" else (bad, "Item 3 would move down 0.3.")
        return ({"status": "draft", "message": msg, "changes": ch, "edits": [], "removes": [], "assumptions": [msg],
                 "alternatives": [], "search": []}, {"task": task, "provider": "mock", "model": "m", "cost_usd": 0.0})
    monkeypatch.setattr(app.state.llm, "complete", fake)
    r = c.post("/api/propose", json={"user_id": 5, "request": "more pets"}).json()
    assert [x["text"] for x in r["draft"]["changes"]] == ["Show more +0.20000: KuaiRec category 'Pets'"]
    assert r["message"] == "This draft would show more pets." and r["draft"]["assumptions"] == ["This draft would show more pets."]
    assert any("revision was rejected" in n for n in r["draft"]["notes"])


def test_readings_offered_without_a_draft_are_kept_for_the_page(files, monkeypatch):
    # Review D3: a no-draft reply offered an alternative that the page could not show.
    c, app = client(files)
    alt = {"summary": "Also hide the cat tag", "changes": [{"op": "hide", "target": {"kind": "category", "value": "Pets"}}]}
    def fake(task, system, payload, schema):
        return ({"status": "draft", "message": "Already hidden; the option below also hides the tag.", "changes": [], "edits": [],
                 "removes": [], "assumptions": [], "alternatives": [alt], "search": []}, {"task": task, "provider": "mock", "model": "m", "cost_usd": 0.0})
    monkeypatch.setattr(app.state.llm, "complete", fake)
    r = c.post("/api/propose", json={"user_id": 5, "request": "hide pets"}).json()
    assert r["draft"] is None
    pq = c.get("/api/state?user_id=5").json()["pending_question"]
    assert pq and pq["alternatives"][0]["summary"] == "Also hide the cat tag" and pq["status"] != "needs_input"
    d = c.post("/api/draft", json={"user_id": 5, "from_question": True, "alternative_index": 0}).json()
    assert [x["text"] for x in d["changes"]] == ["Hide: KuaiRec category 'Pets'"]


def test_the_prompts_keep_a_new_item_free_of_unrequested_categories():
    # Stress L09 and comparison T12: the model gave a new item a category and tags nobody asked for.
    from feedctrl.feed_llm import PROPOSE_PROMPT, CHECK_PROMPT
    assert "Leave categories and tags empty unless the person names them" in PROPOSE_PROMPT
    assert "A new item (add_item) has categories or tags only if the person named or asked for them" in CHECK_PROMPT


def _two_change_draft(c, app, monkeypatch):
    d = c.post("/api/propose", json={"user_id": 5, "request": "more pets"}).json()["draft"]
    d = c.post("/api/draft/edit", json={"user_id": 5, "draft_id": d["draft_id"], "add": [
        {"op": "adjust", "target": {"kind": "category", "value": "Health"}, "value": "0.25"}]}).json()
    return d, d["changes"][0]["id"], d["changes"][1]["id"]


def _revise_with(monkeypatch, app, answer):
    monkeypatch.setattr(app.state.llm, "complete", lambda task, system, payload, schema: (
        answer, {"task": task, "provider": "mock", "model": "m", "cost_usd": 0.0, "latency_s": 0}))


@pytest.mark.parametrize("bad", [{"target": {"kind": "category", "value": "No such category"}}, {"value": "7"}])
def test_failed_revision_leaves_the_whole_draft_unchanged(files, monkeypatch, bad):
    """Dot's fault test: the second of two edits fails. Before the fix the first edit survived (Pets +0.25 -> +0.75)."""
    c, app = client(files)
    # an applied change and a saved preference, so a failed revision can be checked against both
    other = c.post("/api/draft", json={"user_id": 5, "changes": [{"op": "hide", "target": {"kind": "category", "value": "Social incident"}, "remember": True}]}).json()
    assert c.post("/api/apply", json={"user_id": 5, "draft_id": other["draft_id"]}).status_code == 200
    assert c.get("/api/state?user_id=5").json()["memory"]
    d, pets, health = _two_change_draft(c, app, monkeypatch)
    state0 = c.get("/api/state?user_id=5").json()
    prev0 = c.get(f"/api/draft?user_id=5&draft_id={d['draft_id']}").json()
    _revise_with(monkeypatch, app, {"status": "draft", "message": "stronger pets, softer health", "changes": [],
                               "edits": [{"change_id": pets, "set": {"value": "0.75000"}}, {"change_id": health, "set": bad}],
                               "removes": [], "assumptions": ["x"], "alternatives": [], "search": []})
    r = c.post("/api/propose", json={"user_id": 5, "request": "more pets, and change health", "draft_id": d["draft_id"]})
    assert r.status_code >= 400, r.json()
    prev1 = c.get(f"/api/draft?user_id=5&draft_id={d['draft_id']}").json()
    assert [x["text"] for x in prev1["changes"]] == ["Show more +0.25000: KuaiRec category 'Pets'", "Show more +0.25000: KuaiRec category 'Health'"]
    assert prev1["changes"] == prev0["changes"] and prev1["after"] == prev0["after"] and prev1["before"] == prev0["before"]
    assert prev1.get("notes") == prev0.get("notes") and prev1.get("assumptions") == prev0.get("assumptions")
    state1 = c.get("/api/state?user_id=5").json()
    for k in ("feed", "changes", "memory", "custom", "added", "history_rev"):
        assert state1[k] == state0[k], k
    # the unchanged draft still applies exactly as previewed
    a = c.post("/api/apply", json={"user_id": 5, "draft_id": d["draft_id"]}).json()
    assert a["feed"]["ranked_ids"][:10] == [i["item_id"] for i in prev0["after"]["items"]]


def test_successful_multi_edit_revision_applies_every_part(files, monkeypatch):
    c, app = client(files)
    d, pets, health = _two_change_draft(c, app, monkeypatch)
    _revise_with(monkeypatch, app, {"status": "draft", "message": "all three", "changes": [{"op": "hide", "target": {"kind": "category", "value": "Social incident"}}],
                               "edits": [{"change_id": pets, "set": {"value": "0.75000"}}, {"change_id": health, "set": {"value": "-0.10000"}}],
                               "removes": [], "assumptions": [], "alternatives": [], "search": []})
    r = c.post("/api/propose", json={"user_id": 5, "request": "more pets, less health, no incidents", "draft_id": d["draft_id"]})
    assert r.status_code == 200, r.json()
    d2 = r.json()["draft"]
    assert d2["draft_id"] == d["draft_id"]
    assert [x["text"] for x in d2["changes"]] == ["Show more +0.75000: KuaiRec category 'Pets'", "Show less -0.10000: KuaiRec category 'Health'",
                                                  "Hide: KuaiRec category 'Social incident'"]
    # then a revision that edits one and removes another
    _revise_with(monkeypatch, app, {"status": "draft", "message": "", "changes": [], "edits": [{"change_id": pets, "set": {"value": "0.50000"}}],
                               "removes": [health], "assumptions": [], "alternatives": [], "search": []})
    d3 = c.post("/api/propose", json={"user_id": 5, "request": "pets a bit less, drop health", "draft_id": d["draft_id"]}).json()["draft"]
    assert [x["text"] for x in d3["changes"]] == ["Show more +0.50000: KuaiRec category 'Pets'", "Hide: KuaiRec category 'Social incident'"]
    a = c.post("/api/apply", json={"user_id": 5, "draft_id": d["draft_id"]}).json()
    assert a["feed"]["ranked_ids"][:10] == [i["item_id"] for i in d3["after"]["items"]]


@pytest.mark.parametrize("second", [{"change_id": "nope", "set": {"value": "0.1"}}, {"set": {"value": "0.1"}}])
def test_revision_naming_an_unknown_change_leaves_the_draft_unchanged(files, monkeypatch, second):
    c, app = client(files)
    d, pets, health = _two_change_draft(c, app, monkeypatch)
    _revise_with(monkeypatch, app, {"status": "draft", "message": "m", "changes": [{"op": "hide", "target": {"kind": "category", "value": "Social incident"}}],
                               "edits": [{"change_id": pets, "set": {"value": "0.75000"}}, second],
                               "removes": [health], "assumptions": [], "alternatives": [], "search": []})
    r = c.post("/api/propose", json={"user_id": 5, "request": "change it", "draft_id": d["draft_id"]})
    assert r.status_code >= 400       # an unknown id: refused by the store (4xx); no id: the reply is malformed (502)
    assert r.status_code == 502 or "left as it was" in r.json()["detail"]
    after = c.get(f"/api/draft?user_id=5&draft_id={d['draft_id']}").json()
    assert after["changes"] == d["changes"] and after["after"] == d["after"]


@pytest.mark.parametrize("provider,env_name,model,host", [
    ("openai", "OPENAI_API_KEY", "gpt-5-mini", "api.openai.com"),
    ("anthropic", "ANTHROPIC_API_KEY", "claude-opus-5-5", "api.anthropic.com"),
])
def test_api_key_review_route_without_cli(files, monkeypatch, provider, env_name, model, host):
    import httpx
    from feedctrl.feed_llm import mock_answer

    key = "synthetic-review-test-key"
    monkeypatch.setenv(env_name, key)
    calls = []

    def respond(req):
        request = json.loads(req.content)
        assert req.url.host == host and request["model"] == model
        assert (req.headers.get("x-api-key") if provider == "anthropic"
                else req.headers.get("authorization")) == (key if provider == "anthropic" else "Bearer " + key)
        calls.append(req.url.path)
        payload = json.loads(request["messages"][-1]["content"])
        schema = (request["output_config"]["format"]["schema"] if provider == "anthropic"
                  else request["response_format"]["json_schema"]["schema"])
        keys = schema.get("properties", {})
        answer = mock_answer("check" if "your_plan" in payload else "propose", payload)
        if schema.get("additionalProperties") is False:
            answer = {k: v for k, v in answer.items() if k in keys}
        if provider == "openai":
            from jsonschema import Draft202012Validator
            from test_openai_structured_outputs import model_wire_value, require_every_property
            require_every_property(schema)
            answer = model_wire_value(answer, schema)
            Draft202012Validator(schema).validate(answer)
        reply = json.dumps(answer)
        if provider == "openai":
            return httpx.Response(200, json={"id": "test", "created": 0, "model": model, "object": "chat.completion",
                                            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": reply}}],
                                            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}})
        events = [
            {"type": "message_start", "message": {"id": "test", "type": "message", "role": "assistant", "model": model, "content": [],
                                                  "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 0}}},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": reply}},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 1}},
            {"type": "message_stop"},
        ]
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              text="".join("event: " + e["type"] + "\ndata: " + json.dumps(e) + "\n\n" for e in events))

    sdk = pytest.importorskip(provider)
    constructor = "OpenAI" if provider == "openai" else "Anthropic"
    actual = getattr(sdk, constructor)
    with httpx.Client(transport=httpx.MockTransport(respond)) as transport:
        monkeypatch.setattr(sdk, constructor, lambda **opts: actual(http_client=transport, **opts))
        c, _ = client(files, provider=provider, model=model, effort="medium", max_calls=8)
        status = c.get("/api/status")
        assert status.json()["provider"]["provider"] == provider and key not in status.text
        before = c.get("/api/state?user_id=5").json()["version"]
        response = c.post("/api/propose", json={"user_id": 5, "request": "more pets"})
        assert response.status_code == 200, response.text
        draft = response.json()["draft"]
        assert draft["changes"][0]["source"] == "model"
        assert c.get("/api/state?user_id=5").json()["version"] == before
        applied = c.post("/api/apply", json={"user_id": 5, "draft_id": draft["draft_id"]})
        assert applied.status_code == 200, applied.text
        assert 1 <= len(calls) <= 8 and all(key not in r.text for r in (response, applied))

def test_results_matches_language_only_new_item_preview_and_apply(files, monkeypatch):
    c, app = client(files)
    monkeypatch.setattr(app.state.llm, "complete", lambda *_a, **_kw: _answer([
        {"op": "add_item", "item": {"title": "Preview-only bird"}},
        {"op": "place", "item_id": "new:1", "position": 1},
    ]))
    d = c.post("/api/propose", json={"user_id": 5, "request": "Create a new item titled Preview-only bird and place it first", "self_correct": False}).json()["draft"]
    draft_query = {"user_id": 5, "draft_id": d["draft_id"], "draft_rev": d["rev"]}
    res = c.get("/api/results", params=draft_query).json()
    assert "frozen_e1" not in res and "benchmark" not in res
    assert res["comparison"]["outcomes_met"] == {"L": 12, "M": 12}
    live = res["live"]
    assert live["applied"]["ranking_top"] == [i["item_id"] for i in d["before"]["items"]]
    assert live["preview"]["ranking_top"] == [i["item_id"] for i in d["after"]["items"]]
    new_id = live["preview"]["ranking_top"][0]
    assert live["preview"]["demo_items_in_top"] == 1
    assert live["preview_movements"][0] == {"item_id": new_id, "rank_now": 1, "rank_before": None}
    assert any(row["value"] == .1 for row in live["preview"]["labels"] if row["target"] == f"item {new_id}")
    other = c.get("/api/results", params={**draft_query, "user_id": 9}).json()["live"]
    assert other["preview"] is None
    a = c.post("/api/apply", json={"user_id": 5, "draft_id": d["draft_id"]})
    assert a.status_code == 200
    after = c.get("/api/results", params=draft_query).json()["live"]
    assert after["preview"] is None and after["applied"]["ranking_top"][0] == new_id
    assert c.post("/api/undo", json={"user_id": 5}).status_code == 200
    assert c.get("/api/results?user_id=5").json()["live"]["applied"]["ranking_top"] == live["applied"]["ranking_top"]


def test_results_draft_revision_revoke_stale_and_discard(files):
    c, _ = client(files, provider="none")
    items = lambda v: [i["item_id"] for i in v["items"]]
    initial = c.get("/api/state?user_id=5").json()["feed"]["ranked_ids"]
    moved = initial[-1]
    def draft(changes):
        return c.post("/api/draft", json={"user_id": 5, "changes": changes}).json()
    def results(d, revision=None):
        return c.get("/api/results", params={"user_id": 5, "draft_id": d["draft_id"], "draft_rev": d["rev"] if revision is None else revision}).json()["live"]
    pin = draft([{"op": "place", "item_id": moved, "position": 1}])
    applied = c.post("/api/apply", json={"user_id": 5, "draft_id": pin["draft_id"]}).json()
    d = draft([{"op": "revoke", "change_id": applied["changes"][0]["id"]}])
    assert results(d)["preview"]["ranking_top"] == items(d["after"])
    assert results(d)["applied"]["ranking_top"][0] == moved
    assert results(d, d["rev"] + 1)["preview"] is None
    assert c.post("/api/draft/discard", json={"user_id": 5, "draft_id": d["draft_id"]}).status_code == 200
    assert results(d)["preview"] is None
    pending = draft([{"op": "place", "item_id": initial[-2], "position": 20}])
    assert any(m["item_id"] == initial[-2] and m["rank_now"] == 20 for m in results(pending)["preview_movements"])
    prior = pending
    pending = c.post("/api/draft/edit", json={"user_id": 5, "draft_id": prior["draft_id"],
        "change_id": prior["changes"][0]["id"], "values": {"position": 15}}).json()
    assert pending["draft_id"] == prior["draft_id"] and pending["rev"] != prior["rev"]
    assert results(prior)["preview_state"] == "stale" and results(prior)["preview"] is None
    assert any(m["item_id"] == initial[-2] and m["rank_now"] == 15 for m in results(pending)["preview_movements"])
    another = draft([{"op": "place", "item_id": initial[-3], "position": 1}])
    assert c.post("/api/apply", json={"user_id": 5, "draft_id": another["draft_id"]}).status_code == 200
    live = results(pending)
    assert live["preview"] is None and live["preview_state"] == "stale"
