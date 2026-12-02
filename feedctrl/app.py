"""The Feed Control app: one feed, item controls, manual dials and one language box, plus live Results.

    python scripts/run_app.py --provider claude-cli --model claude-opus-5-5 --effort medium

Binds to 127.0.0.1 only (``LoopbackGuard``). Data: the processed KuaiRec cohort (865 users, 2,593 items), the
English text layer and the trained SASRec checkpoint (seed 42), fetched by ``fetch-assets``. The model provider set
when the server starts is the default; the page's Model setup box can replace it with the person's own OpenAI or
Anthropic key, held only in this process's memory (never written to disk, logs, Results or exports).
"""
from __future__ import annotations

import ipaddress
import json
import re
import secrets
import time
import os
import threading
from collections import Counter
from pathlib import Path

from fastapi import Body, FastAPI, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from feedctrl import feed as F
from feedctrl import feed_llm as L
from feedctrl import results as R
from feedctrl.kuairec_catalog import build_catalog, read_english_layer
from feedctrl.llm_providers import (CALL_TAG, EFFORT_LEVELS, AnthropicProvider, Cancelled, Ledger, OpenAICompatibleProvider,
                                    ProviderError, anthropic_model_options, build_provider, check_key_for, draft_support,
                                    no_limit_timeout, openai_effort_probe, timeout_words)

ROOT = Path(__file__).resolve().parents[1]
REPLAY = ROOT / "demo" / "later-arrivals.json"

# The Model setup box: the providers a person can choose (the models come from the key's own model list) and the model
# preselected when the key can use it. No route on the page has a project call cap, spend cap or time limit: the
# provider's own limits apply, and the person can cancel a running request.
PAGE_MODELS = {"openai": ["gpt-5-mini"], "anthropic": ["claude-opus-5-5"]}
PAGE_KEY_MAX_CALLS = None

PHASES = {"propose": "Reading your request", "check": "Checking the plan against the app's preview",
          "classify": "Finding the members of the new category", "assess": "Confirming the quoted evidence"}


class Job:
    """One language request running in the background: progress, cancel and its result. The page polls it, so a reload
    or a dropped connection never sends the request again, and the result is applied only to the job the page started."""

    def __init__(self, user_id, kind, request, route):
        self.id, self.user_id, self.kind, self.route = secrets.token_hex(8), user_id, kind, route
        self.request = str(request or "")
        self.started, self.finished, self.status = time.time(), None, "running"
        self.cancel = threading.Event()
        self.lock = threading.Lock()
        self.calls_started = self.calls_done = self.calls_failed = 0
        self.active, self.done_by_task, self.expected = Counter(), Counter(), {}
        self.result, self.error, self.http_status, self.cancel_note = None, None, None, None

    def begin(self, task):
        with self.lock:
            self.calls_started += 1
            self.active[task] += 1

    def end(self, task, ok):
        with self.lock:
            self.active[task] -= 1
            self.calls_done += 1
            self.calls_failed += 0 if ok else 1
            self.done_by_task[task] += 1

    def phase(self):
        with self.lock:
            running = [k for k, v in self.active.items() if v > 0]
            if self.status != "running":
                return {"done": "Finished", "failed": "Failed", "cancelled": "Cancelled"}.get(self.status, self.status)
            if self.cancel.is_set():
                return "Cancelling (closing the running model call)"
            if not running:
                return "Preparing the draft"
            task = running[-1]
            words = PHASES.get(task, task)
            exp = self.expected.get(task)
            if exp:
                words += f" “{exp['label']}”" if exp.get("label") and task == "classify" else ""
                words += f": batch {min(self.done_by_task[task] + 1, exp['n'])} of {exp['n']}"
            return words

    def view(self, with_result=True):
        out = {"job_id": self.id, "user_id": self.user_id, "kind": self.kind, "status": self.status, "phase": self.phase(),
               "request": self.request[:300] + ("…" if len(self.request) > 300 else ""), "request_chars": len(self.request),
               "started": self.started, "finished": self.finished,
               "elapsed_s": round((self.finished or time.time()) - self.started, 1),
               "calls_started": self.calls_started, "calls_done": self.calls_done, "calls_failed": self.calls_failed,
               "calls_running": self.calls_started - self.calls_done, "cancel_requested": self.cancel.is_set(),
               "cancel_note": self.cancel_note, "route": self.route}
        if with_result and self.status != "running":
            out.update(result=self.result, error=self.error, http_status=self.http_status)
        return out


class JobLLM:
    """The active provider seen through one job: counts calls for the progress line and stops at a cancel. A provider
    whose call can be stopped (the Claude CLI window, an Anthropic stream) is stopped; any other in-flight call is left
    to finish at the provider, and its result is discarded (the job says so)."""

    def __init__(self, inner, job):
        self._inner, self._job = inner, job

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def expect_calls(self, task, n, label=None):
        with self._job.lock:
            self._job.expected[task] = {"n": n, "label": label}
            self._job.done_by_task[task] = 0

    def complete(self, task, system, payload, schema):
        import inspect
        job, inner = self._job, self._inner
        CALL_TAG.tag = job.id          # the ledger records which request each call belongs to
        if job.cancel.is_set():
            raise Cancelled("Cancelled before the next model call started.")
        job.begin(task)
        ok = False
        try:
            if "cancel" in inspect.signature(inner.complete).parameters:
                out = inner.complete(task, system, payload, schema, cancel=job.cancel)
            else:
                box = {}

                def call():
                    try:
                        box["out"] = inner.complete(task, system, payload, schema)
                    except BaseException as exc:       # noqa: BLE001 - re-raised in the job's thread below
                        box["exc"] = exc
                th = threading.Thread(target=call, daemon=True)
                th.start()
                while th.is_alive():
                    th.join(0.25)
                    if job.cancel.is_set() and th.is_alive():
                        job.cancel_note = (f"One call already sent to {getattr(inner, 'label', 'the provider')} could not "
                                           "be stopped; it may still finish and be billed by the provider. Its result "
                                           "is discarded.")
                        raise Cancelled("Cancelled while a model call was running.")
                if "exc" in box:
                    raise box["exc"]
                out = box["out"]
            ok = True
            return out
        finally:
            job.end(task, ok)


