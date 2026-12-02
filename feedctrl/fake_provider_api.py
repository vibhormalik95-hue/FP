"""A fake OpenAI and Anthropic HTTP API, for tests only (no network, no cost, no real key).

``run_app.py --fake-provider-api`` plugs this transport into the real ``openai`` and ``anthropic`` SDK clients, so
the page's Model setup box, the key routing, the SDK request code and the error words are all exercised exactly as
with a real key; only the HTTP layer is replaced. Replies come from the literal-match test provider
(``feed_llm.mock_answer``), wrapped in each API's own response format (Anthropic: a streamed SSE message).

Dummy keys decide the outcome (no real key is ever accepted or needed):
    OpenAI     sk-test-valid-...       Anthropic  sk-ant-test-valid-...   accepted
               sk-test-quota-...                  sk-ant-test-quota-...   no quota or credit left
               sk-test-slow-...                   sk-ant-test-slow-...    the request times out
               anything else                      anything else           401 (rejected key)
Every request is also counted per host in ``SEEN`` so a test can check that a key went only to its own provider, and
its outbound fields (never the key) are kept in ``OUTBOUND``: model, effort fields, output format, the SDK retry count.

Model capabilities, so tests can check that the page offers only what a model supports:
    Anthropic: /v1/models reports ``capabilities`` per model (structured outputs, effort levels); /v1/messages refuses an
               effort field for a model without effort support (400).
    OpenAI:    gpt-5, gpt-5-mini, gpt-5-nano accept reasoning_effort minimal/low/medium/high; gpt-4.1-mini takes no
               reasoning_effort (400 unsupported_parameter); an invalid value is refused with the accepted values.
"""
from __future__ import annotations

import json
import time
from collections import Counter

import httpx

OPENAI_MODELS = ("gpt-5-mini", "gpt-5", "gpt-5-nano", "gpt-4.1-mini", "text-embedding-3-small", "gpt-4o-mini-tts",
                 "gpt-5-codex")
OPENAI_EFFORTS = {"gpt-5-mini": ("minimal", "low", "medium", "high"), "gpt-5": ("minimal", "low", "medium", "high"),
                  "gpt-5-nano": ("minimal", "low", "medium", "high")}
OPENAI_RESPONSES_ONLY = ("gpt-5-codex",)
ANTHROPIC_MODELS = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-3-5-haiku-20241022",
                    "claude-sonnet-4-5-20250929")
# effort levels each fake Anthropic model reports (empty: no effort support); structured outputs per model
ANTHROPIC_EFFORTS = {"claude-opus-5-5": ("low", "medium", "high", "xhigh", "max"),
                     "claude-sonnet-5-5": ("low", "medium", "high", "max"), "claude-haiku-5-5": (),
                     "claude-3-5-haiku-20241022": (), "claude-sonnet-4-5-20250929": ()}
ANTHROPIC_STRUCTURED = {"claude-3-5-haiku-20241022": False}
SEEN = Counter()          # (host, key kind) -> requests; a key kind is "openai-dummy" or "anthropic-dummy"
OUTBOUND = []             # one record per request: method, path, model, effort fields, format, retry count; never a key


def _capabilities(mid):
    eff = ANTHROPIC_EFFORTS.get(mid, ())
    yes = lambda b: {"supported": bool(b)}   # noqa: E731
    return {"batch": yes(True), "citations": yes(True), "code_execution": yes(False),
            "context_management": {"supported": False}, "image_input": yes(True), "pdf_input": yes(True),
            "structured_outputs": yes(ANTHROPIC_STRUCTURED.get(mid, True)), "thinking": {"supported": True},
            "effort": {"supported": bool(eff), **{lvl: yes(lvl in eff) for lvl in ("low", "medium", "high", "xhigh", "max")}}}


def _model_row(mid):
    return {"id": mid, "type": "model", "display_name": mid, "created_at": "2026-01-01T00:00:00Z",
            "capabilities": _capabilities(mid)}


