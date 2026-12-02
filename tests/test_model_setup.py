"""The Model setup box: a person's own OpenAI or Anthropic key, through the real SDKs to a fake API (no network).

Each key goes only to its own provider; a wrong-provider key is refused before any request; rejected keys, used-up
quota and timeouts give actionable words; the key never appears in a response, the call ledger or the request log.
"""
import json

import pytest
from fastapi.testclient import TestClient

from feedctrl import app as A
from feedctrl import fake_provider_api as FAKE
from tests.test_app_api import files  # noqa: F401  (the small fixture catalogue)

VALID = {"openai": "sk-test-valid-0123456789abcdef", "anthropic": "sk-ant-test-valid-0123456789abcdef"}
BAD = {"openai": "sk-test-wrong-0123456789abcdef", "anthropic": "sk-ant-test-wrong-0123456789abcdef"}
QUOTA = {"openai": "sk-test-quota-0123456789abcdef", "anthropic": "sk-ant-test-quota-0123456789abcdef"}
SLOW = {"openai": "sk-test-slow-0123456789abcdef", "anthropic": "sk-ant-test-slow-0123456789abcdef"}
HOST = {"openai": "api.openai.com", "anthropic": "api.anthropic.com"}


@pytest.fixture()
def setup(files, tmp_path, monkeypatch):  # noqa: F811
    log = tmp_path / "requests.jsonl"
    monkeypatch.setenv("FEEDCTRL_REQUEST_LOG", str(log))
    FAKE.SEEN.clear()
    app = A.create_app(data_path=files / "p.json", english_path=files / "en.json", provider="none", use_model=False,
                       replay_path=files / "none.json", call_timeout=5, provider_http_client=FAKE.http_client)
    return TestClient(app), log


def every_text(c, log):
    return json.dumps([c.get("/api/status").json(), c.get("/api/calls?all=1").json(),
                       c.get("/api/results?user_id=5").json(), c.get("/api/state?user_id=5").json()]) + log.read_text()


@pytest.mark.parametrize("kind", ["openai", "anthropic"])
def test_valid_key_drafts_a_preview_and_is_never_echoed(setup, kind):
    c, log = setup
    assert c.post("/api/propose", json={"user_id": 5, "request": "more pets"}).status_code == 503   # no model yet
    r = c.post("/api/model-setup", json={"provider": kind, "api_key": VALID[kind], "effort": "medium"})
    assert r.status_code == 200, r.text
    p = r.json()["provider"]
    assert p["source"] == "page" and p["provider"] == kind and p["max_calls"] is None
    before = c.get("/api/state?user_id=5").json()["feed"]["ranked_ids"]
    d = c.post("/api/propose", json={"user_id": 5, "request": "more pets"}).json()["draft"]
    assert d["changes"][0]["source"] == "model" and d["changes"][0]["op"] == "adjust"
    assert c.get("/api/state?user_id=5").json()["feed"]["ranked_ids"] == before          # Preview applies nothing
    calls = c.get("/api/calls?all=1").json()["calls"]
    assert calls and {x["provider"] for x in calls} == {kind}
    other = "anthropic" if kind == "openai" else "openai"
    assert FAKE.SEEN[(HOST[kind], f"{kind}-dummy")] >= 2 and not any(h == HOST[other] for h, _ in FAKE.SEEN)
    assert VALID[kind] not in every_text(c, log)


@pytest.mark.parametrize("kind", ["openai", "anthropic"])
def test_rejected_key_quota_and_timeout_have_actionable_words(setup, kind):
    c, log = setup
    r = c.post("/api/model-setup", json={"provider": kind, "api_key": BAD[kind], "effort": "medium"})
    assert r.status_code == 400 and "rejected the key (401)" in r.json()["detail"]
    assert c.get("/api/status").json()["provider"]["source"] is None                       # nothing kept
    r = c.post("/api/model-setup", json={"provider": kind, "api_key": QUOTA[kind], "effort": "medium"})
    assert r.status_code == 400 and ("no quota or credit left" in r.json()["detail"] or "credit balance" in r.json()["detail"])
    r = c.post("/api/model-setup", json={"provider": kind, "api_key": SLOW[kind], "effort": "medium"})
    assert r.status_code == 400 and "timeout" in r.json()["detail"]
    text = every_text(c, log)
    assert not any(k in text or k in r.text for k in (BAD[kind], QUOTA[kind], SLOW[kind]))


def test_a_key_goes_only_to_its_own_provider(setup):
    c, _ = setup
    r = c.post("/api/model-setup", json={"provider": "openai", "api_key": VALID["anthropic"], "effort": "medium"})
    assert r.status_code == 400 and "Anthropic key" in r.json()["detail"]
    r = c.post("/api/model-setup", json={"provider": "anthropic", "api_key": VALID["openai"], "effort": "medium"})
    assert r.status_code == 400 and "start with sk-ant-" in r.json()["detail"]
    assert sum(FAKE.SEEN.values()) == 0                                                   # nothing was sent


