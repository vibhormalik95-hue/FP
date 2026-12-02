"""Start the Feed Control app on real KuaiRec. The demo has one URL: http://127.0.0.1:8995/ (the default port).

    python scripts/run_app.py                                                   # no language model (manual controls work)
    python scripts/claude_terminal.py start                                     # once: the dedicated tmux session
    python scripts/run_app.py --provider claude-cli --model claude-opus-5-5 --effort medium                               --claude-terminal feedctrl-claude                 # the demo: all four routes on one page

No route on the page has a project call cap, spend cap or time limit: a request runs until it finishes or the person
cancels it, and the provider's own limits apply. (A server started with --provider openai/anthropic and an environment
key keeps its default cap of 30 calls; --max-calls changes it.)
If the port is in use the server does not start on another one: it names the process that holds the port and exits.
The server binds to 127.0.0.1 only. Data comes from fetch-assets (data/ and
results/models/, not in the repository). The provider given here is the default; the page's Model setup box can use
the person's own OpenAI or Anthropic key instead (memory only; no call cap).
--fake-provider-api (tests only) sends page keys to a fake OpenAI/Anthropic API inside this process: no network.
--fake-claude-cli (tests only) runs tests/fixtures/fake_claude_cli.py instead of the real claude command (no account).
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

NEEDED = {"processed data": "data/processed.json", "English text layer": "data/kuairec_text_en-v1.json",
          "checkpoint": "results/models/seed_42/model.pt"}


def _sha256(path):
    path = Path(path)
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


CODE_PATHS = ("feedctrl", "scripts", "web/src", "web/dist", "web/package.json", "web/package-lock.json", "demo",
              "pyproject.toml", "requirements-tested.txt", "requirements-lock.txt")


def code_tree(root):
    """One hash of the COMMITTED files that determine behaviour: the source, the served web build, the demo replay and
    the dependency pins (not the evidence). Uncommitted edits are not in it; the receipts' 'clean' flag reports them."""
    try:
        out = subprocess.run(["git", "-C", str(root), "ls-tree", "-r", "HEAD", "--", *CODE_PATHS],
                             capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return hashlib.sha256(out.encode()).hexdigest() if out else None


def receipt_revision():
    """The commit, tree and cleanliness of the checkout this receipt comes from."""
    git = lambda *a: subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True, text=True).stdout.strip()
    return {"commit": git("rev-parse", "HEAD"), "tree": git("rev-parse", "HEAD^{tree}"),
            "clean": git("status", "--porcelain", "--", "feedctrl", "scripts", "web", "demo", "study") == "",
            "code_tree": code_tree(ROOT)}


def server_identity():
    """What a test receipt binds to: this process, its source tree and the files it reads."""
    def git(*a):
        try:
            return subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True, text=True, timeout=20).stdout.strip() or None
        except (OSError, subprocess.SubprocessError):
            return None
    return {"pid": os.getpid(), "started_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "commit": git("rev-parse", "HEAD"), "tree": git("rev-parse", "HEAD^{tree}"),
            "worktree_clean": (git("status", "--porcelain") or "") == "" if git("rev-parse", "HEAD") else None,
            "code_tree": code_tree(ROOT), "served_index_sha256": _sha256(ROOT / "web/dist/index.html"),
            "inputs_sha256": {name: _sha256(ROOT / path) for name, path in NEEDED.items()}}


DEFAULT_MAX_CALLS = 30
METERED_API_PROVIDERS = ("openai", "anthropic")


def default_cap(args):
    """A metered API provider started without --max-calls gets a cap of DEFAULT_MAX_CALLS. Returns the notice, or None."""
    if args.provider in METERED_API_PROVIDERS and args.max_calls is None:
        args.max_calls = DEFAULT_MAX_CALLS
        return (f"Model calls are capped at {DEFAULT_MAX_CALLS} for this server (no --max-calls given); "
                f"start it with --max-calls N to raise or lower the cap.")
    return None


def _fake_client():
    from feedctrl.fake_provider_api import http_client
    print("TEST MODE: Model setup keys go to a fake OpenAI/Anthropic API in this process (no network, no cost).", flush=True)
    return http_client


