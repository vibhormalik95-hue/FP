"""Model providers for the language controls (bring your own key).

Every provider exposes one method, ``complete(task, system, payload, schema)``,
which returns ``(data, call)``: the parsed JSON object that matches ``schema``
and a call record (provider, model, latency, tokens, cost). Keys are held only
in the provider object in process memory. They are never written to disk,
logged, returned by the API or put into an exception message.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlsplit

# USD per million tokens (input, output). Anthropic first-party list prices as of
# November 2026; OpenAI entries are rough defaults and are labelled estimates.
PRICES = {
    "claude-fable-5-2": (8.0, 40.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}
ANTHROPIC_MODELS = ["claude-sonnet-5-5", "claude-opus-5-5", "claude-fable-5-2", "claude-haiku-5-5"]
DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-5-5"
DEFAULT_OPENAI_MODEL = "gpt-5-mini"
DEFAULT_EFFORT = "low"
OPENAI_EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max")
OPENAI_REASONING_MODELS = r"^(gpt-([5-9]|\d\d)|o\d)"
CALL_TIMEOUT_S = 120
OLLAMA_BASE_URL = "http://127.0.0.1:11434/v1"
LOCAL_MAX_TOKENS = 2048


class ProviderError(Exception):
    """A provider failed. The message never contains a key."""


CALL_TAG = threading.local()     # the request a model call belongs to (set by the app's job wrapper, per thread)


class Cancelled(Exception):
    """The person cancelled the request: no further model call starts, an in-flight Claude CLI window is closed and an
    in-flight Anthropic stream is closed. Not a ProviderError, so it is never reported as a model failure."""


def no_limit_timeout(connect=30.0):
    """The HTTP timeout of a page key's client: no limit on how long the model takes (no read or write cut-off), but a
    connection that cannot be opened is reported after ``connect`` seconds (a lost network, not a slow model)."""
    import httpx
    return httpx.Timeout(None, connect=connect, pool=connect)


CONTEXT_WORDS = re.compile(r"(?i)prompt is too long|context (window|length)|maximum context|too many (input )?tokens|"
                           r"exceeds? the (model.s )?(context|maximum)|context_length_exceeded|input is too long")


def context_words(who, raw):
    """Explicit words for a request that does not fit the model's context window (None: not that error)."""
    if raw and CONTEXT_WORDS.search(str(raw)):
        return (f"{who}: the request together with the feed evidence is longer than the model's context window "
                f"({_scrub(str(raw), None)[:160]}). Nothing was changed. Split the request into smaller steps.")
    return None


def _scrub(text, secret):
    text = str(text)
    if secret:
        text = text.replace(secret, "[key]")
    return re.sub(r"(sk-[A-Za-z0-9_\-]{6})[A-Za-z0-9_\-]+", r"\1…", text)[:600]


KEY_PREFIX = {"anthropic": "sk-ant-", "openai": "sk-"}
PROVIDER_WORDS = {"anthropic": "Anthropic", "openai": "OpenAI"}


def check_key_for(provider, key):
    """A key typed into the page goes only to its own provider: an Anthropic key (sk-ant-...) is never sent to
    OpenAI and an OpenAI key (sk-...) never to Anthropic. Raises ProviderError (the message never holds the key)."""
    key = (key or "").strip()
    if provider not in KEY_PREFIX:
        raise ProviderError("Choose OpenAI or Anthropic.")
    if not key:
        raise ProviderError(f"Enter your {PROVIDER_WORDS[provider]} API key.")
    if any(ch.isspace() for ch in key) or len(key) > 400:
        raise ProviderError("The key has spaces or line breaks in it, or is too long. Paste the key alone.")
    looks_anthropic = key.startswith(KEY_PREFIX["anthropic"])
    if provider == "openai" and looks_anthropic:
        raise ProviderError("This looks like an Anthropic key (it starts with sk-ant-). It was not sent anywhere. "
                            "Choose Anthropic, or paste an OpenAI key.")
    if provider == "anthropic" and not looks_anthropic:
        raise ProviderError("Anthropic keys start with sk-ant-. This key was not sent anywhere. Paste an Anthropic key, "
                            "or choose OpenAI if it is an OpenAI key.")
    if provider == "openai" and not key.startswith(KEY_PREFIX["openai"]):
        raise ProviderError("OpenAI keys start with sk-. This key was not sent anywhere. Paste an OpenAI key.")
    return key


def _status_words(who, status, message, code=None):
    """Actionable words for a rejected key, a used-up quota, rate limits and overloads (None: no special words)."""
    low = f"{message} {code or ''}".lower()
    if status == 401:
        return (f"{who} rejected the key (401). Check that you pasted the whole key and that it is not revoked, "
                f"then enter it again in Model setup.")
    if status == 403:
        return (f"{who} refused this key (403 permission). The key's project may not have access to this model; "
                f"check the key's permissions or choose another model.")
    if status == 429 and ("insufficient_quota" in low or "quota" in low or "billing" in low or "credit" in low):
        return (f"{who}: this key has no quota or credit left (429 insufficient_quota). Add credit or raise the "
                f"limit in your billing settings, or use another key.")
    if status == 400 and ("credit balance" in low or "billing" in low):
        return (f"{who}: the account's credit balance is too low (400). Add credit in your billing settings, "
                f"or use another key.")
    if status == 429:
        return f"{who} is rate limiting this key (429). Wait a minute and try again."
    if status == 404 and "model" in low:
        return f"{who} does not offer this model to this key (404). Choose another model in Model setup."
    if status in (500, 502, 503, 529) or "overloaded" in low:
        return f"{who} is overloaded or failing ({status}). Try again in a minute."
    return None