def _record(request, kind):
    body = {}
    if request.method == "POST":
        try:
            body = json.loads(request.content)
        except ValueError:
            body = {}
    oc = body.get("output_config") if isinstance(body.get("output_config"), dict) else {}
    fmt = (body.get("response_format") or {}).get("type") or ((oc.get("format") or {}).get("type"))
    OUTBOUND.append({"host": request.url.host, "method": request.method, "path": request.url.path, "key_kind": kind,
                     "model": body.get("model"), "reasoning_effort": body.get("reasoning_effort"),
                     "effort": oc.get("effort"), "effort_sent": "reasoning_effort" in body or "effort" in oc,
                     "format": fmt, "fallbacks": body.get("fallbacks"),
                     "retry_count": request.headers.get("x-stainless-retry-count"),
                     "beta": request.headers.get("anthropic-beta")})
    del OUTBOUND[:-200]


def _key(request):
    auth = request.headers.get("authorization", "")
    return request.headers.get("x-api-key") or (auth[7:] if auth.lower().startswith("bearer ") else "")


def _task(payload, schema):
    props = (schema or {}).get("properties") or {}
    if "matches" in props:
        return "classify"
    if "assessments" in props:
        return "assess"
    if isinstance(payload, dict) and "your_plan" in payload:
        return "check"
    return "propose"


def _answer(system, user_text, schema):
    from feedctrl.feed_llm import mock_answer
    payload = json.loads(user_text)
    data = mock_answer(_task(payload, schema), payload)
    if "[[fake-options]]" in str(payload.get("request", "")):    # test hook: a question with two options to click
        pets = {"op": "adjust", "target": {"kind": "category", "value": "Pets"}, "value": "0.20000"}
        data = {"status": "needs_input", "message": "Which do you mean?", "changes": [], "edits": [], "removes": [],
                "assumptions": [], "search": [], "alternatives": [{"summary": "More Pets", "changes": [pets]},
                                                                   {"summary": "Just explain", "changes": []}]}
    props = (schema or {}).get("properties")
    if props and (schema or {}).get("additionalProperties") is False:
        data = {k: v for k, v in data.items() if k in props}
    return data


