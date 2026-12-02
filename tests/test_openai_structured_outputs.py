"""Contract regression for strict OpenAI wire schemas; no keys or remote requests."""
from copy import deepcopy

from jsonschema import Draft202012Validator

from feedctrl.feed_llm import PROPOSAL_SCHEMA, validate_reply
from feedctrl.llm_providers import _openai_optional_nulls, _openai_strict_schema


def require_every_property(schema):
    if schema.get("type") == "object":
        assert schema["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"])
        for child in schema["properties"].values():
            require_every_property(child)
    if "items" in schema:
        require_every_property(schema["items"])
    for branch in schema.get("anyOf", []):
        require_every_property(branch)


def model_wire_value(value, schema):
    """Simulate OpenAI emitting explicit null for every unspecified optional property."""
    if "anyOf" in schema:
        # The supplied regression payload has just scalar branches or one non-null object branch.
        if isinstance(value, dict):
            branch = next(b for b in schema["anyOf"] if b["type"] == "object")
        elif isinstance(value, list):
            branch = next(b for b in schema["anyOf"] if b["type"] == "array")
        else:
            return value
        return model_wire_value(value, branch)
    if schema.get("type") == "object" and isinstance(value, dict):
        props = schema["properties"]
        return {key: model_wire_value(value.get(key), props[key]) for key in props}
    if "items" in schema and isinstance(value, list):
        return [model_wire_value(item, schema["items"]) for item in value]
    return value


def test_wire_schema_requires_nested_objects_and_preserves_app_contract():
    original = deepcopy(PROPOSAL_SCHEMA)
    wire = _openai_strict_schema(PROPOSAL_SCHEMA)
    assert original == PROPOSAL_SCHEMA
    Draft202012Validator.check_schema(wire)
    require_every_property(wire)
    # Reproduces the original error location: a nullable nested new item with required fields.
    nullable_item = wire["properties"]["changes"]["items"]["properties"]["item"]
    item_branch = next(b for b in nullable_item["anyOf"] if b["type"] == "object")
    assert set(item_branch["required"]) == {"title", "description", "categories", "tags", "your_categories"}
    with_item = {"status": "draft", "message": "", "changes": [
        {"op": "add_item", "item": {"title": "Blue bird", "description": "", "categories": [], "tags": []}},
        {"op": "place", "item_id": "new:1", "position": 2, "remember": False},
        {"op": "watch", "target": {"kind": "category", "value": "Pets"}, "then": {"op": "hide"}},
    ], "edits": [{"change_id": "old", "set": {"remember": False, "min": 0}, "clear": ["max"]}],
        "removes": [], "assumptions": [], "alternatives": [], "search": []}
    wire_data = model_wire_value(with_item, wire)
    Draft202012Validator(wire).validate(wire_data)
    recovered = _openai_optional_nulls(wire_data, PROPOSAL_SCHEMA)
    assert recovered == with_item
    assert validate_reply("propose", recovered, PROPOSAL_SCHEMA) == with_item



def test_responses_api_uses_the_same_strict_wire_contract_and_null_decoder():
    import json
    import httpx
    from feedctrl.llm_providers import OpenAICompatibleProvider

    saved = {"status": "draft", "message": "", "changes": [],
             "edits": [], "removes": [], "assumptions": [], "alternatives": [], "search": []}

    def respond(request):
        assert request.url.host == "api.openai.com" and request.url.path == "/v1/responses"
        fmt = json.loads(request.content)["text"]["format"]
        assert fmt["strict"] is True
        wire = fmt["schema"]
        require_every_property(wire)
        content = model_wire_value(saved, wire)
        Draft202012Validator(wire).validate(content)
        return httpx.Response(200, json={
            "id": "resp_local_test", "object": "response", "created_at": 0, "status": "completed",
            "model": "gpt-6.2-astra",
            "output": [{"id": "msg_local_test", "type": "message", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "text": json.dumps(content), "annotations": []}]}],
            "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
        })

    with httpx.Client(transport=httpx.MockTransport(respond)) as transport:
        p = OpenAICompatibleProvider("sk-test-only", model="gpt-6.2-astra", effort="max", http_client=transport)
        decoded, receipt = p.complete("propose", "system", {}, PROPOSAL_SCHEMA)
    assert decoded == saved and receipt["api"] == "responses"