def timeout_words(who, seconds):
    if not seconds:     # no time limit is set: a timeout here is the connection (it could not be opened, or it dropped)
        return (f"The connection to {who[4:] if who.startswith('The ') else who} timed out (network timeout: no answer on the connection). "
                f"Nothing was changed. Check the internet connection and try again.")
    return (f"{who} did not answer within {seconds:g} s (timeout). Nothing was changed. Try again, or try a "
            f"shorter request.")


def safe_base_url(url):
    """The base URL without ``user:password@``, query string or fragment: safe for messages and records."""
    from urllib.parse import urlunsplit
    try:
        parts = urlsplit(str(url))
        host = parts.hostname
        port = parts.port
    except ValueError:
        return "[base URL hidden]"
    if parts.scheme and host:
        host = f"[{host}]" if ":" in host else host
        return urlunsplit((parts.scheme, host + (f":{port}" if port else ""), parts.path, "", ""))
    return "[base URL hidden]"


def _cost(model, tokens_in, tokens_out):
    price = PRICES.get(model)
    if not price:
        return None
    return round(tokens_in / 1e6 * price[0] + tokens_out / 1e6 * price[1], 6)


class Provider:
    name = "base"
    label = "base"
    is_ai = True

    def __init__(self, model=None):
        self.model = model

    def describe(self):
        return {"provider": self.name, "label": self.label, "model": self.model, "is_ai": self.is_ai}

    def complete(self, task, system, payload, schema):  # pragma: no cover - interface
        raise NotImplementedError

    free = False   # True for providers that never charge (mock, local models)

    # The output-token figure used for the cost ESTIMATE. It equals the Anthropic max_tokens cap (16000), but
    # the OpenAI-compatible call sends no output cap (reasoning tokens are billed as output and can exceed it),
    # so for OpenAI it is not a bound on the reply or on its cost.
    max_output_tokens = 16000
    # The hosted SDK clients retry a failed request once (max_retries=1). A retried attempt may be billed, and
    # its usage is never reported to this process, so the recorded cost of a call is not a bound either.
    sdk_max_retries = 1

    def estimate_usd(self, system, payload, max_output_tokens=None):
        """An advisory cost estimate of one call, reserved against the budget before the call starts.

        It is NOT an upper bound: the OpenAI-compatible request sets no output cap, and an SDK retry
        (``sdk_max_retries``) can bill a second attempt. A reservation therefore limits how many calls
        start, but cannot guarantee that the actual spend stays within the budget.
        Characters / 2.5 over-counts tokens for mixed Chinese and English text on purpose."""
        if self.free or self.name in ("mock", "ollama"):
            return 0.0
        tokens_in = (len(system) + len(json.dumps(payload, ensure_ascii=False))) / 2.5
        price = PRICES.get(self.model) or OPENAI_PRICES.get(self.model) or CEILING_PRICE
        return round(tokens_in / 1e6 * price[0] + (max_output_tokens or self.max_output_tokens) / 1e6 * price[1], 6)

    def _record(self, task, started, tokens_in, tokens_out, cost, cost_source, **extra):
        # "effort": the effort value this process SENT with the call (None: no effort parameter was sent). It is the
        # request field, never a value guessed from the reply or from timing.
        return {"task": task, "provider": self.name, "model": self.model, "effort": getattr(self, "effort", None),
                "latency_s": round(time.monotonic() - started, 3),
                "input_tokens": tokens_in, "output_tokens": tokens_out,
                "cost_usd": cost, "cost_source": cost_source, **extra}