class LoopbackGuard:
    """ASGI guard: loopback peer, a loopback Host, a same-origin Origin, no proxy headers."""

    def __init__(self, app, port):
        self.app = app
        self.hosts = {f"127.0.0.1:{port}".encode(), f"localhost:{port}".encode()}
        self.origins = {b"http://" + h for h in self.hosts}

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            headers = scope.get("headers", [])
            peer = scope.get("client")
            try:
                local = bool(peer and ipaddress.ip_address(peer[0]).is_loopback)
            except ValueError:
                local = False
            hosts = [v for k, v in headers if k.lower() == b"host"]
            origins = [v for k, v in headers if k.lower() == b"origin"]
            forwarded = any(k.lower() == b"forwarded" or k.lower().startswith(b"x-forwarded-") for k, _ in headers)
            if not (local and not forwarded and len(hosts) == 1 and hosts[0].lower() in self.hosts
                    and all(o.lower() in self.origins for o in origins)):
                await send({"type": "http.response.start", "status": 403, "headers": [(b"content-type", b"text/plain")]})
                await send({"type": "http.response.body", "body": b"Forbidden"})
                return
        await self.app(scope, receive, send)


class BodyLimit:
    """ASGI guard: a request body over its limit gets 413 before the app sees it. The body is counted as it arrives,
    so a chunked body without Content-Length is limited too."""

    def __init__(self, app, limit=8 * 1024 * 1024):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit = self.limit

        async def refuse():
            await send({"type": "http.response.start", "status": 413, "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": b'{"detail": "The request is too large."}'})

        length = dict(scope.get("headers", [])).get(b"content-length")
        if length and length.isdigit() and int(length) > limit:
            return await refuse()
        chunks, size = [], 0
        while True:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                return
            size += len(msg.get("body", b""))
            if size > limit:
                return await refuse()
            chunks.append(msg)
            if not msg.get("more_body"):
                break
        queue = list(chunks)

        async def replay():         # the body as read, then the real connection (a response may wait for disconnect)
            return queue.pop(0) if queue else await receive()
        await self.app(scope, replay, send)


def load(data_path, english_path, model_path=None, *, use_model=True):
    """Catalogue, users and the scorer. Without a checkpoint the scorer is a labelled diagnostic formula."""
    data = json.loads(Path(data_path).read_text(encoding="utf-8"))
    rows, provenance = read_english_layer(english_path)
    catalog = build_catalog(data, rows)
    users = {int(u["user_id"]): u for u in data["users"]}
    item_cats = {int(i["item_id"]): list(i["categories"]) for i in data["items"]}
    model = None
    if use_model and model_path and Path(model_path).exists():
        from feedctrl.model import load_model
        model = load_model(model_path)

    def scorer(user_id):
        user = users[user_id]
        history = list(user["train"]) + list(user["request_history"])
        ids = sorted(item_cats)
        if model is not None:
            raw = model.score(history, ids)
        else:
            counts = Counter(c for i in history for c in item_cats.get(i, []))
            raw = [sum(counts[c] for c in item_cats[i]) + ((i * 17 + user_id * 7) % 19) / 100 for i in ids]
        return dict(zip(ids, raw))

    tests = {uid: int(u["test"][0]) for uid, u in users.items() if u.get("test")}
    return catalog, users, scorer, tests, provenance, model is not None




