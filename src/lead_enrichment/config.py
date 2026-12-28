"""Environment-driven configuration for the lead-enrichment agent."""

from __future__ import annotations

import os
from dataclasses import dataclass

DEFAULT_PROVIDERS: dict[str, dict[str, str]] = {
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "api_key_env": "GROQ_API_KEY",
        "model": "openai/gpt-oss-120b",
    },
    "openai": {
        "base_url": "https://api.openai.com/v1",
        "api_key_env": "OPENAI_API_KEY",
        "model": "gpt-4o-mini",
    },
    "together": {
        "base_url": "https://api.together.xyz/v1",
        "api_key_env": "TOGETHER_API_KEY",
        "model": "meta-llama/Llama-3.3-70B-Instruct-Turbo",
    },
    "ollama": {
        "base_url": "http://localhost:11434/v1",
        "api_key_env": "",
        "model": "llama3.1",
    },
}

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def _env_int(name: str, default: int) -> int:
    """Read an integer environment variable, falling back to a default."""
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    """Read a boolean environment variable (1/true/yes/on), falling back to a default."""
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _resolve_llm(provider: str | None, model: str | None) -> tuple[str, str, str, str]:
    """Resolve provider name, model, API key and base URL from arguments/env."""
    name = (provider or os.getenv("LLM_PROVIDER") or "groq").strip().lower()
    defaults = DEFAULT_PROVIDERS.get(name) or {
        "base_url": os.getenv("LLM_BASE_URL", ""),
        "api_key_env": "LLM_API_KEY",
        "model": os.getenv("LLM_MODEL", ""),
    }
    resolved_model = model or os.getenv("LLM_MODEL") or defaults["model"]
    api_key = os.getenv("LLM_API_KEY") or (
        os.getenv(defaults["api_key_env"], "") if defaults["api_key_env"] else ""
    )
    base_url = os.getenv("LLM_BASE_URL") or defaults["base_url"]
    if name != "ollama" and not api_key:
        key_env = defaults["api_key_env"] or "LLM_API_KEY"
        raise ValueError(f"missing API key for provider '{name}': set {key_env} in .env")
    if not base_url or not resolved_model:
        raise ValueError("LLM base_url and model must be set (LLM_BASE_URL / LLM_MODEL)")
    return name, resolved_model, api_key, base_url


@dataclass
class Settings:
    """Runtime settings; construct via Settings.load() to merge env and CLI overrides."""

    provider: str = "groq"
    model: str = "openai/gpt-oss-120b"
    api_key: str = ""
    base_url: str = "https://api.groq.com/openai/v1"
    max_pages: int = 5
    page_timeout_ms: int = 25000
    settle_ms: int = 1200
    domain_budget_s: int = 90
    max_page_chars: int = 8000
    max_total_chars: int = 24000
    enable_search: bool = True
    llm_timeout_s: float = 60.0
    llm_max_retries: int = 3
    max_output_tokens: int = 1400
    user_agent: str = USER_AGENT

    @classmethod
    def load(
        cls,
        *,
        provider: str | None = None,
        model: str | None = None,
        max_pages: int | None = None,
        enable_search: bool | None = None,
    ) -> Settings:
        """Build Settings from CLI overrides, environment variables and defaults."""
        name, resolved_model, api_key, base_url = _resolve_llm(provider, model)
        return cls(
            provider=name,
            model=resolved_model,
            api_key=api_key,
            base_url=base_url,
            max_pages=max_pages if max_pages is not None else _env_int("MAX_PAGES", 5),
            page_timeout_ms=_env_int("PAGE_TIMEOUT_MS", 25000),
            enable_search=(
                enable_search if enable_search is not None else _env_bool("ENABLE_SEARCH", True)
            ),
        )