def test_switching_provider_replaces_the_key_and_clear_forgets_it(setup):
    c, _ = setup
    assert c.post("/api/model-setup", json={"provider": "openai", "api_key": VALID["openai"], "effort": "medium"}).status_code == 200
    assert c.post("/api/model-setup", json={"provider": "anthropic", "api_key": VALID["anthropic"], "effort": "medium"}).status_code == 200
    FAKE.SEEN.clear()
    c.post("/api/propose", json={"user_id": 5, "request": "more pets"})
    assert all(h == "api.anthropic.com" for h, _ in FAKE.SEEN)
    s = c.post("/api/model-setup/clear", json={}).json()
    assert s["provider"]["source"] is None
    assert c.post("/api/propose", json={"user_id": 5, "request": "more pets"}).status_code == 503


def test_mid_request_errors_reach_the_page(setup, monkeypatch):
    c, _ = setup
    assert c.post("/api/model-setup", json={"provider": "anthropic", "api_key": VALID["anthropic"], "effort": "medium"}).status_code == 200
    prov = c.app.state.active["llm"]
    prov._client.api_key = SLOW["anthropic"]                   # the key's quota or network changes after setup
    r = c.post("/api/propose", json={"user_id": 5, "request": "more pets"})
    assert r.status_code >= 400 and "timeout" in r.json()["detail"]
    prov._client.api_key = QUOTA["anthropic"]
    r = c.post("/api/propose", json={"user_id": 5, "request": "more pets"})
    assert "credit balance is too low" in r.json()["detail"]


@pytest.mark.parametrize("kind,expected,cannot", [
    ("openai", sorted(FAKE.OPENAI_MODELS), {"text-embedding-3-small", "gpt-4o-mini-tts", "gpt-5-codex"}),
    ("anthropic", sorted(FAKE.ANTHROPIC_MODELS), {"claude-3-5-haiku-20241022"}),
])
def test_model_discovery_is_complete_and_does_not_activate_or_generate(setup, kind, expected, cannot):
    c, log = setup
    r = c.post("/api/model-setup/models", json={"provider": kind, "api_key": VALID[kind], "effort": "medium"})
    assert r.status_code == 200 and r.json()["models"] == expected          # every page (the fake Anthropic API pages by 2)
    found = r.json()
    assert set(r.json()["cannot_draft"]) == cannot
    assert c.get("/api/status").json()["provider"]["source"] is None
    assert c.get("/api/calls?all=1").json()["calls"] == []
    assert set(FAKE.SEEN) == {(HOST[kind], f"{kind}-dummy")}
    assert VALID[kind] not in r.text + every_text(c, log)
    n = sum(FAKE.SEEN.values())
    r = c.post("/api/model-setup", json={"provider": kind, "api_key": VALID[kind], "model": sorted(cannot)[0]})
    assert r.status_code == 400 and "cannot draft feed changes" in r.json()["detail"]
    assert sum(FAKE.SEEN.values()) == n                                     # refused before anything was sent
    assert found["usable"] == [m for m in expected if m not in cannot]
    usable = found["usable"][0]
    opts = c.post("/api/model-setup/options", json={"provider": kind, "api_key": VALID[kind], "model": usable}).json()
    effort = opts["efforts"][0] if opts["efforts"] else None
    r = c.post("/api/model-setup", json={"provider": kind, "api_key": VALID[kind], "model": usable, "effort": effort})
    assert r.status_code == 200 and r.json()["provider"]["model"] == usable and r.json()["provider"]["effort"] == effort


def test_return_to_configured_cli_without_making_a_model_call(files, monkeypatch):
    from feedctrl.llm_providers import MockProvider
    cli = MockProvider(model="test-cli-model")
    cli.name = "claude-cli"
    monkeypatch.setattr(A, "build_provider", lambda *args, **kwargs: cli)
    app = A.create_app(data_path=files / "p.json", english_path=files / "en.json",
                       provider="claude-cli", use_model=False, replay_path=files / "none.json",
                       provider_http_client=FAKE.http_client)
    c = TestClient(app)
    assert c.get("/api/status").json()["model_setup"]["server_default"]["provider"] == "claude-cli"
    assert c.post("/api/model-setup", json={"provider": "openai", "api_key": VALID["openai"], "effort": "medium"}).status_code == 200
    r = c.post("/api/model-setup/clear", json={})
    assert r.status_code == 200
    assert r.json()["provider"]["provider"] == "claude-cli"
    assert r.json()["provider"]["calls"] == 0


