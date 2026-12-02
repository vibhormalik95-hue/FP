"""The launcher caps model calls by default for metered API providers without --max-calls."""
import argparse
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("run_app", Path(__file__).resolve().parents[1] / "scripts" / "run_app.py")
run_app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_app)


def ns(provider, max_calls=None):
    return argparse.Namespace(provider=provider, max_calls=max_calls)


def test_metered_api_provider_without_cap_gets_the_default_and_a_notice():
    for provider in ("anthropic", "openai"):
        a = ns(provider)
        notice = run_app.default_cap(a)
        assert a.max_calls == 30 and "30" in notice and "--max-calls" in notice


def test_an_explicit_cap_is_kept():
    a = ns("claude-cli", 80)
    assert run_app.default_cap(a) is None and a.max_calls == 80


def test_subscription_local_and_no_model_are_not_capped():
    for provider in ("none", "mock", "ollama", "claude-cli"):
        a = ns(provider)
        assert run_app.default_cap(a) is None and a.max_calls is None