def create_app(*, data_path, english_path, model_path=None, provider="mock", model=None, effort=None,
               call_timeout=None, max_calls=None, use_model=True, server_info=None, replay_path=REPLAY,
               provider_http_client=None, claude_terminal=None, claude_executable=None):
    """``provider_http_client(timeout)``: tests only (run_app --fake-provider-api); the SDK clients of keys typed into
    the page then talk to a fake API instead of the network. ``claude_terminal``: a ClaudeTerminal (the dedicated tmux
    session the Claude CLI calls run in). ``claude_executable``: tests only, a fake Claude CLI command (a list)."""
    catalog, users, scorer, tests, provenance, trained = load(data_path, english_path, model_path, use_model=use_model)
    replay = json.loads(Path(replay_path).read_text(encoding="utf-8"))["arrivals"] if Path(replay_path).is_file() else []
    store = F.FeedStore(catalog, scorer=scorer, users=users, replay=replay, test_items=tests)
    ledger = Ledger(max_calls=max_calls)
    provider_error = None
    try:
        if provider in (None, "", "none"):
            llm, provider_error = None, "no model provider was set when the server started (start it with --provider)"
        else:
            llm = build_provider(provider, model=model, effort=effort, timeout=call_timeout,
                                 **({"executable": claude_executable, "terminal": claude_terminal} if provider == "claude-cli" else {}))
    except (ProviderError, ImportError) as exc:
        llm, provider_error = None, str(exc)
    app = FastAPI(title="Feed Control", docs_url=None, redoc_url=None, openapi_url=None)
    audit_path = os.environ.get("FEEDCTRL_REQUEST_LOG")
    if audit_path:       # an optional request log (method, path, status, JSON body) for auditing comparison runs
        audit_lock = threading.Lock()

        @app.middleware("http")
        async def audit(request, call_next):
            secret_path = request.url.path.startswith("/api/model-setup")
            body = await request.body() if request.method == "POST" and not secret_path else b""
            try:
                resp = await call_next(request)
            except Exception:              # a request that crashed is logged too (status 500), then re-raised
                with audit_lock, open(audit_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"t": time.time(), "method": request.method, "path": request.url.path,
                                        "query": str(request.url.query), "status": 500, "crashed": True}) + chr(10))
                raise
            try:
                parsed = json.loads(body) if body else None
            except ValueError:
                parsed = None
            rec = {"t": time.time(), "method": request.method, "path": request.url.path, "query": str(request.url.query),
                   "status": resp.status_code, "body": parsed}
            with audit_lock, open(audit_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + chr(10))
            return resp
    # The active model: the server's own provider, or one made from a key typed into the page (memory only).
    server_llm, server_error, server_cap = llm, provider_error, ledger.max_calls
    active = {"llm": llm, "error": provider_error, "source": "server" if llm else None, "gen": 1}
    setup_lock = threading.Lock()

    def cur():
        return active["llm"]

    def switch(**kw):       # every change of route gets a new route id, so a page showing the old route is refused
        active.update(**kw, gen=active["gen"] + 1)

    def route():
        llm = active["llm"]
        return f"{active['gen']}:{active['source'] or 'none'}:{llm.name if llm else 'none'}:{llm.model if llm else ''}"
    app.state.store, app.state.ledger, app.state.active = store, ledger, active
    app.state.llm = llm             # the server's own provider object (tests patch it)
    locks, locks_guard = {}, threading.Lock()   # one language request at a time per user (other users are not blocked)
    jobs, jobs_by_id = {}, {}                    # the newest job of each user; every job of this server by id

    def user_lock(user_id):
        with locks_guard:
            return locks.setdefault(user_id, threading.Lock())

    def err(exc):
        return JSONResponse({"detail": str(exc)}, status_code=getattr(exc, "status", 400))

    def guarded(fn):
        try:
            return fn()
        except F.FeedError as exc:
            return err(exc)
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            return JSONResponse({"detail": f"The request is not well formed ({type(exc).__name__}: {str(exc)[:120]}). Nothing was changed."},
                                status_code=400)

    def with_members(user_id, changes, job=None, held=False):
        """A new category in a chosen option or reading is classified like one in a request (needs the model)."""
        if not any(c.get("op") == "define" and not c.get("members") for c in changes):
            return changes
        llm = cur()
        if llm is None:
            raise F.FeedError("This reading makes a new category, and finding its members needs the language model.", 503)
        lock = user_lock(user_id)
        if not held and not lock.acquire(blocking=False):
            raise F.FeedError("A language request for this user is already running. Wait for it to finish.", 409)
        try:
            calls = []
            out = L.fill_members(store, JobLLM(llm, job) if job else llm, ledger, user_id, changes, calls)
            if job is not None and job.cancel.is_set():
                raise Cancelled("Cancelled.")
            return out
        finally:
            if not held:
                lock.release()

    def start_job(user_id, kind, request, work, lock=None):
        """Run ``work(job)`` in a background thread; the page polls /api/job. ``lock``: the user's language lock, already
        held by the caller and released when the job ends."""
        job = Job(user_id, kind, request, route())
        jobs[user_id] = jobs_by_id[job.id] = job
        if len(jobs_by_id) > 500:
            for old in [k for k, j in list(jobs_by_id.items()) if j.status != "running"][:100]:
                jobs_by_id.pop(old, None)

        def body():
            try:
                res = work(job)
                if isinstance(res, JSONResponse):
                    job.http_status, job.error = res.status_code, json.loads(res.body).get("detail")
                    job.status = "failed"
                else:
                    job.result, job.http_status, job.status = res, 200, "done"
            except Cancelled:
                job.status, job.http_status = "cancelled", 499
                ok = job.calls_done - job.calls_failed
                job.error = ("Cancelled. Nothing was changed: no draft was made or revised"
                             + (f" ({ok} model call{'s' if ok != 1 else ''} had finished before the cancel)." if ok else "."))
            except Exception as exc:          # noqa: BLE001 - a crash is reported, never hidden
                job.status, job.http_status = "failed", 500
                job.error = f"The request failed unexpectedly ({type(exc).__name__}). Nothing was changed."
            finally:
                job.finished = time.time()
                if lock is not None:
                    lock.release()
        threading.Thread(target=body, name=f"job-{job.id}", daemon=True).start()
        return job

    def no_media(changes):
        """New items are a title and a description only: any file or media field is refused."""
        for c in changes or []:
            item = c.get("item") if isinstance(c, dict) else None
            if isinstance(item, dict) and item.get("media") is not None:
                raise F.FeedError("A new item is a title and a description only; files are not supported.")
        return changes

    def uid(body):
        try:
            return int(body.get("user_id"))
        except (TypeError, ValueError):
            raise F.FeedError("A user is required.") from None

    @app.get("/api/status")
    def status():
        llm = cur()
        info = llm.describe() if llm else {"provider": provider, "model": model, "is_ai": False}
        info.pop("base_url", None) if active["source"] == "page" else None
        info["effort_note"] = getattr(llm, "effort_note", None) or (
            "Set when the server started (--effort); sent with each Claude CLI call." if llm is not None
            and llm.name == "claude-cli" else None)
        return {"users": len(users), "catalogue": len(catalog), "ranker": "trained SASRec (seed 42)" if trained else "diagnostic formula (no checkpoint)",
                "text": provenance.get("label") or "English text layer", "provider": {**info, "error": active["error"],
                "source": active["source"], "effort": getattr(llm, "effort", None), "calls": len(ledger.calls), "spent_usd": ledger.total(),
                "spent_usd_known": round(sum(c.get("cost_usd") or 0 for c in ledger.calls if c.get("cost_known") is not False), 6),
                "failed_calls_cost_unknown": sum(1 for c in ledger.calls if c.get("cost_known") is False),
                "max_calls": ledger.max_calls, "call_timeout_s": call_timeout, "route": route()},
                "replay_arrivals": len(replay), "limits": {
                    "min_value": str(F.MIN_VALUE), "max_value": str(F.MAX_VALUE), "max_position": F.MAX_POSITION, "feed_size": F.FEED_SIZE},
                "server": server_info, "request_log": bool(audit_path),
                "model_setup": {"models": PAGE_MODELS, "max_calls_per_key": PAGE_KEY_MAX_CALLS,
                                "test_transport": provider_http_client is not None,
                                "server_default": server_llm.describe() if server_llm else None}}

    def page_provider(kind, key, model_name, effort=None):
        """A provider for a key typed into the page: no SDK retry and no server-side model fallback (a paid request is
        never re-sent silently), and exactly the effort the person chose (None: no effort field is sent)."""
        timeout = call_timeout or no_limit_timeout()     # no limit on how long a model takes; connect errors still show
        client = provider_http_client(timeout) if provider_http_client else None
        if kind == "anthropic":
            prov = AnthropicProvider(key, model=model_name, http_client=client, timeout=timeout, max_retries=0,
                                     fallback=False)
        else:     # always the official OpenAI endpoint: a page key is never sent to another server
            prov = OpenAICompatibleProvider(key, model=model_name, base_url="https://api.openai.com/v1", http_client=client,
                                            timeout=timeout, max_retries=0)
            prov.responses_for_max = False      # the efforts offered were accepted by Chat Completions itself
        prov.effort = effort
        prov.label = {"anthropic": "Anthropic API (your key)", "openai": "OpenAI API (your key)"}[kind]
        return prov

    def model_options(prov, kind):
        """What the chosen model supports, asked of the provider without generating text (see llm_providers)."""
        info = page_metadata(prov, kind, lambda models: models.retrieve(prov.model))     # 404: not offered to this key
        if kind == "anthropic":
            return anthropic_model_options(info)
        out = openai_effort_probe(prov._client, prov.model)
        if out.get("error"):
            raise ProviderError(out["error"])
        return out

    def page_metadata(prov, kind, fetch):
        """Fetch official provider metadata without making a generation request."""
        who = {"anthropic": "The Anthropic API", "openai": "The OpenAI API"}[kind]
        try:
            return fetch(prov._client.models)
        except Exception as exc:    # the SDK's own error classes; the words never include the key
            name = type(exc).__name__
            status = getattr(exc, "status_code", None)
            if "Timeout" in name:
                raise ProviderError(timeout_words(who, prov.timeout)) from None
            if status is not None:
                from feedctrl.llm_providers import _status_words, _scrub
                msg = _scrub(getattr(exc, "message", ""), prov._secret)
                raise ProviderError(_status_words(who, status, msg, getattr(exc, "code", None))
                                    or f"{who} answered {status}: {msg}") from None
            raise ProviderError(f"Could not reach {who[4:]}: {name}. Check the internet connection and try again.") from None

    @app.post("/api/model-setup/models")
    def discover_page_models(body: dict = Body(...)):
        """List model IDs visible to this API key without making a generation request."""
        def run():
            kind = str(body.get("provider") or "")
            key = body.pop("api_key", None)
            if kind not in PAGE_MODELS:
                raise F.FeedError("Choose OpenAI or Anthropic.")
            try:
                prov = page_provider(kind, check_key_for(kind, key if isinstance(key, str) else ""), PAGE_MODELS[kind][0])
                try:
                    # Iterating the SDK page fetches every page (Anthropic: has_more/after_id), so the list is complete.
                    rows = page_metadata(prov, kind, lambda models: list(models.list()))
                finally:
                    prov._client.close()
            except ProviderError as exc:
                raise F.FeedError(str(exc), 400) from None
            ids = sorted({row.id for row in rows})
            if kind == "anthropic":     # the list carries each model's reported capabilities
                why = {row.id: anthropic_model_options(row)["draft"] for row in rows}
            else:
                why = {m: draft_support(kind, m) for m in ids}
            cannot = {m: w for m, w in why.items() if w}
            return {"models": ids, "cannot_draft": cannot, "usable": [m for m in ids if m not in cannot]}
        return guarded(run)

    @app.post("/api/model-setup/options")
    def page_model_options(body: dict = Body(...)):
        """The effort levels the chosen model supports, from the provider (metadata or a refused probe; no text)."""
        def run():
            kind = str(body.get("provider") or "")
            key = body.pop("api_key", None)
            model_name = str(body.get("model") or "")
            if kind not in PAGE_MODELS:
                raise F.FeedError("Choose OpenAI or Anthropic.")
            if not re.fullmatch(r"[A-Za-z0-9._:\-]{1,200}", model_name):
                raise F.FeedError("Invalid model ID.")
            try:
                prov = page_provider(kind, check_key_for(kind, key if isinstance(key, str) else ""), model_name)
                try:
                    out = model_options(prov, kind)
                finally:
                    prov._client.close()
            except ProviderError as exc:
                raise F.FeedError(str(exc), 400) from None
            return {"model": model_name, **out}
        return guarded(run)

    @app.post("/api/model-setup")
    def model_setup(body: dict = Body(...)):
        """Use the person's own key for language requests. The key stays in this process's memory only."""
        def run():
            kind = str(body.get("provider") or "")
            key = body.get("api_key")
            body["api_key"] = None
            if kind not in PAGE_MODELS:
                raise F.FeedError("Choose OpenAI or Anthropic.")
            model_name = str(body.get("model") or PAGE_MODELS[kind][0])
            effort = body.get("effort") or None
            if not re.fullmatch(r"[A-Za-z0-9._:\-]{1,200}", model_name):
                raise F.FeedError("Invalid model ID.")
            if effort is not None and effort not in EFFORT_LEVELS:
                raise F.FeedError("Invalid effort.")
            if why := draft_support(kind, model_name):     # known from the provider's documentation: nothing is sent
                raise F.FeedError(f"{model_name} cannot draft feed changes ({why}). Nothing was sent. Choose another model.")
            if any(user_lock(u).locked() for u in list(locks)):
                raise F.FeedError("A language request is running. Wait for it to finish, then change the model.", 409)
            try:
                key = check_key_for(kind, key if isinstance(key, str) else "")
                prov = page_provider(kind, key, model_name, effort)
                opts = model_options(prov, kind)      # checked again here: the page's word is never trusted
            except ProviderError as exc:
                raise F.FeedError(str(exc), 400) from None
            finally:
                key = None
            problem = None
            if opts["draft"]:
                problem = (f"{model_name} cannot draft feed changes ({opts['draft']}). Nothing was sent. "
                           "Choose another model.")
            elif effort is None and opts["efforts"]:
                problem = f"Choose an effort for {model_name} ({', '.join(opts['efforts'])})."
            elif effort is not None and effort not in opts["efforts"]:
                problem = (f"{model_name} does not accept effort {effort} "
                           + (f"(it accepts {', '.join(opts['efforts'])})." if opts["efforts"] else
                              "(it takes no effort setting).") + " Nothing was activated.")
            if problem:
                prov._client.close()
                raise F.FeedError(problem)
            prov.effort_note = opts["note"]
            with setup_lock:
                switch(llm=prov, error=None, source="page")
                ledger.max_calls = None          # no project call cap: the provider's own limits apply
            return status()
        return guarded(run)

    @app.post("/api/model-setup/clear")
    def model_setup_clear(body: dict = Body(default={})):
        """Forget the page key; the server's own provider (if any) is used again."""
        with setup_lock:
            if any(user_lock(u).locked() for u in list(locks)):
                return JSONResponse({"detail": "A language request is running. Wait for it to finish."}, status_code=409)
            switch(llm=server_llm, error=server_error, source="server" if server_llm else None)
            ledger.max_calls = server_cap
        return status()

    @app.get("/api/terminal")
    def terminal_status():
        """Read-only status of the dedicated headless Claude terminal (this one tmux session only; no pane contents)."""
        if claude_terminal is None:
            return {"configured": False, "session": None, "ready": False,
                    "blocker": "This server was started without --claude-terminal, so Claude CLI calls do not run in a "
                               "dedicated tmux session."}
        exe = server_llm.prefix if server_llm is not None and server_llm.name == "claude-cli" else None
        return {"configured": True, "cli_route": exe is not None, **claude_terminal.status(claude_exe=exe)}

    @app.get("/api/users")
    def users_list():
        return [{"user_id": u, "history": len(r["train"]) + len(r["request_history"])} for u, r in sorted(users.items())]

    @app.get("/api/state")
    def state(user_id: int = Query(ge=0)):
        def run():
            s = store.state(user_id)
            s["language_running"] = user_lock(user_id).locked()
            j = jobs.get(user_id)
            s["job"] = j.view(with_result=False) if j else None
            return s
        return guarded(run)

    @app.get("/api/ranking")
    def ranking(user_id: int = Query(ge=0), draft_id: str = "", side: str = "applied", offset: int = Query(default=0, ge=0),
                limit: int = Query(default=50, ge=1, le=500), find: str = ""):
        return guarded(lambda: store.ranking(user_id, draft_id=draft_id or None, side=side, offset=offset, limit=limit,
                                             find=find or None))

    @app.get("/api/day-one")
    def day_one(user_id: int = Query(ge=0)):
        return guarded(lambda: store.day_one(user_id))

    @app.get("/api/search")
    def search(user_id: int = Query(ge=0), q: str = "", kinds: str = "", limit: int = Query(default=40, le=500), draft_id: str = ""):
        return guarded(lambda: store.search(user_id, q, limit=limit, kinds=[k for k in kinds.split(",") if k] or None,
                                            draft_id=draft_id or None))

    @app.post("/api/draft")
    def draft(body: dict = Body(...)):
        box = {}

        def run():
            changes = list(body.get("changes") or [])
            if not changes and not body.get("alternative_of") and not body.get("from_question"):
                raise F.FeedError("Choose at least one change.")
            user_id = uid(body)
            alt_of = body.get("alternative_of")
            if alt_of:     # "Use this reading instead": the model's own other reading (by index) replaces its draft
                _, orig = store.draft(user_id, str(alt_of))
                if orig["used"]:
                    raise F.FeedError("That draft is no longer open.", 409)
                if orig.get("source") != "model":
                    raise F.FeedError("Only a model draft has other readings.", 400)
                alts = orig.get("alternatives") or []
                news = [c["item"]["item_id"] for c in orig["changes"] if c["op"] == "add_item"]

                def rebind(e):          # the original draft's new item N is the reading's new item N
                    e = {k: v for k, v in e.items() if k not in ("define_id", "new_item")}
                    if e.get("item_id") in news:
                        e["item_id"] = f"new:{news.index(e['item_id']) + 1}"
                    return e
                try:
                    chosen = alts[int(body.get("alternative_index"))]
                except (TypeError, ValueError, IndexError):
                    raise F.FeedError("Choose one of the readings the model offered.", 400) from None
                if "summary" in body and body.get("summary") != chosen.get("summary") or \
                        body.get("draft_rev") is not None and str(body.get("draft_rev")) != str(orig.get("rev", 0)):
                    raise F.FeedError("The draft's other readings changed after this page showed them (perhaps in another "
                                      "tab). Nothing changed; the page now shows the current ones.", 409)
                changes = with_members(user_id, [{**c, "source": "model"} for c in chosen.get("changes") or []], job=box.get("job"))
                body["summary"] = chosen.get("summary")
                labels = {c.get("label") for c in chosen.get("changes") or [] if c.get("op") == "define"}
                fits = lambda e: not (isinstance(e.get("target"), dict) and e["target"].get("kind") == "custom"
                                      and e["target"].get("value") not in labels | set(store.user(user_id).custom))
                kept = [rebind(e) for e in orig.get("expect") or [] if fits(e)]
                dropped = len(orig.get("expect") or []) - len(kept)
                d = store.new_draft(user_id, changes, source="model", request=" · follow-ups: ".join(
                                        filter(None, [orig.get("request"), ", ".join(orig.get("followups") or [])])),
                                    notes=[f"Other reading of the model: {body.get('summary') or ''}".strip()]
                                    + ([f"{dropped} check(s) of the first reading name a category this reading does not "
                                        "make, so they are not listed."] if dropped else []),
                                    calls=list(orig.get("calls") or []), base_version=orig["base_version"],
                                    expect=kept, parent=str(alt_of))
                store.user(user_id).latest_draft = d["draft_id"]
                return d
            u = store.user(user_id)
            if body.get("from_question") and not u.pending_question:
                raise F.FeedError("That question was already answered (perhaps in another tab). Nothing changed.", 409)
            if body.get("from_question") and u.pending_question:   # a choice the model offered with its question (by index)
                try:
                    chosen = (u.pending_question.get("alternatives") or [])[int(body.get("alternative_index"))]
                except (TypeError, ValueError, IndexError):
                    raise F.FeedError("Choose one of the options the model offered.", 400) from None
                if "summary" in body and body.get("summary") != chosen.get("summary") or \
                        body.get("question_id") is not None and body.get("question_id") != u.pending_question.get("id"):
                    raise F.FeedError("The model's question changed after this page showed it (perhaps in another tab). "
                                      "Nothing changed; the page now shows the current question.", 409)
                if not chosen.get("changes"):     # "just explain": nothing to draft; the answer stays on the page
                    msg = u.pending_question.get("reply")
                    u.pending_question = None
                    return {"draft": None, "message": f"{chosen.get('summary') or 'Nothing changed.'} {msg or ''}".strip()}
                changes = with_members(user_id, [{**c, "source": "model"} for c in chosen.get("changes") or []], job=box.get("job"))
                body["summary"] = chosen.get("summary")
                prev = u.latest_draft if u.latest_draft in u.drafts and not u.drafts[u.latest_draft]["used"] else None
                d = store.new_draft(user_id, changes, source="model", request=u.pending_question.get("request"), parent=prev,
                                    notes=[f"Chosen from the model's options: {body.get('summary') or ''}".strip()], calls=[],
                                    base_version=u.pending_question.get("version"))
                u.pending_question = None
                u.latest_draft = d["draft_id"]
                return d
            for c in changes:
                c["source"] = "manual"
            return store.new_draft(user_id, no_media(changes), source="manual")
        if body.get("background") and (body.get("alternative_of") or body.get("from_question")):
            # a reading or option may make a new category, whose members need model calls: run it as a job
            got = guarded(lambda: uid(body))
            if isinstance(got, JSONResponse):
                return got
            if user_lock(got).locked():
                return err(F.FeedError("A language request for this user is already running. Wait for it to finish.", 409))

            def work(job):
                box["job"] = job
                return guarded(run)
            job = start_job(got, "reading", str(body.get("summary") or "another reading"), work)
            return JSONResponse({"job": job.view(with_result=False)}, status_code=202)
        return guarded(run)

    @app.post("/api/propose")
    def propose(body: dict = Body(...)):
        job_box = {}

        def run():
            if body.get("route") is not None and body.get("route") != route():
                raise F.FeedError("The model route changed after this page showed it (perhaps in another tab). Nothing "
                                  "was sent to any model; check Model setup, then draft again.", 409)
            llm = cur()
            if llm is None:
                raise F.FeedError("No language model is set up. Choose OpenAI or Anthropic in Model setup at the top and "
                                  "enter your API key, or use the manual controls (By hand: they make the same changes without a "
                                  "model).", 503)
            user_id = uid(body)
            draft_id = body.get("draft_id")
            current, seen_rev = None, None
            if draft_id:
                _, current = store.draft(user_id, draft_id)
                seen_rev = current.get("rev", 0)          # the draft the model reads; a change meanwhile refuses the revision
                if body.get("draft_rev") is not None and str(body.get("draft_rev")) != str(seen_rev):
                    raise F.FeedError("This draft was changed after this page showed it (perhaps in another tab). Nothing "
                                      "was sent to the model; the page now shows the draft as it is.", 409)
                store.check_revisable(store.user(user_id), current)     # before any model call (D5, D8)
            if body.get("media") is not None:
                raise F.FeedError("A new item is a title and a description only; files are not supported.")
            n0, usd0, t0 = len(ledger.calls), ledger.total(), time.time()
            tagger = job_box.get("job") or Job(None, "sync", "", "")    # only this request's calls are counted

            def spent():
                new = [c for c in ledger.calls[n0:] if c.get("request_tag") == tagger.id]
                known = [c for c in new if c.get("cost_known") is not False]
                return {"calls_this_request": len(new), "cost_usd_this_request": round(sum(c.get("cost_usd") or 0 for c in known), 4),
                        "calls_cost_unknown": len(new) - len(known), "elapsed_s": round(time.time() - t0, 1)}

            def cost_words(s):
                w = f"{s['calls_this_request']} model call{'s' if s['calls_this_request'] != 1 else ''}"
                if s["calls_cost_unknown"] == s["calls_this_request"]:
                    return w + f" (failed; cost unknown), {s['elapsed_s']:.0f} s"
                w += f", about ${s['cost_usd_this_request']:.2f}" if s["calls_this_request"] > s["calls_cost_unknown"] else ""
                w += (f", of which {s['calls_cost_unknown']} failed (cost unknown)"
                      if s["calls_cost_unknown"] else "")
                return w + f", {s['elapsed_s']:.0f} s"
            lock = user_lock(user_id)
            held = job_box.get("held")          # a background job: the request handler took the lock for it
            if not held and not lock.acquire(blocking=False):
                raise F.FeedError("A language request for this user is already running. Wait for it to finish.", 409)
            job = job_box.get("job")
            try:
                u = store.user(user_id)
                context = [t for t in (body.get("context") or []) if isinstance(t, dict)][-4:]
                if not context and u.pending_question and body.get("answer") is True:   # only when the person answers it
                    context = [u.pending_question]       # the model's open question, kept on the server
                started_version = u.version          # the feed the request is about (a change meanwhile makes it stale)
                t_start = time.time()
                u.last_language_error = None
                try:
                    changes, info = L.propose(store, JobLLM(llm, job or tagger), ledger, user_id, body.get("request"),
                                              draft=current, context=context)
                    if job is not None and job.cancel.is_set():
                        raise Cancelled("Cancelled after the last model call: its reply is discarded.")
                    if info.get("message") and re.search(r"(?i)\bupload", info["message"]):
                        info["message"] = (info["message"].rstrip() + "\n\n[App correction: this app has no upload; a new "
                                           "item is its title and description only.]")
                except F.FeedError as exc:
                    s = spent()
                    exc.args = (f"{exc} ({cost_words(s)})",) + exc.args[1:]
                    u.last_language_error = str(exc)
                    raise
            finally:
                if not held:
                    lock.release()
            if changes is None:
                if info.get("message") and info.get("status") != "needs_input":   # every answer without a draft (not a question), before it is kept
                    info["message"] = info["message"].rstrip() + (
                        "\n\n[App note: this reply changed nothing in the open draft or your feed; the app keeps no check or "
                        "rule from it and will not warn you later.]" if current else
                        "\n\n[App note: no draft was made, so nothing changed; the app keeps no check or rule from this "
                        "reply and will not warn you later.]")
                u.pending_question = ({"id": secrets.token_hex(6), "request": "\n".join(filter(None, [(context[-1]["request"] if context else ""), str(body.get("request"))])),
                                       "reply": info.get("message"), "alternatives": info.get("alternatives"), "status": info.get("status"),
                                       "version": started_version}
                                      if info.get("status") == "needs_input" or info.get("alternatives") else None)
                # a reply without a draft that offers readings keeps them, so the page can offer them (review D3)
                return {"draft": None, **info, **spent()}
            if current:
                # A follow-up revises the same draft: only the named parts change; every other change is kept. The
                # whole revision is one step: if any part fails, the draft is left exactly as it was.
                def meta(cur):
                    # The revision's message, assumptions and other readings replace the earlier ones (they described
                    # the draft before the revision); the earlier requests stay listed.
                    cur["calls"] = cur["calls"] + info["calls"]
                    cur["assumptions"] = list(info["assumptions"])
                    cur["notes"] = ([info["message"]] if info.get("message") else []) + info.get("checks", [])
                    cur["alternatives"] = list(info["alternatives"])
                    cur["expect"] = F.bind_expect(cur, info.get("expect"))
                    cur.setdefault("followups", []).append(body.get("request"))
                edits, removes, _ = info.get("revision") or L.revision_args(info)
                try:
                    d = store.revise_draft(user_id, draft_id, edits=edits, removes=removes,
                                           add=changes or None, meta=meta, expect_rev=seen_rev)
                except F.FeedError as exc:
                    s = spent()
                    raise F.FeedError(f"The model's revision could not be made ({exc}). The draft was left as it was. "
                                      f"({cost_words(s)})",
                                      getattr(exc, "status", 409)) from exc
                u.pending_question = None
            else:
                u.pending_question = None
                said = str(body.get("request") or "")
                if context and context[-1].get("request"):
                    said = f"{context[-1]['request']} · answer: {said}"
                d = store.new_draft(user_id, changes, source="model", request=said,
                                    assumptions=info["assumptions"], alternatives=info["alternatives"],
                                    notes=([info["message"]] if info.get("message") else []) + info.get("checks", []), calls=info["calls"],
                                    proposal=info.get("proposal"), base_version=started_version, expect=info.get("expect"))
            _, dd = store.draft(user_id, d["draft_id"])
            names = {c["id"]: c["text"] for c in list(store.user(user_id).changes) + list(dd["changes"])}

            def named(t):
                for cid, txt in names.items():
                    t = t.replace(f"'{cid}'", f"'{txt}'").replace(cid, f"'{txt}'")
                return t
            dd["notes"] = [named(n) for n in dd["notes"]]
            dd["assumptions"] = [named(a) for a in dd["assumptions"]]
            if any(c.get("suggest_remember") and not c.get("remember") for c in dd["changes"]):
                note = ("Nothing is saved to memory unless you tick \"Save as a lasting preference\" on a change: the model "
                        "only suggests it, whatever its words say.")
                if note not in dd["notes"]:
                    dd["notes"] = list(dd["notes"]) + [note]
            dd["elapsed_s"] = round(time.time() - t_start, 1)
            dd["words_rev"] = dd.get("rev", 0)          # the model's words describe this revision of the draft
            d["elapsed_s"], d["words_rev"], d["notes"], d["assumptions"] = dd["elapsed_s"], dd["words_rev"], dd["notes"], dd["assumptions"]
            d.update(spent())                   # this reply's own calls, cost and time (also for a follow-up)
            store.user(user_id).latest_draft = d["draft_id"]
            return {"draft": d, "status": "draft", "message": named(info.get("message") or ""), "calls": info["calls"], **spent()}
        if body.get("background"):
            # The page's way: the request runs as a job and the page polls it (progress, cancel; a reload resumes the
            # job and never sends the request again). Checks that need no model run here first.
            def pre():
                if body.get("route") is not None and body.get("route") != route():
                    raise F.FeedError("The model route changed after this page showed it (perhaps in another tab). Nothing "
                                      "was sent to any model; check Model setup, then draft again.", 409)
                if cur() is None:
                    raise F.FeedError("No language model is set up. Choose a route in Model setup at the top, or use the "
                                      "manual controls.", 503)
                user_id = uid(body)
                text = str(body.get("request") or "").strip()
                if not text:
                    raise F.FeedError("Type what you want to change, for example: 'more cooking videos, but not the spicy ones'.")
                if len(text) > L.MAX_REQUEST:
                    raise F.FeedError(f"The request is longer than {L.MAX_REQUEST:,} characters. Split it into steps.")
                if body.get("draft_id"):
                    _, current = store.draft(user_id, body.get("draft_id"))
                    if body.get("draft_rev") is not None and str(body.get("draft_rev")) != str(current.get("rev", 0)):
                        raise F.FeedError("This draft was changed after this page showed it (perhaps in another tab). Nothing "
                                          "was sent to the model; the page now shows the draft as it is.", 409)
                    store.check_revisable(store.user(user_id), current)
                return user_id
            got = guarded(pre)
            if isinstance(got, JSONResponse):
                return got
            lock = user_lock(got)
            if not lock.acquire(blocking=False):
                return err(F.FeedError("A language request for this user is already running. Wait for it to finish.", 409))
            job_box["held"] = True

            def work(job):
                job_box["job"] = job
                return guarded(run)
            job = start_job(got, "request", body.get("request"), work, lock=lock)
            return JSONResponse({"job": job.view(with_result=False)}, status_code=202)
        return guarded(run)

    @app.get("/api/job")
    def job_status(user_id: int = Query(ge=0), job_id: str = ""):
        """A background request: progress while it runs, then its result (the same reply /api/propose gives)."""
        j = jobs_by_id.get(job_id) if job_id else jobs.get(user_id)
        if j is None or j.user_id != user_id:
            return JSONResponse({"detail": "That request is not known to this server (it may have been restarted). Nothing "
                                           "was changed by it."}, status_code=404)
        return j.view()

    @app.post("/api/job/cancel")
    def job_cancel(body: dict = Body(...)):
        """Stop a running request: no further model call starts and a running Claude CLI window or Anthropic stream is
        closed. Nothing of the request is kept (no draft is made or revised)."""
        def run():
            user_id = uid(body)
            j = jobs_by_id.get(str(body.get("job_id") or ""))
            if j is None or j.user_id != user_id:
                raise F.FeedError("That request is not known to this server.", 404)
            if j.status == "running":
                j.cancel.set()
            return j.view(with_result=j.status != "running")
        return guarded(run)

    @app.post("/api/draft/edit")
    def edit(body: dict = Body(...)):
        def run():
            add = body.get("add")
            if add:
                for c in add:
                    c["source"] = "manual"
                no_media(add)
            vals = body.get("values")
            if isinstance(vals, dict) and isinstance(vals.get("item"), dict) and "media" in vals["item"]:
                no_media([{"item": vals["item"]}])
            return store.edit_draft(uid(body), str(body.get("draft_id")), change_id=body.get("change_id"),
                                    values=body.get("values"), remove=body.get("remove"), add=add)
        return guarded(run)

    @app.get("/api/draft")
    def get_draft(user_id: int = Query(ge=0), draft_id: str = ""):
        return guarded(lambda: store.preview(user_id, draft_id))

    @app.post("/api/draft/open")
    def open_draft(body: dict = Body(...)):
        """The page now shows this (open) draft: a reload shows it again."""
        def run():
            user_id = uid(body)
            u, d = store.draft(user_id, str(body.get("draft_id")))
            if d["used"]:
                raise F.FeedError("That draft is no longer open.", 409)
            u.latest_draft = d["draft_id"]
            return store.preview(user_id, d["draft_id"])
        return guarded(run)

    @app.post("/api/draft/discard")
    def discard(body: dict = Body(...)):
        return guarded(lambda: store.discard(uid(body), str(body.get("draft_id")), body.get("draft_rev")))

    @app.post("/api/question/clear")
    def clear_question(body: dict = Body(...)):
        def run():
            store.user(uid(body)).pending_question = None
            return {"cleared": True}
        return guarded(run)

    @app.post("/api/draft/rebase")
    def rebase(body: dict = Body(...)):
        return guarded(lambda: store.rebase(uid(body), str(body.get("draft_id"))))

    @app.post("/api/apply")
    def apply(body: dict = Body(...)):
        return guarded(lambda: store.apply(uid(body), str(body.get("draft_id")), rev=body.get("draft_rev"), expect=body.get("expect"),
                                           forget=body.get("forget")))

    @app.post("/api/undo")
    def undo(body: dict = Body(...)):
        return guarded(lambda: store.undo(uid(body), expect=body.get("expect")))

    @app.post("/api/reset")
    def reset(body: dict = Body(...)):
        return guarded(lambda: store.reset(uid(body), memory=bool(body.get("memory")), expect=body.get("expect"),
                                           clear_history=body.get("clear_history") is True))

    @app.post("/api/change/remove")
    def remove(body: dict = Body(...)):
        return guarded(lambda: store.remove_change(uid(body), str(body.get("change_id")), expect=body.get("expect")))

    @app.post("/api/dials")
    def dials(body: dict = Body(...)):
        return guarded(lambda: store.set_dials(uid(body), body.get("dials") or {}, expect=body.get("expect")))

    @app.post("/api/memory")
    def memory(body: dict = Body(...)):
        return guarded(lambda: store.edit_memory(uid(body), body.get("memory_id"), note=body.get("note"),
                                                 delete=bool(body.get("delete")), reset=bool(body.get("reset")),
                                                 expect=body.get("expect")))

    @app.post("/api/replay")
    def replay_next(body: dict = Body(...)):
        return guarded(lambda: store.replay_next(uid(body), expect=body.get("expect")))

    @app.get("/api/results")
    def results(user_id: int = Query(ge=0), draft_id: str = "", draft_rev: int | None = None):
        return guarded(lambda: {"live": R.live(store, user_id, draft_id or None, draft_rev), "comparison": R.paper_comparison()})

    @app.get("/api/calls")
    def calls(all: int = 0):
        """The model call ledger: the last 200 calls, or every call with ?all=1 (for audits)."""
        known = round(sum(c.get("cost_usd") or 0 for c in ledger.calls if c.get("cost_known") is not False), 6)
        return {"total_usd": ledger.total(), "total_usd_known": known,
                "note": "total_usd includes the reserved estimate of failed calls (their real cost is unknown)",
                "count": len(ledger.calls), "calls": ledger.calls if all else ledger.calls[-200:]}

    if provider_http_client is not None:
        @app.get("/api/test/outbound")
        def test_outbound():
            """TEST MODE only (--fake-provider-api): the fields of the requests sent to the fake provider API, never a
            key, so a browser test can check what was actually sent."""
            from feedctrl.fake_provider_api import OUTBOUND
            return {"requests": OUTBOUND[-100:]}

    dist = ROOT / "web" / "dist"
    if (dist / "index.html").is_file():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/")
        def index():
            return FileResponse(dist / "index.html", headers={"cache-control": "no-store"})
    return app