def port_owner(port):
    """None if 127.0.0.1:port is free, else words naming the process that holds it."""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", port))
        return None
    except OSError:
        pass
    finally:
        s.close()
    pid = None
    try:
        if os.name == "nt":
            rows = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, timeout=20).stdout
            for row in rows.splitlines():
                f = row.split()
                if len(f) >= 5 and f[1].endswith(f":{port}") and f[3].upper() == "LISTENING":
                    pid = f[4]
                    break
            name = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True,
                                  text=True, timeout=20).stdout.split(",")[0].strip('" ') if pid else ""
        else:
            pid = subprocess.run(["lsof", "-t", f"-iTCP:{port}", "-sTCP:LISTEN"], capture_output=True, text=True,
                                 timeout=20).stdout.split()[0]
            name = subprocess.run(["ps", "-o", "comm=", "-p", pid], capture_output=True, text=True, timeout=20).stdout.strip()
    except (OSError, subprocess.SubprocessError, IndexError):
        name = ""
    return f"port {port} is in use by {name or 'an unknown process'}" + (f" (PID {pid})" if pid else "")


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8995)
    ap.add_argument("--provider", default="none", choices=("none", "mock", "openai", "anthropic", "ollama", "claude-cli"))
    ap.add_argument("--model")
    ap.add_argument("--effort", default="medium")
    ap.add_argument("--call-timeout", type=float, default=None,
                    help="optional: give up on one model call after this many seconds (default: no limit; the page can "
                         "cancel a running request)")
    ap.add_argument("--fake-provider-api", action="store_true",
                    help="tests only: page keys go to a fake OpenAI/Anthropic API in this process (no network, no cost)")
    ap.add_argument("--claude-terminal", metavar="SESSION",
                    help="run each Claude CLI call in this dedicated tmux session (start it: scripts/claude_terminal.py start)")
    ap.add_argument("--wsl-distro", default="Ubuntu", help="Windows: the WSL distribution that has tmux (default Ubuntu)")
    ap.add_argument("--fake-claude-cli", action="store_true",
                    help="tests only: the Claude CLI route runs tests/fixtures/fake_claude_cli.py (no account, no model)")
    ap.add_argument("--max-calls", type=int, default=None,
                    help=f"no model call starts after this many (default {DEFAULT_MAX_CALLS} with OpenAI or Anthropic API)")
    args = ap.parse_args(argv)
    notice = default_cap(args)
    if notice:
        print(notice, flush=True)
    missing = [f"{n}: {p}" for n, p in NEEDED.items() if not (ROOT / p).is_file()]
    if missing:
        raise SystemExit("Missing data files (not in the repository):\n  " + "\n  ".join(missing)
                         + "\nRun fetch-assets.cmd (Windows) or ./fetch-assets.sh first.")
    busy = port_owner(args.port)
    if busy:
        raise SystemExit(f"Not started: {busy}. Stop that process, or pass --port to choose another port deliberately.")
    from feedctrl.app import BodyLimit, LoopbackGuard, create_app
    terminal = None
    if args.claude_terminal:
        from feedctrl.claude_terminal import ClaudeTerminal
        terminal = ClaudeTerminal(args.claude_terminal, args.wsl_distro)
    fake_cli = None
    if args.fake_claude_cli:
        fake_cli = [sys.executable, str(ROOT / "tests" / "fixtures" / "fake_claude_cli.py")]
        print("TEST MODE: the Claude CLI route runs a fake CLI (no account, no model).", flush=True)
    app = create_app(data_path=ROOT / NEEDED["processed data"], english_path=ROOT / NEEDED["English text layer"],
                     model_path=ROOT / "results/models/seed_42", provider=args.provider if args.provider != "none" else "none",
                     model=args.model, effort=args.effort, call_timeout=args.call_timeout, max_calls=args.max_calls,
                     server_info=server_identity(),
                     provider_http_client=_fake_client() if args.fake_provider_api else None,
                     claude_terminal=terminal, claude_executable=fake_cli)
    import uvicorn
    print(json.dumps({"serving": f"http://127.0.0.1:{args.port}", "provider": args.provider, "model": args.model,
                      "effort": args.effort, "claude_terminal": args.claude_terminal}, indent=1), flush=True)
    uvicorn.run(LoopbackGuard(BodyLimit(app), args.port), host="127.0.0.1", port=args.port, log_level="warning",
                proxy_headers=False, server_header=False)


if __name__ == "__main__":
    main()