class AnthropicProvider(Provider):
    """Claude through the Anthropic Messages API with the user's own key."""
    name = "anthropic"
    label = "Anthropic API"

    def __init__(self, api_key, model=DEFAULT_ANTHROPIC_MODEL, effort=DEFAULT_EFFORT, http_client=None, timeout=None,
                 max_retries=1, fallback=True):
        """``max_retries`` / ``fallback``: the page's own keys use 0 / False, so a paid request is never re-sent
        silently and the model shown is the model that answers."""
        super().__init__(model or DEFAULT_ANTHROPIC_MODEL)
        if not api_key or not isinstance(api_key, str):
            raise ProviderError("An Anthropic API key is required.")
        import anthropic
        self._secret = api_key.strip()
        self.timeout = float(timeout or CALL_TIMEOUT_S) if timeout is None or isinstance(timeout, (int, float)) else timeout
        self.fallback = fallback
        self.sdk_max_retries = max_retries
        kwargs = {"api_key": self._secret, "timeout": self.timeout, "max_retries": max_retries,
                  "base_url": "https://api.anthropic.com"}
        if http_client is not None:
            kwargs["http_client"] = http_client
        self._client = anthropic.Anthropic(**kwargs)
        self.effort = effort or DEFAULT_EFFORT

    def describe(self):
        return {**super().describe(), "effort": self.effort}

    def complete(self, task, system, payload, schema, cancel=None):
        import anthropic
        started = time.monotonic()
        try:
            # Streaming keeps long replies inside HTTP timeouts. The server-side
            # fallback re-runs a refused request on a fallback model in the same call.
            output_config = {"format": {"type": "json_schema", "schema": schema}}
            if self.effort:                  # only a model that supports effort gets the field
                output_config["effort"] = self.effort
            with self._client.beta.messages.stream(
                model=self.model,
                max_tokens=16000,
                system=system,
                messages=[{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
                **({"betas": ["server-side-fallback-2026-07-01"]} if self.fallback else {}),
                extra_body={**({"fallbacks": "default"} if self.fallback else {}), "output_config": output_config},
            ) as stream:
                if cancel is not None:       # read the stream event by event, so a cancel closes the connection
                    for _event in stream:
                        if cancel.is_set():
                            raise Cancelled("Cancelled: the Anthropic stream was closed before the reply ended.")
                message = stream.get_final_message()
        except anthropic.APIStatusError as exc:
            words = (_status_words("The Anthropic API", exc.status_code, _scrub(exc.message, self._secret))
                     or context_words("The Anthropic API", _scrub(exc.message, self._secret)))
            raise ProviderError(words or f"Anthropic API error {exc.status_code}: {_scrub(exc.message, self._secret)}") from None
        except anthropic.APITimeoutError:
            raise ProviderError(timeout_words("The Anthropic API", self.timeout if isinstance(self.timeout, float) else None)) from None
        except anthropic.APIConnectionError as exc:
            raise ProviderError(f"Could not reach the Anthropic API: {_scrub(exc, self._secret)}") from None
        if message.stop_reason == "refusal":
            raise ProviderError("The model declined this request (refusal).")
        if message.stop_reason == "max_tokens":
            raise ProviderError("The reply was cut off at the output limit.")
        text = next((b.text for b in message.content if getattr(b, "type", "") == "text"), "")
        data = _parse_json(text)
        usage = message.usage
        tokens_in = (usage.input_tokens or 0) + (getattr(usage, "cache_creation_input_tokens", 0) or 0) \
            + (getattr(usage, "cache_read_input_tokens", 0) or 0)
        served = getattr(message, "model", self.model) or self.model
        return data, self._record(task, started, tokens_in, usage.output_tokens or 0,
                                  _cost(served, tokens_in, usage.output_tokens or 0), "list price x tokens",
                                  served_by=served)


def _openai_strict_schema(schema):
    """Build OpenAI's wire schema without modifying the app's optional-field rules."""
    out = dict(schema)
    types = out.get("type")
    if isinstance(types, list):
        # Explicit branches work for mixed scalar types and for nullable nested objects.
        shared = {k: out.pop(k) for k in ("properties", "required", "additionalProperties", "enum", "items")
                  if k in out}
        out.pop("type")
        branches = []
        for kind in types:
            branch = {"type": kind}
            if kind == "object":
                branch.update({k: shared[k] for k in ("properties", "required", "additionalProperties") if k in shared})
            if kind == "array" and "items" in shared:
                branch["items"] = shared["items"]
            if "enum" in shared:
                enum = [value for value in shared["enum"] if (value is None) == (kind == "null")]
                if not enum:
                    continue
                branch["enum"] = enum
            branches.append(_openai_strict_schema(branch))
        out["anyOf"] = branches
    if "anyOf" in out and not isinstance(types, list):
        out["anyOf"] = [_openai_strict_schema(branch) for branch in out["anyOf"]]
    if "items" in out:
        out["items"] = _openai_strict_schema(out["items"])
    if out.get("type") == "object":
        props = out.get("properties", {})
        required = set(out.get("required", []))
        out["properties"] = {}
        for key, field in props.items():
            converted = _openai_strict_schema(field)
            if key not in required:
                if "anyOf" in converted:
                    if not any(branch.get("type") == "null" for branch in converted["anyOf"]):
                        converted["anyOf"] = [*converted["anyOf"], {"type": "null"}]
                elif converted.get("type") != "null":
                    converted = {"anyOf": [converted, {"type": "null"}]}
            out["properties"][key] = converted
        out["required"] = list(props)
        out["additionalProperties"] = False
    return out


def _openai_optional_nulls(data, schema):
    """Recover the app representation: null padding means 'omitted', not empty/zero/false."""
    if isinstance(data, dict) and "properties" in schema:
        required = set(schema.get("required", []))
        fields = schema["properties"]
        return {key: _openai_optional_nulls(value, fields.get(key, {})) for key, value in data.items()
                if value is not None or key in required or key not in fields}
    if isinstance(data, list) and "items" in schema:
        return [_openai_optional_nulls(value, schema["items"]) for value in data]
    return data



class OpenAICompatibleProvider(Provider):
    """Any server that speaks the OpenAI Chat Completions API (OpenAI, Ollama, vLLM, LM Studio...)."""
    name = "openai"
    label = "OpenAI-compatible"

    responses_for_max = True     # effort "max" goes through the Responses API (the page's keys turn this off)

    def __init__(self, api_key, model=DEFAULT_OPENAI_MODEL, base_url=None, http_client=None, effort=None, timeout=None,
                 max_retries=1):
        super().__init__(model or DEFAULT_OPENAI_MODEL)
        self.sdk_max_retries = max_retries
        self.timeout = float(timeout or CALL_TIMEOUT_S) if timeout is None or isinstance(timeout, (int, float)) else timeout
        # Reasoning models (gpt-5 and later families, o-series) accept reasoning_effort; others ignore the setting.
        # r16: "xhigh" and "max" and the gpt-6 family were silently dropped (effort None) before; "max" is refused
        # by Chat Completions for gpt-6.2-astra (400, receipt r16-probe/openai-probe.txt), so it goes through the
        # Responses API, which accepts it.
        self.effort = effort if effort in OPENAI_EFFORTS and re.match(OPENAI_REASONING_MODELS, self.model) else None
        from openai import OpenAI
        self._secret = (api_key or "").strip()
        # Always explicit: an OPENAI_BASE_URL in the environment must never redirect the key.
        kwargs = {"api_key": self._secret or "not-needed", "timeout": self.timeout, "max_retries": max_retries,
                  "base_url": base_url or "https://api.openai.com/v1"}
        if http_client is not None:
            kwargs["http_client"] = http_client
        self._client = OpenAI(**kwargs)
        self.base_url = base_url or "https://api.openai.com/v1"
        if not urlsplit(self.base_url).scheme or not urlsplit(self.base_url).hostname:
            raise ProviderError("The base URL needs http:// or https:// and a host, for example http://127.0.0.1:11434/v1.")

    def describe(self):
        return {**super().describe(), "base_url": safe_base_url(self.base_url), "effort": self.effort}   # never show user:password@

    def _clean(self, text):
        """Scrub the key and any raw form of the base URL (credentials, query secrets) from an error text."""
        text = str(text)
        parts = urlsplit(self.base_url)
        for secret in (self.base_url, parts.password, parts.username, parts.query, parts.fragment):
            if secret:
                text = text.replace(secret, "[hidden]")
        return _scrub(text, self._secret)

    def _who(self):
        return "The OpenAI API" if "api.openai.com" in self.base_url else f"The server at {safe_base_url(self.base_url)}"

    def _words(self, exc):
        code = getattr(exc, "code", None)
        body = getattr(exc, "body", None)
        if not code and isinstance(body, dict):
            err = body.get("error") if isinstance(body.get("error"), dict) else body
            code = err.get("code") or err.get("type")
        return (_status_words(self._who(), exc.status_code, self._clean(exc.message), code)
                or context_words(self._who(), f"{self._clean(exc.message)} {code or ''}"))

    def _official_strict(self):
        return self.name == "openai" and urlsplit(self.base_url).hostname == "api.openai.com"

    def _complete_responses(self, task, system, payload, schema):
        """The Responses API route, used for effort "max" (Chat Completions refuses it). Same contract as complete()."""
        import openai
        started = time.monotonic()
        try:
            response = self._client.responses.create(
                model=self.model, reasoning={"effort": self.effort},
                input=[{"role": "system", "content": system},
                       {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
                text={"format": {"type": "json_schema", "name": task.replace("-", "_"), "schema": _openai_strict_schema(schema) if self._official_strict() else schema, "strict": True}},
            )
        except openai.APIStatusError as exc:
            words = self._words(exc)
            raise ProviderError(words or f"API error {exc.status_code}: {self._clean(exc.message)}") from None
        except openai.APITimeoutError:
            raise ProviderError(timeout_words(self._who(), self.timeout if isinstance(self.timeout, float) else None)) from None
        except openai.APIConnectionError as exc:
            raise ProviderError(f"Could not reach {safe_base_url(self.base_url)}: {self._clean(exc)}") from None
        status = getattr(response, "status", None)
        if status == "incomplete":
            reason = getattr(getattr(response, "incomplete_details", None), "reason", None)
            tail = re.sub(r"\s+", " ", (getattr(response, "output_text", "") or "")[-160:])
            raise ProviderError(f"The reply was cut off (status incomplete, reason {reason}; end of the cut reply: {tail!r}).")
        for item in getattr(response, "output", None) or []:
            for part in getattr(item, "content", None) or []:
                if getattr(part, "type", None) == "refusal":
                    raise ProviderError("The model declined this request (refusal).")
        data = _parse_json(getattr(response, "output_text", "") or "")
        if self._official_strict():
            data = _openai_optional_nulls(data, schema)
        usage = getattr(response, "usage", None)
        tokens_in = getattr(usage, "input_tokens", 0) or 0
        tokens_out = getattr(usage, "output_tokens", 0) or 0
        served = getattr(response, "model", None) or None
        return data, self._record(task, started, tokens_in, tokens_out,
                                  _openai_cost(self.model, tokens_in, tokens_out), "estimate (list price table)",
                                  served_by=served, api="responses")

    def complete(self, task, system, payload, schema):
        import openai
        if self.effort == "max" and self.name != "ollama" and self.responses_for_max:
            return self._complete_responses(task, system, payload, schema)
        started = time.monotonic()
        extra = {"reasoning_effort": self.effort} if self.effort else {}
        client = self._client
        if self.name == "ollama":   # deterministic local decoding, as in the original parser runs
            # Operational limits (added 17 Nov after a runaway generation in the local run): an output cap far
            # above any valid reply, and no automatic retry of a call that already used the whole timeout.
            extra.update(temperature=0, seed=42, max_tokens=LOCAL_MAX_TOKENS)
            client = self._client.with_options(max_retries=0)
        try:
            response = client.chat.completions.create(
                model=self.model, **extra,
                messages=[{"role": "system", "content": system},
                          {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
                response_format={"type": "json_schema",
                                 "json_schema": {"name": task.replace("-", "_"), "schema": _openai_strict_schema(schema) if self._official_strict() else schema, "strict": True}},
            )
        except openai.APIStatusError as exc:
            words = self._words(exc)
            raise ProviderError(words or f"API error {exc.status_code}: {self._clean(exc.message)}") from None
        except openai.APITimeoutError:
            raise ProviderError(timeout_words(self._who(), self.timeout if isinstance(self.timeout, float) else None)) from None
        except openai.APIConnectionError as exc:
            raise ProviderError(f"Could not reach {safe_base_url(self.base_url)}: {self._clean(exc)}") from None
        choice = response.choices[0]
        # The provider's own termination signal (finish_reason) decides an output cut-off, never a token count.
        if getattr(choice, "finish_reason", None) == "length":
            # The end of the cut reply is kept for diagnosis (model text: untrusted, shown escaped).
            tail = re.sub(r"\s+", " ", (choice.message.content or "")[-160:])
            if self.name == "ollama":
                raise ProviderError(f"The local model hit the {LOCAL_MAX_TOKENS}-token output cap without finishing its reply "
                                    f"(end of the cut reply: {tail!r}).")
            raise ProviderError(f"The reply was cut off at the output limit (finish_reason=length; end of the cut reply: {tail!r}).")
        if getattr(choice.message, "refusal", None):
            raise ProviderError("The model declined this request (refusal).")
        data = _parse_json(choice.message.content or "")
        if self._official_strict():
            data = _openai_optional_nulls(data, schema)
        usage = response.usage
        tokens_in = getattr(usage, "prompt_tokens", 0) or 0
        tokens_out = getattr(usage, "completion_tokens", 0) or 0
        # The model name the server says it served (OpenAI returns a dated snapshot name; Ollama its tag). It is
        # recorded as reported, never normalised, so a check can compare it exactly with the requested model.
        served = getattr(response, "model", None) or None
        if self.name == "ollama":
            # A local server silently drops the start of a prompt longer than its context window, and the
            # OpenAI-compatible endpoint reports no truncation signal. Heuristic (unverified): flag the call when the
            # reported prompt tokens are fewer than the prompt's length allows.
            if ollama_prompt_cut(tokens_in, len(system) + len(json.dumps(payload, ensure_ascii=False))):
                raise ProviderError(f"The local model server appears to have cut the prompt at its context limit "
                                    f"({tokens_in} prompt tokens for a longer prompt; heuristic, unverified). Start Ollama "
                                    "with OLLAMA_CONTEXT_LENGTH=32768 and try again.")
            return data, self._record(task, started, tokens_in, tokens_out, 0.0, "local model (no API charge)",
                                      served_by=served)
        return data, self._record(task, started, tokens_in, tokens_out,
                                  _openai_cost(self.model, tokens_in, tokens_out), "estimate (list price table)",
                                  served_by=served)


MAX_CHARS_PER_TOKEN = 6      # no tokenizer in use here averages more than 6 characters per token over JSON text
WINDOW_CHARS_PER_TOKEN = 4.5  # English JSON averages about 3.5-4; CJK text far fewer characters per token
WINDOWS = (2048, 4096, 8192, 16384, 32768)


def ollama_prompt_cut(prompt_tokens, prompt_chars):
    """Heuristic, unverified: True when the server appears to have dropped part of the prompt.

    Two signals: (1) fewer prompt tokens than ANY prompt of this length can have (chars / 6); (2) a count at a
    common context window (within 4 tokens) that is below what an English JSON prompt of this length needs
    (chars / 4.5). A genuine prompt whose count happens to equal a window size is not flagged; a cut that removes
    less than the margin can be missed. Ollama (0.34) reports the full prompt count also when its cache reuses a
    prefix (r9 diagnostic: two 15.7k-token calls with a shared prefix both reported about 15,740)."""
    if not prompt_tokens:
        return False
    if prompt_tokens < prompt_chars / MAX_CHARS_PER_TOKEN:
        return True
    return any(abs(prompt_tokens - w) <= 4 for w in WINDOWS) and prompt_tokens < prompt_chars / WINDOW_CHARS_PER_TOKEN


OPENAI_PRICES = {"gpt-5-mini": (0.25, 2.0), "gpt-5": (1.25, 10.0), "gpt-5-nano": (0.05, 0.40),
                 "gpt-4.1-mini": (0.40, 1.60), "gpt-4o-mini": (0.15, 0.60)}


def _openai_cost(model, tokens_in, tokens_out):
    price = OPENAI_PRICES.get(model)
    if not price:
        return None
    return round(tokens_in / 1e6 * price[0] + tokens_out / 1e6 * price[1], 6)


class ClaudeCLIProvider(Provider):
    """The locally installed Claude Code CLI (``claude -p``). For the author's machine only:
    it uses whatever account the CLI is signed in to. Costs are as reported by the CLI."""
    name = "claude-cli"
    label = "Claude CLI (this computer)"

    def __init__(self, model=DEFAULT_ANTHROPIC_MODEL, effort=DEFAULT_EFFORT, executable=None, timeout=None, terminal=None):
        """``executable``: a path, or a list (a program and its first arguments; tests use a fake CLI script).
        ``terminal``: a feedctrl.claude_terminal.ClaudeTerminal; each call then runs in that dedicated tmux session."""
        super().__init__(model or DEFAULT_ANTHROPIC_MODEL)
        self.effort = effort or DEFAULT_EFFORT
        # No time limit by default: a long call is never cut off by the app (the person can cancel it). A caller may
        # still pass an explicit limit in seconds (--call-timeout).
        self.timeout = float(timeout) if timeout else None
        if not re.fullmatch(r"[A-Za-z0-9._:\-]{1,80}", self.model or "") or self.effort not in ("low", "medium", "high", "xhigh", "max"):
            raise ProviderError("Invalid model name or effort for the Claude CLI.")
        prefix = list(executable) if isinstance(executable, (list, tuple)) else [executable or shutil.which("claude")]
        if not prefix[0]:
            raise ProviderError("The claude command was not found on PATH.")
        self.executable, self.prefix, self.terminal = prefix[0], prefix, terminal
        self._workdir = tempfile.mkdtemp(prefix="feedctrl-cli-")

    def describe(self):
        return {**super().describe(), "effort": self.effort,
                "terminal": self.terminal.session if self.terminal else None}

    def complete(self, task, system, payload, schema, cancel=None):
        started = time.monotonic()
        cmd = [*self.prefix, "-p", "--output-format", "json", "--model", self.model,
               "--effort", self.effort, "--tools", "", "--strict-mcp-config", "--setting-sources", "",
               "--no-session-persistence", "--disable-slash-commands",
               "--system-prompt", system, "--json-schema", json.dumps(schema)]
        if self.terminal is not None:        # the dedicated tmux session (its own window per call)
            from feedctrl.claude_terminal import TerminalError
            try:
                code, stdout, stderr = self.terminal.run(cmd, json.dumps(payload, ensure_ascii=False), self._workdir,
                                                          timeout=self.timeout, cancel=cancel)
            except TerminalError as exc:
                raise ProviderError(str(exc)) from None
            proc = subprocess.CompletedProcess(cmd, code, stdout, stderr)
        else:
            proc = self._run_local(cmd, json.dumps(payload, ensure_ascii=False), cancel)
        try:
            out = json.loads(proc.stdout)
        except json.JSONDecodeError:
            err = _scrub(proc.stderr, None)
            raise ProviderError(context_words("The Claude CLI", err)
                                or f"The Claude CLI returned no JSON (exit {proc.returncode}): {err}") from None
        if out.get("is_error"):
            said = _scrub(out.get("result"), None)
            raise ProviderError(context_words("The Claude CLI", said) or f"The Claude CLI reported an error: {said}")
        data = out.get("structured_output")
        if not isinstance(data, dict):
            data = _parse_json(out.get("result") or "")
        usage = out.get("usage") or {}
        tokens_in = sum(usage.get(k, 0) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        return data, self._record(task, started, tokens_in, usage.get("output_tokens", 0) or 0,
                                  out.get("total_cost_usd"), "reported by Claude CLI",
                                  served_by=",".join(out.get("modelUsage", {}).keys()) or self.model)


    def _run_local(self, cmd, stdin_text, cancel):
        """The CLI as a child process (no tmux session): no time limit unless one is set; a cancel kills it."""
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8", cwd=self._workdir)
        box = {}
        reader = threading.Thread(target=lambda: box.update(zip(("out", "err"), proc.communicate(stdin_text))), daemon=True)
        reader.start()
        started = time.monotonic()
        while reader.is_alive():
            reader.join(0.25)
            if cancel is not None and cancel.is_set() and reader.is_alive():
                proc.kill()
                reader.join(5)
                raise Cancelled("Cancelled: the Claude CLI process was stopped before it answered.")
            if self.timeout and time.monotonic() - started > self.timeout and reader.is_alive():
                proc.kill()
                reader.join(5)
                raise ProviderError(f"The Claude CLI did not answer within {self.timeout:g} s.")
        return subprocess.CompletedProcess(cmd, proc.returncode, box.get("out") or "", box.get("err") or "")


class MockProvider(Provider):
    """A deterministic stand-in with no AI. It exists so that the tests and the
    Windows CLI can exercise every workflow with no key and no cost. It matches
    words literally, so it cannot understand nonliteral requests; results are
    plumbing checks, not evidence of interpretation quality."""
    name = "mock"
    label = "Mock (no AI, for tests)"
    is_ai = False

    def __init__(self, model="mock-literal-v1", delay_s=0.0):
        super().__init__(model)
        self.delay_s = delay_s

    def complete(self, task, system, payload, schema):
        from feedctrl.feed_llm import mock_answer
        started = time.monotonic()
        if self.delay_s:
            time.sleep(self.delay_s)
        data = mock_answer(task, payload)
        props = (schema or {}).get("properties")
        if props and (schema or {}).get("additionalProperties") is False:
            data = {k: v for k, v in data.items() if k in props}   # one mock answer serves every schema version
        # The mock is local code, not a served model: its served name is its own name (no server to report one).
        return data, self._record(task, started, 0, 0, 0.0, "mock (free)", served_by=self.model)


def _parse_json(text):
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise ProviderError("The model reply was not valid JSON.") from None
    if not isinstance(data, dict):
        raise ProviderError("The model reply was not a JSON object.")
    return data


_OPENAI_NOT_DRAFT = [
    (r"embedding", "embeddings model"), (r"moderation", "moderation model"),
    (r"(^|-)(tts|whisper|transcribe)|audio|realtime|speech", "audio or realtime model"),
    (r"dall-e|image|sora", "image or video model"), (r"search", "search model"),
    (r"codex|computer-use|-pro($|-)|^o1-pro|deep-research", "Responses API only (the page uses Chat Completions)"),
    (r"instruct|^(davinci|babbage|curie|ada)", "legacy completions model"),
    (r"^chatgpt-|^gpt-3\.5|^gpt-4(-|$)|^gpt-4o-2024-05-13$", "no JSON-schema structured outputs"),
]
_ANTHROPIC_NOT_DRAFT = r"^claude-(instant|2|3)|^claude-(opus|sonnet)-4-(0|2025\d{4})$"


def draft_support(kind, model_id):
    """None if this model can draft feed changes on the page's route, else the reason it cannot. From the providers'
    documentation (a listed model may still be refused by the provider; the page then shows the provider's words)."""
    m = (model_id or "").lower()
    if kind == "anthropic":
        if not m.startswith("claude-"):
            return "not a Claude chat model"
        return "no JSON-schema structured outputs" if re.search(_ANTHROPIC_NOT_DRAFT, m) else None
    if not re.match(r"^(gpt-|o\d|chatgpt-)", m):
        return "not a chat model"
    for pattern, why in _OPENAI_NOT_DRAFT:
        if re.search(pattern, m):
            return why
    return None


EFFORT_LEVELS = ("minimal", "low", "medium", "high", "xhigh", "max")
PROBE_EFFORT = "fc-probe-not-an-effort"


def _as_dict(obj):
    if obj is None or isinstance(obj, dict):
        return obj
    for name in ("to_dict", "model_dump"):
        if hasattr(obj, name):
            try:
                return getattr(obj, name)()
            except TypeError:
                continue
    return None


def anthropic_model_options(info):
    """What one Anthropic model supports, from the Models API's own ``capabilities`` (metadata; nothing generated).

    Returns {"draft": None or the reason it cannot draft, "efforts": [levels the model reports as supported],
    "source": "capabilities" | "documentation", "note": words for the page}. Without reported capabilities no effort
    is offered or sent: the level is never guessed."""
    info = _as_dict(info) or {}
    mid = str(info.get("id") or "")
    caps = info.get("capabilities") if isinstance(info.get("capabilities"), dict) else None
    if not caps:
        why = draft_support("anthropic", mid)
        return {"draft": why, "efforts": [], "source": "documentation",
                "note": "The Anthropic API reported no capabilities for this model, so no effort setting is sent."}
    structured = (caps.get("structured_outputs") or {}).get("supported")
    why = None if structured else "no JSON-schema structured outputs (reported by the Anthropic API)"
    if structured is None:
        why = draft_support("anthropic", mid)
    eff = caps.get("effort") if isinstance(caps.get("effort"), dict) else {}
    efforts = [lvl for lvl in EFFORT_LEVELS if eff.get("supported") and (eff.get(lvl) or {}).get("supported")]
    note = ("Effort levels as reported by the Anthropic API for this model." if efforts else
            "The Anthropic API reports that this model takes no effort setting, so none is sent.")
    return {"draft": why, "efforts": efforts, "source": "capabilities", "note": note}


def openai_effort_probe(client, model):
    """Ask OpenAI's Chat Completions endpoint which reasoning_effort values ``model`` accepts, WITHOUT generating text:
    the request carries an effort value no model accepts, so the API refuses it at validation (HTTP 400, not billed)
    and names the accepted values, or says the parameter is unsupported. No retry. Returns the same shape as
    anthropic_model_options, plus "error" (words for the page) when the key or the model was refused."""
    import openai
    try:
        client.with_options(max_retries=0).chat.completions.create(
            model=model, messages=[{"role": "user", "content": "."}], reasoning_effort=PROBE_EFFORT,
            max_completion_tokens=16)
    except openai.APIStatusError as exc:
        body = getattr(exc, "body", None)
        err = (body.get("error") if isinstance(body, dict) and isinstance(body.get("error"), dict) else body) or {}
        err = err if isinstance(err, dict) else {}
        msg = _scrub(str(err.get("message") or getattr(exc, "message", "") or ""), None)
        code, param, low = str(err.get("code") or ""), str(err.get("param") or ""), msg.lower()
        if exc.status_code == 400 and ("chat/completions" in low or "v1/responses" in low or "not a chat model" in low
                                       or "not supported in the chat" in low):
            return {"draft": "not available on Chat Completions (reported by the OpenAI API)", "efforts": [],
                    "source": "probe", "note": msg[:200]}
        if exc.status_code == 400 and ("reasoning_effort" in param or "reasoning_effort" in low or "reasoning.effort" in low):
            if "unsupported parameter" in low or code == "unsupported_parameter":
                return {"draft": None, "efforts": [], "source": "probe",
                        "note": "OpenAI reports that this model takes no reasoning effort, so none is sent."}
            tail = re.split(r"(?i)supported values are", msg, maxsplit=1)
            values = [v for v in re.findall(r"'([a-z]+)'", tail[1])] if len(tail) == 2 else []
            efforts = [v for v in EFFORT_LEVELS if v in values]
            if efforts:
                return {"draft": None, "efforts": efforts, "source": "probe",
                        "note": "Effort levels as accepted by OpenAI's Chat Completions endpoint for this model."}
            return {"draft": None, "efforts": [], "source": "probe",
                    "note": "OpenAI did not say which effort values this model accepts, so none is sent."}
        words = _status_words("The OpenAI API", exc.status_code, msg, code)
        if exc.status_code == 404:
            words = "The OpenAI API does not offer this model to this key (404). Choose another model."
        return {"draft": None, "efforts": [], "source": "probe",
                "error": words or f"The OpenAI API answered {exc.status_code}: {msg[:200]}"}
    except openai.APITimeoutError:
        return {"draft": None, "efforts": [], "source": "probe", "error": timeout_words("The OpenAI API", 30)}
    except openai.APIConnectionError:
        return {"draft": None, "efforts": [], "source": "probe",
                "error": "Could not reach the OpenAI API. Check the internet connection and try again."}
    return {"draft": None, "efforts": [], "source": "probe",
            "note": "OpenAI accepted an invalid effort value for this model, so no effort is sent."}


def build_provider(kind, *, api_key=None, model=None, effort=None, base_url=None, timeout=None, executable=None,
                   terminal=None):
    """Create a provider. If ``api_key`` is empty, the matching environment variable is used."""
    kind = (kind or "mock").strip().lower()
    if kind == "mock":
        return MockProvider()
    if kind == "anthropic":
        return AnthropicProvider(api_key or os.environ.get("ANTHROPIC_API_KEY", ""), model=model, effort=effort)
    if kind == "openai":
        # The environment key is only sent to OpenAI itself, never to another server.
        from urllib.parse import urlsplit
        parts = urlsplit(base_url or "https://api.openai.com/v1")
        official = parts.scheme == "https" and parts.hostname == "api.openai.com" and parts.username is None
        env_key = os.environ.get("OPENAI_API_KEY", "") if official else ""
        return OpenAICompatibleProvider(api_key or env_key, model=model, base_url=base_url, effort=effort, timeout=timeout)
    if kind == "ollama":
        provider = OpenAICompatibleProvider("", model=model or "llama3.1:8b", base_url=base_url or OLLAMA_BASE_URL,
                                            timeout=timeout or 600)
        provider.name, provider.label = "ollama", "Ollama (local model on this computer)"
        # One local server slot (OLLAMA_NUM_PARALLEL=1): send batches one at a time, so a call's timeout measures its
        # own work, not the queue in front of it (recovery 21 Nov: the 5th classify batch timed out at 600 s).
        provider.max_parallel = 1
        return provider
    if kind == "claude-cli":
        return ClaudeCLIProvider(model=model, effort=effort, timeout=timeout, executable=executable, terminal=terminal)
    raise ProviderError(f"Unknown provider: {kind}")


CEILING_PRICE = (16.0, 80.0)   # highest per-token price we know (fast mode); used when a price is unknown


class Ledger:
    """Running record of every model call: cost per call and running total.

    ``budget_usd`` (optional) is the amount this process may still spend; once the
    running total reaches it, no further calls are started."""

    def __init__(self, budget_usd=None, max_calls=None):
        self.calls = []
        self.budget_usd = budget_usd
        # A hard cap on the number of calls this process may start (None: no cap). Unlike the USD budget it
        # does not depend on an estimate: a call that does not fit is never started.
        self.max_calls = max_calls
        self._lock = threading.Lock()
        self._reserved = {}
        self._next = 0

    def started(self):
        """Calls recorded plus calls in flight (reserved, not yet settled): what the call cap counts."""
        with self._lock:
            return len(self.calls) + len(self._reserved)

    def reserved(self):
        with self._lock:
            return round(sum(self._reserved.values()), 6)

    def reserve(self, amount):
        """Hold ``amount`` (an advisory estimate) against the budget before a call starts.

        Parallel calls cannot all start on the same remaining budget, but the reservation does not
        prevent overspend: the estimate is not an upper bound (no OpenAI output cap; an SDK retry may be
        billed). Returns a reservation id, or None when the reservation does not fit in the budget."""
        with self._lock:
            if self.budget_usd is not None and self.total() + sum(self._reserved.values()) + amount > self.budget_usd:
                return None
            if self.max_calls is not None and len(self.calls) + len(self._reserved) >= self.max_calls:
                return None
            self._next += 1
            self._reserved[self._next] = amount
            return self._next

    def release(self, reservation):
        with self._lock:
            return self._reserved.pop(reservation, 0.0)

    def settle(self, reservation, call):
        """Release the reservation and record the call in one step, so no other call slips in between."""
        with self._lock:
            held = self._reserved.pop(reservation, 0.0)
            call.setdefault("at", time.time())
            call.setdefault("request_tag", getattr(CALL_TAG, "tag", None))
            if call.get("error") and not call.get("cost_usd"):
                # The actual cost of a failed call is unknown (it may have used tokens, and the SDK may have
                # billed a retried attempt). The reserved estimate is booked so the budget never counts it as 0.
                call["cost_usd"] = held
                call["cost_known"] = False
                call["cost_source"] = ("failed call: actual cost unknown; reserved estimate booked (advisory, "
                                       "may be below the real charge)") if held else "failed call: actual cost unknown"
            elif call.get("cost_usd") is None:
                tin, tout = call.get("input_tokens") or 0, call.get("output_tokens") or 0
                call["cost_usd"] = round(tin / 1e6 * CEILING_PRICE[0] + tout / 1e6 * CEILING_PRICE[1], 6)
                call["cost_source"] = "price unknown: upper-bound estimate"
            self.calls.append(call)
            call["running_total_usd"] = round(sum(c.get("cost_usd") or 0 for c in self.calls), 6)
        return call

    def add(self, call):
        with self._lock:
            if call.get("cost_usd") is None and not call.get("error"):
                tin, tout = call.get("input_tokens") or 0, call.get("output_tokens") or 0
                call["cost_usd"] = round(tin / 1e6 * CEILING_PRICE[0] + tout / 1e6 * CEILING_PRICE[1], 6)
                call["cost_source"] = "price unknown: upper-bound estimate"
            self.calls.append(call)
            call["running_total_usd"] = self.total()
        return call

    def total(self):
        return round(sum(c.get("cost_usd") or 0 for c in self.calls), 6)

    def unknown_cost_calls(self):
        """Calls whose actual cost is unknown (failed calls); their booked cost is an estimate or nothing."""
        return sum(1 for c in self.calls if c.get("cost_known") is False or (c.get("error") and c.get("cost_usd") is None))


class BudgetExhausted(ProviderError):
    """No reservation fits in the remaining budget: the call was not started."""


def reserved_call(provider, ledger, task, system, payload, schema):
    """One model call through the budget reservation, for the offline build scripts.

    Reserves the advisory estimate first (raises BudgetExhausted without calling when it does not fit),
    then settles: a success books its reported cost; a failure books the reservation with
    ``cost_known: False`` (never 0) and is raised as ProviderError."""
    reservation = ledger.reserve(provider.estimate_usd(system, payload))
    if reservation is None:
        raise BudgetExhausted(f"Budget reached: USD {ledger.total():.4f} booked and USD {ledger.reserved():.4f} "
                              f"reserved of {ledger.budget_usd}. The call was not started.")
    try:
        data, call = provider.complete(task, system, payload, schema)
    except BaseException as exc:
        ledger.settle(reservation, {"task": task, "provider": provider.name, "model": provider.model,
                                    "error": (_scrub(str(exc), getattr(provider, "_secret", None))[:200]
                                              if isinstance(exc, ProviderError) else f"unexpected failure: {type(exc).__name__}"),
                                    "cost_usd": None, "latency_s": None})
        if isinstance(exc, ProviderError) or not isinstance(exc, Exception):
            raise
        raise ProviderError(f"The call failed: {type(exc).__name__}") from None
    ledger.settle(reservation, call)
    return data, call
