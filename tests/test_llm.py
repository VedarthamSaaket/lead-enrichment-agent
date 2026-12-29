from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest

from lead_enrichment.config import Settings
from lead_enrichment.llm import (
    LLMClient,
    LLMError,
    ToolCall,
    Usage,
    _parse_tool_call,
    _to_strict_schema,
    estimate_cost_usd,
    price_per_million,
)
from lead_enrichment.models import CompanyIntel

VALID_INTEL = {
    "company_name": "Acme",
    "company_overview": "Acme builds developer tools. It serves API teams.",
    "target_audience": "API teams",
    "contact_emails": ["hello@acme.io"],
    "leadership": [{"name": "Jane Doe", "role": "CTO", "linkedin_url": None}],
    "confidence_score": 0.8,
    "confidence_reason": "Clear evidence",
}


def _settings(**overrides: Any) -> Settings:
    defaults: dict[str, Any] = dict(
        provider="test", model="openai/gpt-oss-120b", api_key="k", base_url="http://localhost"
    )
    defaults.update(overrides)
    return Settings(**defaults)


def _response(
    content: str | None = None,
    *,
    prompt_tokens: int = 100,
    completion_tokens: int = 50,
    tool_calls: list[Any] | None = None,
) -> Any:
    message = SimpleNamespace(content=content, tool_calls=tool_calls)
    choice = SimpleNamespace(message=message)
    usage = SimpleNamespace(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens)
    return SimpleNamespace(choices=[choice], usage=usage)


def _api_error(
    cls: type[Exception], status: int, message: str = "err", headers: dict | None = None
) -> Exception:
    request = httpx.Request("POST", "https://api.example.com/chat")
    response = httpx.Response(status, request=request, headers=headers or {})
    return cls(message, response=response, body=None)  # type: ignore[call-arg]


class _FakeCompletions:
    def __init__(self, effects: list[Any]):
        self.effects = list(effects)
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        effect = self.effects.pop(0)
        if isinstance(effect, Exception):
            raise effect
        return effect


def _client(effects: list[Any], **settings_overrides: Any) -> tuple[LLMClient, _FakeCompletions]:
    client = LLMClient(_settings(llm_max_retries=2, **settings_overrides))
    completions = _FakeCompletions(effects)
    client._client = SimpleNamespace(chat=SimpleNamespace(completions=completions))  # type: ignore[assignment]
    return client, completions


def test_price_and_usage_helpers() -> None:
    assert price_per_million("openai/gpt-oss-120b") == (0.15, 0.75)
    assert price_per_million("gpt-4o-mini-2024-07-18") == (0.15, 0.60)
    assert price_per_million("unknown") == (0.0, 0.0)
    usage = Usage(prompt_tokens=10, completion_tokens=5, estimated_cost_usd=0.1)
    usage.add(Usage(prompt_tokens=1, completion_tokens=1, estimated_cost_usd=0.2))
    assert usage.total_tokens == 17
    assert usage.estimated_cost_usd == pytest.approx(0.3)


def test_extract_uses_strict_json_schema_and_returns_model() -> None:
    client, completions = _client([_response(json.dumps(VALID_INTEL), prompt_tokens=1000)])
    intel, usage = client.extract(CompanyIntel, "sys", "user")
    assert intel.company_name == "Acme"
    assert usage.total_tokens == 1050
    assert usage.estimated_cost_usd > 0
    response_format = completions.calls[0]["response_format"]
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["strict"] is True
    assert response_format["json_schema"]["schema"] == _to_strict_schema(CompanyIntel)


def test_extract_repairs_invalid_json_then_succeeds() -> None:
    bad = json.dumps({"company_name": "Acme"})
    good = json.dumps(VALID_INTEL)
    client, completions = _client([_response(bad), _response(good)])
    intel, usage = client.extract(CompanyIntel, "sys", "user")
    assert intel.company_name == "Acme"
    assert usage.total_tokens == 300
    repair_messages = completions.calls[1]["messages"]
    assert any("did not validate" in m["content"] for m in repair_messages)
    assert repair_messages[-2]["role"] == "assistant"


def test_extract_repairs_empty_response() -> None:
    client, completions = _client([_response(""), _response(json.dumps(VALID_INTEL))])
    intel, _usage = client.extract(CompanyIntel, "sys", "user")
    assert intel.company_name == "Acme"
    repair_prompt = completions.calls[1]["messages"][-1]["content"]
    assert "empty" in repair_prompt


def test_extract_raises_after_two_invalid_responses() -> None:
    client, _ = _client([_response("{}"), _response("{}")])
    with pytest.raises(LLMError, match="did not validate"):
        client.extract(CompanyIntel, "sys", "user")


def test_extract_downgrades_schema_mode_to_json_object() -> None:
    bad_request = _api_error(openai.BadRequestError, 400, "response_format json_schema unsupported")
    client, completions = _client([bad_request, _response(json.dumps(VALID_INTEL))])
    intel, _usage = client.extract(CompanyIntel, "sys", "user")
    assert intel.company_name == "Acme"
    assert client._mode == "json_object"
    assert completions.calls[0]["response_format"]["type"] == "json_schema"
    assert completions.calls[1]["response_format"] == {"type": "json_object"}
    assert "JSON Schema" in completions.calls[1]["messages"][0]["content"]


