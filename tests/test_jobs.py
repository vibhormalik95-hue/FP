"""Background language requests: progress, cancel, no app time limit or call cap, failures named, no resend on reload."""
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from feedctrl import app as A
from feedctrl import fake_provider_api as FAKE
from feedctrl.claude_terminal import ClaudeTerminal, TerminalError
from feedctrl.llm_providers import Cancelled, ClaudeCLIProvider
from tests.test_app_api import client, files  # noqa: F401

FAKE_CLI = [sys.executable, str(Path(__file__).resolve().parent / "fixtures" / "fake_claude_cli.py")]


def wait(c, user, job_id, until=60):
    t0 = time.time()
    while time.time() - t0 < until:
        v = c.get(f"/api/job?user_id={user}&job_id={job_id}").json()
        if v["status"] != "running":
            return v
        time.sleep(0.1)
    raise AssertionError("job did not end")


def start(c, user, request, **extra):
    route = c.get("/api/status").json()["provider"]["route"]
    r = c.post("/api/propose", json={"user_id": user, "request": request, "route": route, "background": True, **extra})
    assert r.status_code == 202, r.text
    return r.json()["job"]


def test_a_background_request_reports_progress_and_its_reply(files):  # noqa: F811
    c, app = client(files)
    app.state.llm.delay_s = 0.3
    j = start(c, 5, "more pets")
    assert j["status"] == "running" and j["request"] == "more pets" and "result" not in j
    st = c.get("/api/state?user_id=5").json()
    assert st["language_running"] and st["job"]["job_id"] == j["job_id"]          # a reload finds the same job
    dup = c.post("/api/propose", json={"user_id": 5, "request": "more pets", "background": True})
    assert dup.status_code == 409                                                  # a second submit sends nothing
    v = wait(c, 5, j["job_id"])
    assert v["status"] == "done" and v["result"]["draft"]["changes"][0]["source"] == "model"
    assert v["calls_done"] == v["calls_started"] >= 2 and v["calls_running"] == 0
    st = c.get("/api/state?user_id=5").json()
    assert not st["language_running"] and st["latest_draft"] == v["result"]["draft"]["draft_id"]
    n = len(c.get("/api/calls?all=1").json()["calls"])
    for _ in range(3):                                                             # reloads only read
        c.get("/api/state?user_id=5"), c.get(f"/api/job?user_id=5&job_id={j['job_id']}")
    assert len(c.get("/api/calls?all=1").json()["calls"]) == n


def test_cancel_stops_the_request_and_keeps_nothing(files):  # noqa: F811
    c, app = client(files)
    before = c.get("/api/state?user_id=5").json()
    app.state.llm.delay_s = 2.0
    j = start(c, 5, "more pets")
    time.sleep(0.3)
    r = c.post("/api/job/cancel", json={"user_id": 5, "job_id": j["job_id"]})
    assert r.status_code == 200 and r.json()["cancel_requested"]
    v = wait(c, 5, j["job_id"])
    assert v["status"] == "cancelled" and "Nothing was changed" in v["error"]
    assert "could not be stopped" in (v["cancel_note"] or "")            # the mock call cannot be interrupted: said so
    after = c.get("/api/state?user_id=5").json()
    assert after["latest_draft"] == before["latest_draft"] and after["version"] == before["version"]
    assert not after["language_running"]
    app.state.llm.delay_s = 0
    assert wait(c, 5, start(c, 5, "more pets")["job_id"])["status"] == "done"     # the user can draft again


def test_other_users_and_wrong_users_are_kept_apart(files):  # noqa: F811
    c, app = client(files)
    app.state.llm.delay_s = 0.5
    j = start(c, 5, "more pets")
    assert c.get(f"/api/job?user_id=9&job_id={j['job_id']}").status_code == 404
    assert c.post("/api/job/cancel", json={"user_id": 9, "job_id": j["job_id"]}).status_code == 404
    assert c.get("/api/state?user_id=9").json()["job"] is None
    assert wait(c, 5, j["job_id"])["status"] == "done"
    assert c.get("/api/job?user_id=5&job_id=unknown").status_code == 404


def test_a_failed_call_is_a_failed_job_with_words(files, monkeypatch):  # noqa: F811
    from feedctrl.llm_providers import ProviderError
    c, app = client(files)

    def boom(*a, **k):
        raise ProviderError("The Claude CLI window closed without an answer (the process was killed or the tmux "
                            "session ended). Nothing was changed.")
    monkeypatch.setattr(app.state.llm, "complete", boom)
    v = wait(c, 5, start(c, 5, "more pets")["job_id"])
    assert v["status"] == "failed" and v["http_status"] == 502 and "window closed" in v["error"]
    assert c.get("/api/state?user_id=5").json()["last_language_error"]


def test_stale_route_and_empty_requests_are_refused_before_any_job(files):  # noqa: F811
    c, _ = client(files)
    r = c.post("/api/propose", json={"user_id": 5, "request": "more pets", "route": "0:old", "background": True})
    assert r.status_code == 409
    assert c.post("/api/propose", json={"user_id": 5, "request": "  ", "background": True}).status_code == 400
    assert c.get("/api/state?user_id=5").json()["job"] is None


