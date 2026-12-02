"""Metered API routes are capped by default; the Claude CLI subscription route is not; the live harnesses need an explicit URL.
No model is called: only argument parsing runs, and the harnesses exit before contacting any server."""
import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(f"_cap_{name}", ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("name,extra", [("compare_manual_llm", []), ("scale_check", []), ("build_kuairec_gloss", [])])
def test_metered_apis_without_max_calls_are_capped_at_30(name, extra):
    for provider in ("anthropic", "openai"):
        a = load(name).parse_args(["--provider", provider, *extra])
        assert a.max_calls == 30 and "30" in a.cap_notice


@pytest.mark.parametrize("name", ["compare_manual_llm", "scale_check", "build_kuairec_gloss"])
def test_an_explicit_max_calls_is_kept(name):
    uncapped = load(name).parse_args(["--provider", "claude-cli"])
    assert uncapped.max_calls is None and uncapped.cap_notice is None
    a = load(name).parse_args(["--provider", "claude-cli", "--max-calls", "5"])
    assert a.max_calls == 5 and a.cap_notice is None


@pytest.mark.parametrize("name", ["compare_manual_llm", "scale_check"])
def test_mock_is_not_capped(name):
    a = load(name).parse_args(["--provider", "mock"])
    assert a.max_calls is None and a.cap_notice is None


def test_the_english_build_is_capped_by_default():
    m = load("build_kuairec_english")
    assert m.parse_args([]).max_calls == 30
    assert m.parse_args(["--max-calls", "200"]).max_calls == 200


def test_stress_live_needs_an_explicit_url():
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "stress_live.py"), "--out", "unused.json"],
                       capture_output=True, text=True, timeout=60, cwd=ROOT)
    assert r.returncode == 2 and "--url" in r.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_browser_acceptance_needs_an_explicit_url():
    for extra in ([], ["--live"]):
        r = subprocess.run(["node", str(ROOT / "tests" / "browser" / "acceptance.cjs"), *extra],
                           capture_output=True, text=True, timeout=60, cwd=ROOT)
        assert r.returncode == 2 and "--url is required" in r.stderr