def test_extract_downgrades_to_plain_mode_and_then_raises() -> None:
    first = _api_error(openai.BadRequestError, 400, "json_schema unsupported")
    second = _api_error(openai.BadRequestError, 400, "json_object unsupported")
    client, completions = _client([first, second, _response(json.dumps(VALID_INTEL))])
    intel, _usage = client.extract(CompanyIntel, "sys", "user")
    assert intel.company_name == "Acme"
    assert client._mode == "plain"
    assert "response_format" not in completions.calls[2]
    plain_fail, _ = _client([first, second, _api_error(openai.BadRequestError, 400, "still unsupported")])
    with pytest.raises(LLMError, match="LLM rejected"):
        plain_fail.extract(CompanyIntel, "sys", "user")


def test_call_with_backoff_retries_transient_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slept: list[float] = []
    monkeypatch.setattr("lead_enrichment.llm.time.sleep", lambda seconds: slept.append(seconds))
    effects = [
        _api_error(openai.RateLimitError, 429, headers={"retry-after": "1.5"}),
        _api_error(openai.InternalServerError, 500),
        _response('{"ok": true}'),
    ]
    client, completions = _client(effects)
    response = client._call_with_backoff([{"role": "user", "content": "hi"}], None, 10)
    assert response.choices
    assert len(completions.calls) == 3
    assert slept[0] == 1.5
    assert len(slept) == 2


def test_call_with_backoff_retries_timeouts_and_connection_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("lead_enrichment.llm.time.sleep", lambda seconds: None)
    request = httpx.Request("POST", "https://api.example.com/chat")
    effects = [
        openai.APITimeoutError(request=request),
        openai.APIConnectionError(request=request),
        _response("{}"),
    ]
    client, _ = _client(effects)
    assert client._call_with_backoff([], None, 10).choices


def test_call_with_backoff_exhausts_retries_and_wraps_auth_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("lead_enrichment.llm.time.sleep", lambda seconds: None)
    request = httpx.Request("POST", "https://api.example.com/chat")
    client, _ = _client([openai.APITimeoutError(request=request)] * 3)
    with pytest.raises(LLMError, match="failed after 3 attempts"):
        client._call_with_backoff([], None, 10)
    auth_client, _ = _client([_api_error(openai.AuthenticationError, 401, "bad key")])
    with pytest.raises(LLMError, match="authentication failed"):
        auth_client._call_with_backoff([], None, 10)
    bad_client, _ = _client([_api_error(openai.BadRequestError, 400, "bad request")])
    with pytest.raises(openai.BadRequestError):
        bad_client._call_with_backoff([], None, 10)


def test_tool_call_parses_tool_call_and_usage() -> None:
    tool_call = SimpleNamespace(
        function=SimpleNamespace(name="search_linkedin", arguments='{"name": "Jane Doe"}')
    )
    client, completions = _client([_response(tool_calls=[tool_call])])
    parsed, usage = client.tool_call("sys", "user", tools=[{"type": "function"}])
    assert parsed == ToolCall("search_linkedin", {"name": "Jane Doe"})
    assert usage.total_tokens == 150
    assert completions.calls[0]["tools"] == [{"type": "function"}]


def test_tool_call_returns_none_without_tool_calls() -> None:
    client, _ = _client([_response("no tools")])
    parsed, _usage = client.tool_call("sys", "user", tools=[])
    assert parsed is None


def test_tool_call_wraps_request_failure() -> None:
    client, _ = _client([_api_error(openai.BadRequestError, 400, "bad tool request")])
    with pytest.raises(LLMError, match="tool-call request failed"):
        client.tool_call("sys", "user", tools=[])


def test_parse_tool_call_edge_cases() -> None:
    empty = SimpleNamespace(tool_calls=[])
    assert _parse_tool_call(empty) is None
    bad_json = SimpleNamespace(
        tool_calls=[SimpleNamespace(function=SimpleNamespace(name="crawl_url", arguments="not json"))]
    )
    assert _parse_tool_call(bad_json) == ToolCall("crawl_url", {})
    non_dict = SimpleNamespace(
        tool_calls=[SimpleNamespace(function=SimpleNamespace(name="finish", arguments='["x"]'))]
    )
    assert _parse_tool_call(non_dict) == ToolCall("finish", {})
    dict_args = SimpleNamespace(
        tool_calls=[SimpleNamespace(function=SimpleNamespace(name="finish", arguments={"a": 1}))]
    )
    assert _parse_tool_call(dict_args) == ToolCall("finish", {"a": 1})


def test_with_schema_hint_inserts_system_message_when_missing() -> None:
    hinted = LLMClient._with_schema_hint([{"role": "user", "content": "hi"}], {"type": "object"})
    assert hinted[0]["role"] == "system"
    assert "JSON Schema" in hinted[0]["content"]
    assert hinted[1]["role"] == "user"


def test_estimate_cost_for_known_model() -> None:
    assert estimate_cost_usd("gpt-4o", 1_000_000, 1_000_000) == pytest.approx(12.5)
