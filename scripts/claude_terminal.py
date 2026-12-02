"""The dedicated headless Claude terminal for the Feed Control demo (a tmux session; on Windows inside WSL).

    python scripts/claude_terminal.py start     # create the session if it does not exist (an idle window, no shell)
    python scripts/claude_terminal.py status    # the same read-only status the page shows

Then start the app with --provider claude-cli --claude-terminal feedctrl-claude. Each Claude CLI call runs as its own
window in this session and closes when done. The CLI uses the subscription it is signed in to on this computer.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from feedctrl.claude_terminal import DEFAULT_DISTRO, DEFAULT_SESSION, ClaudeTerminal, TerminalError  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=("start", "status"))
    ap.add_argument("--session", default=DEFAULT_SESSION)
    ap.add_argument("--wsl-distro", default=DEFAULT_DISTRO)
    args = ap.parse_args(argv)
    term = ClaudeTerminal(args.session, args.wsl_distro)
    if args.action == "start":
        try:
            print(f"Started tmux session {args.session}." if term.start() else f"tmux session {args.session} already exists.")
        except TerminalError as exc:
            print(f"Blocked: {exc}")
            return 1
    status = term.status(claude_exe=shutil.which("claude"))
    print(json.dumps(status, indent=1))
    return 0 if status["ready"] else 1


if __name__ == "__main__":
    sys.exit(main())