def test_a_draft_names_its_route_and_a_switched_route_is_refused(setup):
    c, _ = setup
    assert c.post("/api/model-setup", json={"provider": "openai", "api_key": VALID["openai"], "effort": "medium"}).status_code == 200
    seen = c.get("/api/status").json()["provider"]["route"]
    assert ":page:openai:" in seen
    assert c.post("/api/model-setup", json={"provider": "anthropic", "api_key": VALID["anthropic"], "effort": "medium"}).status_code == 200
    FAKE.SEEN.clear()
    r = c.post("/api/propose", json={"user_id": 5, "request": "more pets", "route": seen})   # a page still showing OpenAI
    assert r.status_code == 409 and "route changed" in r.json()["detail"]
    assert sum(FAKE.SEEN.values()) == 0                                     # nothing was sent to either provider
    now = c.get("/api/status").json()["provider"]["route"]
    assert now != seen and ":page:anthropic:" in now
    r = c.post("/api/propose", json={"user_id": 5, "request": "more pets", "route": now})
    assert r.status_code == 200 and all(h == "api.anthropic.com" for h, _ in FAKE.SEEN)
    c.post("/api/model-setup/clear", json={})
    assert c.post("/api/propose", json={"user_id": 5, "request": "more pets", "route": now}).status_code == 409


def test_terminal_status_without_a_terminal_names_the_blocker(setup):
    c, _ = setup
    t = c.get("/api/terminal").json()
    assert t["configured"] is False and "--claude-terminal" in t["blocker"]


@pytest.mark.parametrize("kind,model,efforts", [
    ("openai", "gpt-5-mini", ["minimal", "low", "medium", "high"]),
    ("openai", "gpt-4.1-mini", []),
    ("anthropic", "claude-opus-5-5", ["low", "medium", "high", "xhigh", "max"]),
    ("anthropic", "claude-haiku-5-5", []),
])
def test_effort_choices_come_from_the_provider_and_nothing_is_generated(setup, kind, model, efforts):
    c, log = setup
    FAKE.OUTBOUND.clear()
    r = c.post("/api/model-setup/options", json={"provider": kind, "api_key": VALID[kind], "model": model})
    assert r.status_code == 200, r.text
    assert r.json()["efforts"] == efforts and r.json()["draft"] is None
    assert r.json()["source"] == ("probe" if kind == "openai" else "capabilities")
    assert c.get("/api/calls?all=1").json()["calls"] == []                  # no model call, no text generated
    posts = [x for x in FAKE.OUTBOUND if x["method"] == "POST"]
    if kind == "anthropic":
        assert posts == []                                                  # metadata only
    else:                    # one refused validation probe, never retried
        assert len(posts) == 1 and posts[0]["reasoning_effort"] == "fc-probe-not-an-effort"
        assert posts[0]["retry_count"] == "0"
    assert VALID[kind] not in r.text + every_text(c, log) + json.dumps(FAKE.OUTBOUND)


@pytest.mark.parametrize("kind,model,effort,sent_field", [
    ("openai", "gpt-5", "minimal", "reasoning_effort"),
    ("openai", "gpt-4.1-mini", None, "reasoning_effort"),
    ("anthropic", "claude-opus-5-5", "xhigh", "effort"),
    ("anthropic", "claude-haiku-5-5", None, "effort"),
])
def test_the_chosen_effort_is_sent_exactly_once_and_shown(setup, kind, model, effort, sent_field):
    c, _ = setup
    r = c.post("/api/model-setup", json={"provider": kind, "api_key": VALID[kind], "model": model, "effort": effort})
    assert r.status_code == 200, r.text
    p = r.json()["provider"]
    assert p["model"] == model and p["effort"] == effort and p["effort_note"]
    FAKE.OUTBOUND.clear()
    d = c.post("/api/propose", json={"user_id": 5, "request": "more pets", "route": p["route"]})
    assert d.status_code == 200, d.text
    gen = [x for x in FAKE.OUTBOUND if x["method"] == "POST"]
    assert gen and all(x["model"] == model and x[sent_field] == effort and x["effort_sent"] == (effort is not None)
                       for x in gen)
    assert all(x["retry_count"] == "0" and not x["fallbacks"] and not x["beta"] for x in gen)   # no silent re-send
    assert all(x["format"] == "json_schema" for x in gen)
    assert {x["effort"] for x in c.get("/api/calls?all=1").json()["calls"]} == {effort}         # the value sent


def test_an_unsupported_or_missing_effort_is_refused_before_activation(setup):
    c, _ = setup
    for kind, model, effort, words in [("anthropic", "claude-haiku-5-5", "medium", "takes no effort setting"),
                                       ("openai", "gpt-4.1-mini", "low", "takes no effort setting"),
                                       ("openai", "gpt-5", "max", "accepts minimal, low, medium, high"),
                                       ("anthropic", "claude-opus-5-5", None, "Choose an effort"),
                                       ("anthropic", "claude-opus-5-5", "turbo", "Invalid effort")]:
        r = c.post("/api/model-setup", json={"provider": kind, "api_key": VALID[kind], "model": model, "effort": effort})
        assert r.status_code == 400 and words in r.json()["detail"], (model, r.text)
        assert c.get("/api/status").json()["provider"]["source"] is None


@pytest.mark.parametrize("kind,model", [("openai", "gpt-9-missing"), ("anthropic", "claude-missing-9")])
def test_an_unavailable_model_has_actionable_words(setup, kind, model):
    c, _ = setup
    r = c.post("/api/model-setup/options", json={"provider": kind, "api_key": VALID[kind], "model": model})
    assert r.status_code == 400 and "404" in r.json()["detail"]