def _openai(request, key):
    if "test-slow" in key:
        raise httpx.ReadTimeout("fake timeout", request=request)
    if "test-quota" in key:
        return httpx.Response(429, json={"error": {"message": "You exceeded your current quota, please check your plan "
                                                   "and billing details.", "type": "insufficient_quota",
                                                   "code": "insufficient_quota"}})
    if not key.startswith("sk-test-valid"):
        return httpx.Response(401, json={"error": {"message": "Incorrect API key provided.", "type": "invalid_request_error",
                                                   "code": "invalid_api_key"}})
    path = request.url.path
    if request.method == "GET" and path == "/v1/models":
        ids = OPENAI_MODELS
        return httpx.Response(200, json={"object": "list", "data": [
            {"id": m, "object": "model", "owned_by": "fake", "created": 1} for m in ids]})
    if request.method == "GET" and path.startswith("/v1/models/"):
        mid = path.rsplit("/", 1)[1]
        if mid not in OPENAI_MODELS:
            return httpx.Response(404, json={"error": {"message": f"The model `{mid}` does not exist or you do not have "
                                                       "access to it.", "type": "invalid_request_error",
                                                       "code": "model_not_found"}})
        return httpx.Response(200, json={"id": mid, "object": "model", "owned_by": "fake"})
    if request.method == "POST" and path == "/v1/chat/completions":
        body = json.loads(request.content)
        model = body.get("model")
        if model in OPENAI_RESPONSES_ONLY:
            return httpx.Response(400, json={"error": {"message": "This model is only supported in v1/responses and not "
                                                       "in v1/chat/completions.", "type": "invalid_request_error",
                                                       "param": "model", "code": None}})
        if model not in OPENAI_MODELS:
            return httpx.Response(404, json={"error": {"message": f"The model `{model}` does not exist or you do not have "
                                                       "access to it.", "type": "invalid_request_error",
                                                       "code": "model_not_found"}})
        if "reasoning_effort" in body:
            accepted = OPENAI_EFFORTS.get(model)
            if not accepted:
                return httpx.Response(400, json={"error": {"message": "Unsupported parameter: 'reasoning_effort' is not "
                                                           "supported with this model.", "type": "invalid_request_error",
                                                           "param": "reasoning_effort", "code": "unsupported_parameter"}})
            if body["reasoning_effort"] not in accepted:
                listed = ", ".join(f"'{v}'" for v in accepted[:-1]) + f", and '{accepted[-1]}'"
                return httpx.Response(400, json={"error": {"message": f"Invalid value: '{body['reasoning_effort']}'. "
                                                           f"Supported values are: {listed}.", "type": "invalid_request_error",
                                                           "param": "reasoning_effort", "code": "invalid_value"}})
        system = next(m["content"] for m in body["messages"] if m["role"] == "system")
        user = next(m["content"] for m in body["messages"] if m["role"] == "user")
        data = _answer(system, user, body["response_format"]["json_schema"]["schema"])
        return httpx.Response(200, json={
            "id": "chatcmpl-fake", "object": "chat.completion", "created": int(time.time()), "model": body["model"],
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": json.dumps(data), "refusal": None}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 100, "total_tokens": 1100}})
    return httpx.Response(404, json={"error": {"message": f"fake API: no route {request.method} {path}"}})


def _sse(events):
    return "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events).encode()


def _anthropic(request, key):
    if "test-slow" in key:
        raise httpx.ReadTimeout("fake timeout", request=request)
    if "test-quota" in key:
        return httpx.Response(400, json={"type": "error", "error": {"type": "invalid_request_error", "message":
                                         "Your credit balance is too low to access the Anthropic API. Please go to "
                                         "Plans & Billing to upgrade or purchase credits."}})
    if not key.startswith("sk-ant-test-valid"):
        return httpx.Response(401, json={"type": "error", "error": {"type": "authentication_error",
                                                                   "message": "invalid x-api-key"}})
    path = request.url.path
    if request.method == "GET" and path == "/v1/models":
        # Paged like the real API (has_more / after_id); two models per page so a client must follow every page.
        after = request.url.params.get("after_id")
        start = ANTHROPIC_MODELS.index(after) + 1 if after in ANTHROPIC_MODELS else 0
        ids = ANTHROPIC_MODELS[start:start + 2]
        return httpx.Response(200, json={"data": [_model_row(m) for m in ids],
            "has_more": start + 2 < len(ANTHROPIC_MODELS), "first_id": ids[0], "last_id": ids[-1]})
    if request.method == "GET" and path.startswith("/v1/models/"):
        mid = path.rsplit("/", 1)[1]
        if mid not in ANTHROPIC_MODELS:
            return httpx.Response(404, json={"type": "error", "error": {"type": "not_found_error",
                                                                       "message": f"model: {mid}"}})
        return httpx.Response(200, json=_model_row(mid))
    if request.method == "POST" and path == "/v1/messages":
        body = json.loads(request.content)
        effort = (body.get("output_config") or {}).get("effort")
        if effort is not None and effort not in ANTHROPIC_EFFORTS.get(body.get("model"), ()):
            return httpx.Response(400, json={"type": "error", "error": {"type": "invalid_request_error", "message":
                                             f"output_config.effort: this model does not support effort '{effort}'."}})
        schema = body["output_config"]["format"]["schema"]
        system = body["system"] if isinstance(body["system"], str) else body["system"][0]["text"]
        user = body["messages"][0]["content"]
        user = user if isinstance(user, str) else user[0]["text"]
        text = json.dumps(_answer(system, user, schema))
        msg = {"id": "msg_fake", "type": "message", "role": "assistant", "model": body["model"], "content": [],
               "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1000, "output_tokens": 1}}
        events = [("message_start", {"type": "message_start", "message": msg}),
                  ("content_block_start", {"type": "content_block_start", "index": 0,
                                           "content_block": {"type": "text", "text": ""}}),
                  ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                           "delta": {"type": "text_delta", "text": text}}),
                  ("content_block_stop", {"type": "content_block_stop", "index": 0}),
                  ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                                     "usage": {"output_tokens": 100}}),
                  ("message_stop", {"type": "message_stop"})]
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=_sse(events))
    return httpx.Response(404, json={"type": "error", "error": {"type": "not_found_error",
                                                               "message": f"fake API: no route {request.method} {path}"}})


def handler(request):
    key = _key(request)
    kind = "anthropic-dummy" if key.startswith("sk-ant-") else "openai-dummy" if key.startswith("sk-") else "other"
    SEEN[(request.url.host, kind)] += 1
    _record(request, kind)
    if request.url.host == "api.openai.com":
        return _openai(request, key)
    if request.url.host == "api.anthropic.com":
        return _anthropic(request, key)
    return httpx.Response(502, json={"error": {"message": "fake API: unknown host"}})


def http_client(timeout):
    """An httpx client for one SDK client; the SDK's own timeout still applies to the fake slow keys."""
    return httpx.Client(transport=httpx.MockTransport(handler), timeout=timeout)
