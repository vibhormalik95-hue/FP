"""The Claude CLI route with a fake CLI (no account, no model): directly and through the dedicated tmux session."""
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from feedctrl import app as A
from feedctrl import fake_provider_api as FAKE
from feedctrl.claude_terminal import ClaudeTerminal
from tests.test_app_api import files  # noqa: F401

FAKE_CLI = [sys.executable, str(Path(__file__).resolve().parent / "fixtures" / "fake_claude_cli.py")]
VALID_OPENAI = "sk-test-valid-0123456789abcdef"


def make(files, terminal=None):  # noqa: F811
    return TestClient(A.create_app(data_path=files / "p.json", english_path=files / "en.json", provider="claude-cli",
                                   model="claude-opus-5-5", use_model=False, replay_path=files / "none.json",
                                   provider_http_client=FAKE.http_client, claude_executable=FAKE_CLI,
                                   claude_terminal=terminal))


def draft_through_cli(c):
    s = c.get("/api/status").json()["provider"]
    assert s["provider"] == "claude-cli" and s["source"] == "server"
    before = c.get("/api/state?user_id=5").json()["feed"]["ranked_ids"]
    r = c.post("/api/propose", json={"user_id": 5, "request": "more pets", "route": s["route"]})
    assert r.status_code == 200, r.text
    assert r.json()["draft"]["changes"][0]["source"] == "model"
    assert c.get("/api/state?user_id=5").json()["feed"]["ranked_ids"] == before        # Preview applies nothing
    calls = c.get("/api/calls?all=1").json()["calls"]
    assert calls and {x["provider"] for x in calls} == {"claude-cli"}


def test_cli_route_drafts_and_switches_explicitly(files):  # noqa: F811
    c = make(files)
    draft_through_cli(c)
    cli_route = c.get("/api/status").json()["provider"]["route"]
    assert c.post("/api/model-setup", json={"provider": "openai", "api_key": VALID_OPENAI, "effort": "medium"}).status_code == 200
    r = c.post("/api/propose", json={"user_id": 5, "request": "more pets", "route": cli_route})
    assert r.status_code == 409                                             # the page still showing the CLI is refused
    back = c.post("/api/model-setup/clear", json={}).json()["provider"]
    assert back["provider"] == "claude-cli" and back["route"] != cli_route


def test_cli_route_runs_in_the_dedicated_tmux_session(files):  # noqa: F811
    term = ClaudeTerminal()
    st = term.status(check_auth=False)
    if not st["exists"]:
        pytest.skip(f"dedicated tmux session not available here: {st['blocker']}")
    c = make(files, term)
    draft_through_cli(c)
    assert term.runs >= 1
    t = c.get("/api/terminal").json()
    assert t["configured"] and t["cli_route"] and t["session"] == "feedctrl-claude" and t["runs_this_server"] >= 1
    assert t["signed_in"] is True and t["plan"] == "test (fake CLI)" and t["ready"] is True
    text = str(t)
    assert "email" not in text and "org" not in text.lower()
