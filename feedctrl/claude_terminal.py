"""The dedicated headless Claude terminal: one tmux session (in WSL on Windows) in which each Claude CLI call runs.

The demo server is started with ``--claude-terminal feedctrl-claude``. Each Claude CLI draft call then runs as its own
short-lived tmux window in that session (``claude -p ...`` with the payload on stdin), and the server waits for it with
``tmux wait-for``. The CLI uses the subscription it is signed in to on this computer; no key is involved.

The page shows a read-only status of this one session only: whether tmux and the session exist, how many draft windows
are running, and whether the CLI is signed in (yes/no and the plan type, never the account, e-mail or organisation).
Nothing here lists other tmux sessions, shows pane contents or logs, or accepts commands from the page.

Start the session once (scripts/claude_terminal.py start); if tmux or WSL is missing the status names the exact blocker.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import time
from pathlib import Path

DEFAULT_SESSION = "feedctrl-claude"
DEFAULT_DISTRO = "Ubuntu"
SESSION_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
IDLE_COMMAND = ("printf 'Feed Control: dedicated headless Claude terminal.\\nEach Claude CLI draft runs here as its own "
                "window and closes when it is done.\\n'; exec sleep infinity")


class TerminalError(RuntimeError):
    pass


def _text(raw):
    """wsl.exe writes its own messages in UTF-16; Linux programs write UTF-8."""
    if not raw:
        return ""
    if b"\x00" in raw:
        try:
            return raw.decode("utf-16-le", errors="replace").replace("\x00", "")
        except Exception:     # noqa: BLE001
            pass
    return raw.decode("utf-8", errors="replace")


def wsl_path(win_path):
    """C:\\a\\b -> /mnt/c/a/b (WSL's default automount)."""
    p = str(Path(win_path).resolve())
    m = re.match(r"^([A-Za-z]):[\\/](.*)$", p)
    if not m:
        return p.replace("\\", "/")
    return f"/mnt/{m.group(1).lower()}/" + m.group(2).replace("\\", "/")


class ClaudeTerminal:
    """One dedicated tmux session. ``status()`` is read-only; ``run()`` executes one CLI call in its own window."""

    def __init__(self, session=DEFAULT_SESSION, distro=DEFAULT_DISTRO, wsl=None):
        if not SESSION_RE.fullmatch(session or "") or not SESSION_RE.fullmatch(distro or ""):
            raise TerminalError("Invalid tmux session or WSL distribution name.")
        self.session, self.distro = session, distro
        self.wsl = wsl or shutil.which("wsl") or shutil.which("wsl.exe")
        self.on_windows = os.name == "nt"
        self.runs, self.last_run = 0, None
        self._auth_cache = (0.0, None)

    # ------------------------------------------------------------------ plumbing
    def _cmd(self, *args):
        if self.on_windows:
            if not self.wsl:
                raise TerminalError("wsl.exe was not found, so the tmux session cannot be reached.")
            return [self.wsl, "-d", self.distro, "-e", *args]
        return list(args)

    def _run(self, *args, timeout=10, input_bytes=None):
        cmd = self._cmd(*args)
        try:
            p = subprocess.run(cmd, capture_output=True, timeout=timeout, input=input_bytes)
        except FileNotFoundError as exc:
            raise TerminalError(f"Could not start {Path(cmd[0]).name}: {exc.strerror}.") from None
        except subprocess.TimeoutExpired:
            raise TerminalError(f"{args[0]} did not answer within {timeout} s.") from None
        return p.returncode, _text(p.stdout).strip(), _text(p.stderr).strip()

    def _tmux(self, *args, timeout=10):
        return self._run("tmux", *args, timeout=timeout)

    # ------------------------------------------------------------------ status (read-only, this session only)
    def status(self, claude_exe=None, check_auth=True):
        out = {"session": self.session, "where": f"WSL {self.distro}" if self.on_windows else "this computer",
               "tmux": None, "exists": False, "windows": 0, "running_drafts": 0, "created": None,
               "runs_this_server": self.runs, "last_run": self.last_run, "signed_in": None, "plan": None,
               "ready": False, "blocker": None}
        try:
            rc, ver, err = self._run("tmux", "-V", timeout=15)
            if rc != 0:
                words = (err + ver).lower()
                out["blocker"] = (f"WSL has no distribution named {self.distro}." if "distribution" in words
                                  else f"tmux is not installed in {out['where']} (sudo apt install tmux)."
                                  if "no such file" in words or "not found" in words or rc in (1, 127)
                                  else f"tmux -V failed (exit {rc}): {err[:160]}")
                return out
            out["tmux"] = ver
            rc, rows, err = self._tmux("list-windows", "-t", f"={self.session}", "-F",
                                       "#{session_created}\t#{window_name}\t#{pane_dead}")
            if rc != 0:
                out["blocker"] = (f"The tmux session {self.session} does not exist. Start it with: "
                                  f"python scripts/claude_terminal.py start")
                return out
            rows = [r.split("\t") for r in rows.splitlines() if r.strip()]
            out["exists"] = True
            out["windows"] = len(rows)
            out["running_drafts"] = sum(1 for r in rows if len(r) > 1 and r[1].startswith("fc-"))
            if rows and rows[0][0].isdigit():
                out["created"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(rows[0][0])))
        except TerminalError as exc:
            out["blocker"] = str(exc)
            return out
        if check_auth and claude_exe:
            out["signed_in"], out["plan"], blocker = self.auth(claude_exe)
            if blocker:
                out["blocker"] = blocker
                return out
        out["ready"] = out["exists"] and (out["signed_in"] is not False)
        if out["signed_in"] is False:
            out["blocker"] = "The Claude CLI on this computer is not signed in (run: claude auth login)."
        return out

    def auth(self, claude_exe):
        """Signed in? Plan type? (``claude auth status``; no model call.) Only these two fields are kept."""
        t, cached = self._auth_cache
        if cached and time.time() - t < 60:
            return cached
        try:
            prefix = list(claude_exe) if isinstance(claude_exe, (list, tuple)) else [claude_exe]
            rc, text, err = self._run(self._exe(prefix[0]), *prefix[1:], "auth", "status", "--json", timeout=30)
            data = json.loads(text) if text.startswith("{") else {}
            res = (bool(data.get("loggedIn")), data.get("subscriptionType") if data.get("loggedIn") else None,
                   None if data else f"claude auth status gave no JSON (exit {rc}).")
        except (TerminalError, ValueError) as exc:
            res = (None, None, f"Could not run the Claude CLI from the terminal: {exc}")
        self._auth_cache = (time.time(), res)
        return res

    def _exe(self, exe):
        return wsl_path(exe) if self.on_windows and re.match(r"^[A-Za-z]:[\\/]", str(exe)) else str(exe)

    # ------------------------------------------------------------------ start (scripts/claude_terminal.py)
    def start(self):
        rc, _, _ = self._tmux("has-session", "-t", f"={self.session}")
        if rc == 0:
            return False
        rc, _, err = self._tmux("new-session", "-d", "-s", self.session, "-n", "idle", IDLE_COMMAND)
        if rc != 0:
            raise TerminalError(f"Could not start the tmux session {self.session}: {err[:200]}")
        return True

    # ------------------------------------------------------------------ one CLI call in its own window
    def _window_alive(self, token):
        """True while the call's window exists; None when tmux could not be asked (then the wait simply goes on)."""
        try:
            rc, rows, _ = self._tmux("list-windows", "-t", f"={self.session}", "-F", "#{window_name}", timeout=30)
        except TerminalError:
            return None
        if rc != 0:
            return False                      # the session itself is gone
        return token in rows.split()

    def run(self, argv, stdin_text, workdir, timeout=None, cancel=None, poll_s=0.5, liveness_s=5.0):
        """Run ``argv`` (argv[0] a Windows or Linux executable path) in a new window of the session; returns
        (returncode, stdout, stderr). The window closes when the call ends.

        No time limit by default (``timeout`` None): a long call is never cut off by the app. The wait ends when the
        call writes its exit code, when ``cancel`` (a threading.Event) is set (the window is killed and Cancelled is
        raised), or when the window disappears without an exit code (the process was killed or tmux went away:
        TerminalError). An explicit ``timeout`` (seconds) is honoured only when a caller passes one."""
        from feedctrl.llm_providers import Cancelled
        token = "fc-" + secrets.token_hex(6)
        work = Path(workdir) / token
        work.mkdir(parents=True, exist_ok=False)
        (work / "in.json").write_text(stdin_text, encoding="utf-8")
        w = wsl_path(work) if self.on_windows else str(work)
        cmd = " ".join(shlex.quote(a) for a in [self._exe(argv[0]), *argv[1:]])
        # The exit code is written to a temporary name and renamed, so the server never reads half a file.
        script = (f"cd {shlex.quote(w)} || exit 1\n"
                  f"{cmd} < in.json > out.json 2> err.txt\n"
                  f"echo $? > rc.tmp && mv rc.tmp rc.txt\n")
        (work / "run.sh").write_bytes(script.encode("utf-8"))
        rc, _, err = self._tmux("new-window", "-d", "-t", f"={self.session}:", "-n", token, "bash", f"{w}/run.sh")
        if rc != 0:
            raise TerminalError(f"Could not open a window in the tmux session {self.session}: {err[:200]}")
        self.runs += 1
        self.last_run = time.strftime("%H:%M:%S")
        started = last_check = time.monotonic()
        done = work / "rc.txt"
        kill = lambda: self._tmux("kill-window", "-t", f"={self.session}:{token}")   # noqa: E731
        try:
            while not done.exists():
                if cancel is not None and cancel.is_set():
                    kill()
                    raise Cancelled("Cancelled: the Claude CLI window was closed before it answered.")
                now = time.monotonic()
                if timeout is not None and now - started > timeout:
                    kill()
                    raise TerminalError(f"The Claude CLI did not answer within {timeout:g} s (the window was closed).")
                if now - last_check >= liveness_s:
                    last_check = now
                    if self._window_alive(token) is False and not done.exists():
                        time.sleep(1.0)        # the exit code may land just as the window closes
                        if not done.exists():
                            raise TerminalError("The Claude CLI window closed without an answer (the process was killed "
                                                "or the tmux session ended). Nothing was changed.")
                time.sleep(poll_s)
            try:
                code = int(done.read_text().strip() or "1")
            except (OSError, ValueError):
                code = 1
            read = lambda n: (work / n).read_text(encoding="utf-8", errors="replace") if (work / n).exists() else ""  # noqa: E731
            return code, read("out.json"), read("err.txt")
        finally:
            shutil.rmtree(work, ignore_errors=True)