def test_no_route_on_the_page_has_a_call_cap_or_time_limit(files):  # noqa: F811
    c = TestClient(A.create_app(data_path=files / "p.json", english_path=files / "en.json", provider="claude-cli",
                                model="claude-opus-5-5", use_model=False, replay_path=files / "none.json",
                                provider_http_client=FAKE.http_client, claude_executable=FAKE_CLI))
    p = c.get("/api/status").json()
    assert p["provider"]["max_calls"] is None and p["provider"]["call_timeout_s"] is None
    assert p["model_setup"]["max_calls_per_key"] is None
    assert c.app.state.llm.timeout is None
    for kind, key in (("openai", "sk-test-valid-0123456789abcdef"), ("anthropic", "sk-ant-test-valid-0123456789abcdef")):
        r = c.post("/api/model-setup", json={"provider": kind, "api_key": key, "effort": "medium"})
        assert r.status_code == 200, r.text
        assert r.json()["provider"]["max_calls"] is None
        prov = c.app.state.active["llm"]
        assert prov.sdk_max_retries == 0 and prov._client.timeout.read is None        # no read cut-off; no retry
        assert prov._client.timeout.connect == 30
    for _ in range(35):                                   # more than the old 30-call cap of a page key
        assert c.post("/api/propose", json={"user_id": 5, "request": "more pets"}).status_code == 200


def test_cli_failures_are_named(files, tmp_path):  # noqa: F811
    prov = ClaudeCLIProvider(model="claude-opus-5-5", effort="medium", executable=FAKE_CLI)
    from feedctrl.llm_providers import ProviderError
    with pytest.raises(ProviderError, match="exit 139"):
        prov.complete("propose", "s", {"request": "[[fake-crash]]"}, {"type": "object"})
    with pytest.raises(ProviderError, match="context window"):
        prov.complete("propose", "s", {"request": "[[fake-context]]"}, {"type": "object"})
    ev = threading.Event()
    threading.Timer(0.5, ev.set).start()
    t0 = time.time()
    with pytest.raises(Cancelled):
        prov.complete("propose", "s", {"request": "[[fake-delay:30]]"}, {"type": "object"}, cancel=ev)
    assert time.time() - t0 < 10


def tmux_or_skip():
    term = ClaudeTerminal()
    st = term.status(check_auth=False)
    if not st["exists"]:
        pytest.skip(f"dedicated tmux session not available here: {st['blocker']}")
    return term


def test_tmux_cancel_closes_the_window(tmp_path, monkeypatch):
    term = tmux_or_skip()
    import feedctrl.claude_terminal as CT
    monkeypatch.setattr(CT.secrets, "token_hex", lambda n: "cancel" + str(int(time.time())))
    ev = threading.Event()
    threading.Timer(3, ev.set).start()
    t0 = time.time()
    with pytest.raises(Cancelled):
        term.run([*FAKE_CLI, "-p"], '{"request": "[[fake-delay:60]]"}', tmp_path, cancel=ev)
    assert time.time() - t0 < 20
    time.sleep(1)
    rc, rows, _ = term._tmux("list-windows", "-t", f"={term.session}", "-F", "#{window_name}")
    assert not [w for w in rows.split() if w.startswith("fc-cancel")]          # this call's window is closed


def test_tmux_window_killed_from_outside_is_reported(tmp_path):
    term = tmux_or_skip()
    box = {}

    def go():
        try:
            box["out"] = term.run([*FAKE_CLI, "-p"], '{"request": "[[fake-delay:60]]"}', tmp_path, liveness_s=1)
        except Exception as exc:        # noqa: BLE001
            box["exc"] = exc
    th = threading.Thread(target=go)
    th.start()
    for _ in range(40):
        time.sleep(0.5)
        rc, rows, _ = term._tmux("list-windows", "-t", f"={term.session}", "-F", "#{window_name}")
        names = [n for n in rows.split() if n.startswith("fc-")]
        if names:
            break
    assert names, "the call's window did not appear"
    term._tmux("kill-window", "-t", f"={term.session}:{names[-1]}")
    th.join(30)
    assert isinstance(box.get("exc"), TerminalError) and "closed without an answer" in str(box["exc"])


def test_tmux_call_longer_than_old_limits_completes(tmp_path):
    """A call that runs past the old 240 s CLI default would need minutes; this one runs 8 s with liveness checks every
    second to show the wait has no cut-off of its own (the 20-minute run is in tests/browser/long-job.cjs)."""
    term = tmux_or_skip()
    t0 = time.time()
    code, out, err = term.run([*FAKE_CLI, "-p", "--json-schema", '{"type":"object"}'], '{"request": "[[fake-delay:8]] more pets", "labels": []}',
                              tmp_path, liveness_s=1)
    assert code == 0 and '"is_error": false' in out and time.time() - t0 >= 8


def test_a_bulk_ordered_list_says_what_it_does_not_cover():
    from feedctrl import feed_llm as L

    class Store:
        def user(self, u):
            return u

        def items_for(self, u):
            return {i: {} for i in range(3000)}
    ids = list(range(2500, 0, -1))
    request = "Put these in exactly this order: " + ", ".join(map(str, ids)) + "."   # the last id before a full stop counts
    placed = [{"op": "place", "item_id": i, "position": n} for n, i in enumerate(ids[:100], 1)]
    note = L.item_coverage(Store(), 5, request, placed)
    assert "names 2,500 catalogue item ids" in note and "acts on 100" in note
    assert "ranks 1-100 in the order your request lists them" in note and "Not acted on: 2,400" in note
    swapped = [dict(placed[0], position=2), dict(placed[1], position=1)] + placed[2:]
    assert "NOT in the order" in L.item_coverage(Store(), 5, request, swapped)
    assert L.item_coverage(Store(), 5, "more pets and put item 12 at #3", placed) is None


def test_a_request_counts_only_its_own_calls_when_users_run_together(files):  # noqa: F811
    c, app = client(files)
    app.state.llm.delay_s = 0.4
    j5, j9 = start(c, 5, "more pets"), start(c, 9, "more pets")
    v5, v9 = wait(c, 5, j5["job_id"]), wait(c, 9, j9["job_id"])
    for v in (v5, v9):
        assert v["status"] == "done"
        assert v["result"]["calls_this_request"] == v["calls_started"] == len(v["result"]["calls"])
