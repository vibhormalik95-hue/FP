# Try Feed Control

Use Windows PowerShell in the project folder. Install Python 3.12 first if needed.
The browser interface is already built; Node is not needed to try it.

## Set up the app once

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-tested.txt -e ".[providers]"
.\fetch-assets.cmd
```

## Start the app

```powershell
.\run-app.cmd
```

Open [Feed Control](http://127.0.0.1:8995/). The app always uses this one address (port 8995). If the port is
busy, the app does not pick another one: it names the process that holds the port and exits.

The controls under **By hand** work without a key. The **Active route** line at the top of **Model setup**
shows which model drafts go to, its model ID and whether it is ready.

To try **In your own words**, choose **OpenAI API** or **Anthropic API** in **Model setup**, paste your own API key
and click **Load models**. The app asks the provider for every model ID your key can use (all pages). Only models that
can draft feed changes are offered in the **Model** list; the others are listed under "not offered", with the reason.
Choosing a model asks the provider which effort levels that model accepts: Anthropic reports them in its model list;
for OpenAI the app sends one request with an invalid effort value, which the API refuses before generating anything and
which names the accepted values. **Effort** appears only when the model supports it. Neither step generates text.

The **Selected, not active yet** line shows what you chose; the **Active route** line shows what drafts actually use
(provider, model, the effort sent with each request, readiness). Nothing changes until you click **Use this model** (or
**Use Claude CLI**). Each draft lists the model that answered and the effort that was sent. A failed call is not re-sent
automatically. The local app keeps the key in server memory, not on disk or in browser storage, and sends it only to the
selected provider. No Claude Code login is needed for this route.

Enter `Show me more pet videos, but not cats.` and click **Draft from text**. Compare
**Before** and **After**, or open **Results** to see the draft separately from the applied feed.
Click **Apply** to keep the changes or **Discard** to drop the draft. **Undo the last change**
restores the previous feed.

Model calls can incur charges on your API account. The app sets no call cap, spend cap or time
limit of its own: a draft may use several calls, the provider's own limits apply, and a failed call
is reported, never re-sent. While a request runs, the page shows what it is doing, how long it has
run and how many model calls have finished, with a **Cancel request** button. Cancelling closes a
running Claude CLI window or Anthropic stream; a call already sent to OpenAI cannot be stopped and
may still be billed (its result is discarded, and the page says so). Reloading the page follows the
same request instead of sending it again. Use **Forget the key** or stop the local server with
Ctrl+C when finished.

See the [project README](../README.md#verify-the-papers-results) to verify the saved study results.

## The demo server: all four routes on one page

The demo also offers **Claude CLI (subscription)**, which uses the Claude Code CLI signed in on this computer (no API
key, no project call cap, no automatic retry). Each CLI call runs in a dedicated headless tmux session,
`feedctrl-claude`, inside WSL Ubuntu. From a fresh PowerShell window:

```powershell
cd <the project folder>
claude auth status                          # once: must say "loggedIn": true (else: claude auth login)
.\.venv\Scripts\python.exe scripts\claude_terminal.py start     # starts or reuses the tmux session
.\.venv\Scripts\python.exe scripts\claude_terminal.py status    # "ready": true
.\run-app.cmd --provider claude-cli --model claude-opus-5-5 --effort medium --claude-terminal feedctrl-claude
```

Then open [Feed Control](http://127.0.0.1:8995/). If port 8995 is busy, the app names the process holding it and does
not start; stop that process (only if it is this project's server) and run the last line again.

The **Headless Claude terminal** panel under Model setup shows that session's status: whether tmux and the session
exist, draft calls running, runs since the server started and whether the CLI is signed in (yes or no and the plan
type only). It shows no shell, no pane contents, no logs and no other tmux sessions. If WSL, tmux or the session is
missing, the panel names the exact blocker.

## Tests

```powershell
.\.venv\Scripts\python.exe scripts\run_all_tests.py                  # Python, front-end, build and frozen-study checks
$pw = "<path to node_modules\playwright>"                             # Playwright 1.56 with Chrome
node tests\browser\demo-acceptance.cjs $pw runs\demo-acceptance      # starts its own TEST MODE server on 8995
```

`demo-acceptance.cjs` covers the four routes with a fake CLI and a fake OpenAI/Anthropic API (no network, no cost).
`acceptance.cjs`, `results-preview.cjs` and `preferences.cjs` run against a server started with `--provider mock`.
`live-claude-cli.cjs` is the live check of the Claude Code route: it needs the real demo server above and makes real
model calls on the signed-in subscription.

`stress-jobs.cjs` starts its own server with a fake CLI in the real tmux session and checks progress, Cancel, reload,
a dropped connection, a duplicate submit, switching views, a stale reply, a crashed CLI, a context-window refusal, a
~10,000-word request and the keyboard workflow; `--long 1260` adds a controlled 21-minute call. `inventory.cjs` lists
every control of the page in every state and exercises it (no model call). `live-stress.cjs` and `live-extras.cjs`
type real requests into the page on the running demo server (Claude Code route, real model calls): single requests of
each supported kind and edge case, a multi-step session, ~1,000- and ~10,000-word requests and an ordered list of every
catalogue item.
