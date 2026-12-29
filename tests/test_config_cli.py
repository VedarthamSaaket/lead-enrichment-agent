from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from lead_enrichment import cli
from lead_enrichment.agent import LeadEnrichmentAgent
from lead_enrichment.config import DEFAULT_PROVIDERS, Settings, _env_bool, _env_int
from lead_enrichment.models import CompanyIntel, DomainReport, PageSummary, TeamMember

LLM_ENV_KEYS = (
    "LLM_PROVIDER",
    "LLM_MODEL",
    "LLM_API_KEY",
    "LLM_BASE_URL",
    "GROQ_API_KEY",
    "OPENAI_API_KEY",
    "TOGETHER_API_KEY",
)


def _clear_llm_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in LLM_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def _report() -> DomainReport:
    return DomainReport(
        domain="acme.io",
        status="ok",
        company=CompanyIntel(
            company_name="Acme",
            company_overview="Acme builds tools. It serves developers.",
            target_audience="Developers",
            contact_emails=["hello@acme.io"],
            leadership=[
                TeamMember(
                    name="Jane Doe",
                    role="CTO",
                    linkedin_url="https://www.linkedin.com/in/jane-doe",
                )
            ],
            confidence_score=0.9,
            confidence_reason="Good coverage",
        ),
        pages=[
            PageSummary(url="https://acme.io", status_code=200, html_chars=1000, clean_chars=200)
        ],
        tokens_used=123,
        estimated_cost_usd=0.0005,
        duration_seconds=1.5,
    )


def test_env_helpers_handle_bad_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_INT", "not-an-int")
    assert _env_int("TEST_INT", 7) == 7
    monkeypatch.setenv("TEST_INT", "12")
    assert _env_int("TEST_INT", 7) == 12
    monkeypatch.delenv("TEST_BOOL", raising=False)
    assert _env_bool("TEST_BOOL", True) is True
    monkeypatch.setenv("TEST_BOOL", "yes")
    assert _env_bool("TEST_BOOL", False) is True
    monkeypatch.setenv("TEST_BOOL", "")
    assert _env_bool("TEST_BOOL", True) is True


def test_settings_load_provider_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test")
    monkeypatch.setenv("MAX_PAGES", "8")
    monkeypatch.setenv("PAGE_TIMEOUT_MS", "1234")
    monkeypatch.setenv("ENABLE_SEARCH", "off")
    settings = Settings.load()
    assert settings.provider == "groq"
    assert settings.model == DEFAULT_PROVIDERS["groq"]["model"]
    assert settings.api_key == "gsk-test"
    assert settings.max_pages == 8
    assert settings.page_timeout_ms == 1234
    assert settings.enable_search is False


def test_settings_load_missing_key_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_llm_env(monkeypatch)
    with pytest.raises(ValueError, match="missing API key"):
        Settings.load()


def test_settings_load_ollama_needs_no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_llm_env(monkeypatch)
    settings = Settings.load(provider="ollama", model="llama3.1", max_pages=3, enable_search=False)
    assert settings.provider == "ollama"
    assert settings.api_key == ""
    assert settings.max_pages == 3
    assert settings.enable_search is False


def test_settings_load_custom_provider_requires_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_llm_env(monkeypatch)
    monkeypatch.setenv("LLM_API_KEY", "k")
    monkeypatch.setenv("LLM_MODEL", "custom-model")
    with pytest.raises(ValueError, match="base_url"):
        Settings.load(provider="custom")
    monkeypatch.setenv("LLM_BASE_URL", "https://llm.example.com/v1")
    settings = Settings.load(provider="custom")
    assert settings.base_url == "https://llm.example.com/v1"
    assert settings.model == "custom-model"


def test_parse_args_and_domains_file(tmp_path: Path) -> None:
    domains_file = tmp_path / "domains.txt"
    domains_file.write_text("# comment\nExample.com\n\nexample.com\nother.io\n", encoding="utf-8")
    args = cli.parse_args(
        ["postman.com", "--domains-file", str(domains_file), "--no-search", "--quiet", "--csv", "o.csv"]
    )
    assert cli.load_domains_from_args(args) == ["postman.com", "example.com", "other.io"]
    assert args.no_search is True and args.quiet is True and args.csv_path == "o.csv"
    assert cli.load_domains_from_args(cli.parse_args(["acme.io"])) == ["acme.io"]


def test_payload_and_csv_flattening() -> None:
    settings = Settings(provider="groq", model="m", api_key="k")
    report = _report()
    payload = cli.report_to_payload([report], settings)
    totals = payload["totals"]
    assert totals["domains"] == 1 and totals["ok"] == 1
    assert totals["html_chars_crawled"] == 1000
    assert totals["context_compression_ratio"] == 0.2
    row = cli.report_to_csv_row(report)
    assert row["domain"] == "acme.io"
    assert "Jane Doe (CTO)" in str(row["leadership"])
    assert "linkedin.com/in/jane" in str(row["leadership"])
    assert row["contact_emails"] == "hello@acme.io"
    failed = cli.report_to_csv_row(DomainReport(domain="none.io", status="failed"))
    assert failed["company_name"] == "" and failed["leadership"] == ""


def test_write_csv_outputs_rows(tmp_path: Path) -> None:
    out = tmp_path / "out.csv"
    cli.write_csv(out, [_report()])
    text = out.read_text()
    assert "acme.io" in text and "confidence_score" in text
    cli.write_csv(out, [])


def test_main_end_to_end_with_fake_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)

    async def fake_run(self: Any, domains: list[str]) -> list[DomainReport]:
        return [_report() for _ in domains]

    monkeypatch.setattr(LeadEnrichmentAgent, "run", fake_run)
    json_out = tmp_path / "out.json"
    csv_out = tmp_path / "out.csv"
    code = cli.main(["acme.io", "--output", str(json_out), "--csv", str(csv_out), "--no-search", "-q"])
    assert code == 0
    payload = json.loads(json_out.read_text())
    assert payload["results"][0]["domain"] == "acme.io"
    assert csv_out.exists()
    assert capsys.readouterr().out == ""


def test_main_prints_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)

    async def fake_run(self: Any, domains: list[str]) -> list[DomainReport]:
        return [_report()]

    monkeypatch.setattr(LeadEnrichmentAgent, "run", fake_run)
    out = tmp_path / "out.json"
    assert cli.main(["acme.io", "--output", str(out)]) == 0
    stdout = capsys.readouterr().out
    assert "Lead Enrichment Agent" in stdout
    assert "Done: 1 ok" in stdout
    assert "context compression" in stdout


def test_main_errors(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(cli, "load_dotenv", lambda *a, **k: None)
    assert cli.main([]) == 2
    assert "provide at least one domain" in capsys.readouterr().err
    _clear_llm_env(monkeypatch)
    assert cli.main(["acme.io"]) == 2
    assert "configuration error" in capsys.readouterr().err


def test_main_handles_keyboard_interrupt(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)

    async def interrupted(self: Any, domains: list[str]) -> list[DomainReport]:
        raise KeyboardInterrupt

    monkeypatch.setattr(LeadEnrichmentAgent, "run", interrupted)
    assert cli.main(["acme.io"]) == 130
    assert "interrupted" in capsys.readouterr().err
