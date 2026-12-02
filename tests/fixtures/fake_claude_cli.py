"""A stand-in for ``claude -p --output-format json ... --json-schema S`` (tests and ``run_app --fake-claude-cli`` only).

It reads the JSON payload on stdin and answers with the literal-match test provider (feed_llm.mock_answer) in the
Claude CLI's own JSON envelope. No model, no network, no account. ``auth status --json`` reports a signed-in test plan.
It also checks that the arguments arrived intact (the schema must parse), which exercises the tmux/WSL quoting path.
"""
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def arg(name):
    a = sys.argv[1:]
    return a[a.index(name) + 1] if name in a else None


def main():
    if sys.argv[1:4] == ["auth", "status", "--json"]:
        print(json.dumps({"loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "test (fake CLI)"}))
        return 0
    from feedctrl.fake_provider_api import _answer
    schema = json.loads(arg("--json-schema") or "{}")
    model = arg("--model") or "fake"
    system = arg("--system-prompt") or ""
    text = sys.stdin.buffer.read().decode("utf-8")
    # Test hooks, read from the request text (this fake only): a slow call, a crash, a context-window refusal.
    hook = re.search(r"\[\[fake-(delay|crash|context)(?::(\d+))?\]\]", text)
    first_call = '"your_plan"' not in text and '"computed_result"' not in text     # the delay applies to the first call only
    if hook and hook.group(1) == "delay" and first_call:
        time.sleep(int(hook.group(2) or 5))
    elif hook and hook.group(1) == "crash":
        sys.stderr.write("fake CLI: segmentation fault (test)\n")
        return 139
    elif hook and hook.group(1) == "context":
        print(json.dumps({"type": "result", "is_error": True, "result": "Prompt is too long"}))
        return 1
    data = _answer(system, text, schema)
    print(json.dumps({"type": "result", "is_error": False, "result": "", "structured_output": data,
                      "usage": {"input_tokens": 0, "output_tokens": 0}, "total_cost_usd": 0.0,
                      "modelUsage": {model: {}}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
