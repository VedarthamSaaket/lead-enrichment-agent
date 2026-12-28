"""OpenAI-compatible LLM client with strict structured outputs, tool calls and cost tracking."""

from __future__ import annotations

import contextlib
import json
import time
from dataclasses import dataclass, field
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from .config import Settings

T = TypeVar("T", bound=BaseModel)

# Approximate USD per 1M tokens (input, output). Best-effort estimates only.
PRICE_TABLE_USD_PER_MILLION: dict[str, tuple[float, float]] = {
    "openai/gpt-oss-120b": (0.15, 0.75),
    "openai/gpt-oss-20b": (0.10, 0.50),
    "llama-3.3-70b-versatile": (0.59, 0.79),
    "llama-3.1-8b-instant": (0.05, 0.08),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "meta-llama/Llama-3.3-70B-Instruct-Turbo": (0.88, 0.88),
    "llama3.1": (0.0, 0.0),
}


class LLMError(RuntimeError):
    """Raised when an LLM request fails after retries or validation cannot be repaired."""


@dataclass
class ToolCall:
    """One tool invocation chosen by the planner model."""

    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class Usage:
    """Token usage and estimated USD cost for one or more LLM calls."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    estimated_cost_usd: float = 0.0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def add(self, other: Usage) -> None:
        """Accumulate another usage record into this one."""
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.estimated_cost_usd = round(self.estimated_cost_usd + other.estimated_cost_usd, 6)


def price_per_million(model: str) -> tuple[float, float]:
    """Return (input, output) USD-per-million-token prices for a model, or (0, 0)."""
    key = model.lower()
    for name, price in PRICE_TABLE_USD_PER_MILLION.items():
        if name.lower() == key:
            return price
    for name, price in PRICE_TABLE_USD_PER_MILLION.items():
        if name.lower() in key or key in name.lower():
            return price
    return (0.0, 0.0)


def estimate_cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    """Estimate USD cost from token counts and the model price table."""
    price_in, price_out = price_per_million(model)
    cost = prompt_tokens / 1_000_000 * price_in + completion_tokens / 1_000_000 * price_out
    return round(cost, 6)


def _usage_from_response(response: Any, model: str) -> Usage:
    """Build a Usage record from an OpenAI-compatible response object."""
    raw = getattr(response, "usage", None)
    prompt_tokens = int(getattr(raw, "prompt_tokens", 0) or 0)
    completion_tokens = int(getattr(raw, "completion_tokens", 0) or 0)
    return Usage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        estimated_cost_usd=estimate_cost_usd(model, prompt_tokens, completion_tokens),
    )


def _to_strict_schema(model_cls: type[BaseModel]) -> dict[str, Any]:
    """Make a Pydantic JSON schema acceptable for strict structured outputs."""
    schema: dict[str, Any] = model_cls.model_json_schema()

    def walk(node: Any) -> None:
        """Recursively enforce strict-object settings on schema nodes."""
        if not isinstance(node, dict):
            return
        if node.get("type") == "object" or "properties" in node:
            node["additionalProperties"] = False
            props = node.get("properties") or {}
            node["required"] = list(props.keys())
            for prop in props.values():
                walk(prop)
        for key in ("anyOf", "oneOf", "allOf"):
            for item in node.get(key, []):
                walk(item)
        if "items" in node:
            walk(node["items"])
        for definition in (node.get("$defs") or {}).values():
            walk(definition)
        node.pop("default", None)

    walk(schema)
    return schema


def _brief_error(exc: Exception | None) -> str:
    """Shorten an exception to a single readable line."""
    if exc is None:
        return "unknown error"
    return f"{type(exc).__name__}: {str(exc)[:300]}"


def _parse_tool_call(message: Any) -> ToolCall | None:
    """Parse the first tool call from an OpenAI-style chat message."""
    tool_calls = getattr(message, "tool_calls", None) or []
    if not tool_calls:
        return None
    call = tool_calls[0]
    name = getattr(call.function, "name", "") or ""
    raw_args = getattr(call.function, "arguments", "") or "{}"
    try:
        arguments = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
    except (json.JSONDecodeError, TypeError, ValueError):
        arguments = {}
    return ToolCall(name=name, arguments=arguments if isinstance(arguments, dict) else {})


class LLMClient:
    """OpenAI-compatible client (Groq / OpenAI / Together / Ollama) with strict JSON output."""

    def __init__(self, settings: Settings) -> None:
        """Create the OpenAI-compatible client and start in json_schema mode."""
        from openai import OpenAI

        self.settings = settings
        self.model = settings.model
        self._client = OpenAI(
            api_key=settings.api_key or "not-needed",
            base_url=settings.base_url,
            timeout=settings.llm_timeout_s,
            max_retries=0,
        )
        self._mode = "json_schema"  # json_schema -> json_object -> plain
        self.usage = Usage()

    def extract(
        self,
        model_cls: type[T],
        system_prompt: str,
        user_prompt: str,
        max_output_tokens: int | None = None,
    ) -> tuple[T, Usage]:
        """Extract a strictly validated Pydantic model from the LLM, repairing invalid JSON."""
        schema = _to_strict_schema(model_cls)
        max_tokens = max_output_tokens or self.settings.max_output_tokens
        messages = self._initial_messages(system_prompt, user_prompt)
        total_usage = Usage()
        last_error: Exception | None = None
        for _ in range(2):
            response, call_usage = self._chat(messages, model_cls.__name__, schema, max_tokens)
            total_usage.add(call_usage)
            content = (response.choices[0].message.content or "").strip()
            try:
                return model_cls.model_validate_json(content), total_usage
            except ValidationError as exc:
                last_error = exc
                messages = self._repair_messages(messages, content, exc)
        raise LLMError(f"model output did not validate after retry: {_brief_error(last_error)}")

    def tool_call(
        self,
        system_prompt: str,
        user_prompt: str,
        tools: list[dict[str, Any]],
        max_output_tokens: int = 200,
    ) -> tuple[ToolCall | None, Usage]:
        """Ask the model to choose one tool call from the provided tool schema list."""
        messages = self._initial_messages(system_prompt, user_prompt)
        try:
            response = self._call_with_backoff(
                messages,
                response_format=None,
                max_tokens=max_output_tokens,
                extra={"tools": tools, "tool_choice": "auto"},
            )
        except Exception as exc:
            raise LLMError(f"tool-call request failed: {_brief_error(exc)}") from exc
        return _parse_tool_call(response.choices[0].message), _usage_from_response(response, self.model)

    @staticmethod
    def _initial_messages(system_prompt: str, user_prompt: str) -> list[dict[str, str]]:
        return [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

    @staticmethod
    def _repair_messages(
        messages: list[dict[str, str]], content: str, exc: ValidationError
    ) -> list[dict[str, str]]:
        """Build a follow-up conversation asking the model to fix invalid JSON."""
        if not content:
            reminder = "Your previous response was empty. Return ONLY the JSON object."
            return [*messages[:2], {"role": "user", "content": reminder}]
        return [
            *messages[:2],
            {"role": "assistant", "content": content[:4000]},
            {
                "role": "user",
                "content": (
                    "Your previous JSON did not validate against the schema. "
                    f"Validation errors:\n{str(exc)[:1200]}\n\n"
                    "Return ONLY a corrected JSON object with every required field."
                ),
            },
        ]

    def _chat(
        self,
        messages: list[dict[str, str]],
        schema_name: str,
        schema: dict[str, Any],
        max_tokens: int,
    ) -> tuple[Any, Usage]:
        """Call the model, downgrading response_format modes when a provider rejects one."""
        from openai import BadRequestError

        while True:
            response_format, call_messages = self._format_for_mode(messages, schema_name, schema)
            try:
                response = self._call_with_backoff(call_messages, response_format, max_tokens)
                return response, _usage_from_response(response, self.model)
            except BadRequestError as exc:
                if self._mode == "plain":
                    raise LLMError(f"LLM rejected the request: {str(exc)[:300]}") from exc
                self._mode = "json_object" if self._mode == "json_schema" else "plain"

    def _format_for_mode(
        self, messages: list[dict[str, str]], schema_name: str, schema: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, list[dict[str, str]]]:
        """Return (response_format, messages) for the current structured-output mode."""
        if self._mode == "json_schema":
            schema_spec = {"name": schema_name, "strict": True, "schema": schema}
            return {"type": "json_schema", "json_schema": schema_spec}, messages
        hinted = self._with_schema_hint(messages, schema)
        if self._mode == "json_object":
            return {"type": "json_object"}, hinted
        return None, hinted

    def _call_with_backoff(
        self,
        messages: list[dict[str, str]],
        response_format: dict[str, Any] | None,
        max_tokens: int,
        extra: dict[str, Any] | None = None,
    ) -> Any:
        """Call chat completions, retrying transient errors with exponential backoff."""
        import openai

        retries = max(self.settings.llm_max_retries, 0)
        last_exc: Exception | None = None
        for attempt in range(retries + 1):
            kwargs = self._request_kwargs(messages, response_format, max_tokens, extra)
            try:
                return self._client.chat.completions.create(**kwargs)
            except openai.BadRequestError:
                raise
            except openai.AuthenticationError as exc:
                raise LLMError(f"authentication failed: {str(exc)[:200]}") from exc
            except openai.APIStatusError as exc:
                if exc.status_code != 429 and exc.status_code < 500:
                    raise
                last_exc = exc
                self._sleep_before_retry(exc, attempt)
            except (openai.APITimeoutError, openai.APIConnectionError) as exc:
                last_exc = exc
                self._sleep_before_retry(exc, attempt)
        raise LLMError(
            f"LLM request failed after {retries + 1} attempts: {str(last_exc)[:250]}"
        )

    def _request_kwargs(
        self,
        messages: list[dict[str, str]],
        response_format: dict[str, Any] | None,
        max_tokens: int,
        extra: dict[str, Any] | None,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.0,
            "max_tokens": max_tokens,
        }
        if response_format is not None:
            kwargs["response_format"] = response_format
        if extra:
            kwargs.update(extra)
        return kwargs

    @staticmethod
    def _sleep_before_retry(exc: Exception, attempt: int) -> None:
        """Sleep with exponential backoff, honoring Retry-After headers when present."""
        wait = float(min(2 ** attempt, 8))
        headers = getattr(getattr(exc, "response", None), "headers", None) or {}
        retry_after = headers.get("retry-after")
        if retry_after:
            with contextlib.suppress(ValueError):
                wait = min(float(retry_after), 30.0)
        time.sleep(wait)

    @staticmethod
    def _with_schema_hint(
        messages: list[dict[str, str]], schema: dict[str, Any]
    ) -> list[dict[str, str]]:
        """Append the JSON schema to the system prompt for plain/json_object modes."""
        hint = (
            "\n\nRespond with a single valid JSON object only (no markdown fences) "
            "that matches this JSON Schema:\n" + json.dumps(schema)
        )
        updated = [dict(message) for message in messages]
        if updated and updated[0].get("role") == "system":
            updated[0]["content"] = updated[0]["content"] + hint
        else:
            updated.insert(0, {"role": "system", "content": hint.strip()})
        return updated
