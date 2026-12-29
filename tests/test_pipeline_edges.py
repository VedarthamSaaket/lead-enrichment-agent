from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace
from typing import Any, cast

import pytest

from lead_enrichment.agent import LeadEnrichmentAgent
from lead_enrichment.config import Settings
from lead_enrichment.crawler import Crawler
from lead_enrichment.fetcher import PageContent, PageFetcher, url_key
from lead_enrichment.llm import LLMClient, ToolCall, Usage
from lead_enrichment.models import CompanyIntel, TeamMember
from lead_enrichment.planner import EnrichmentState


def _settings(**overrides: Any) -> Settings:
    defaults: dict[str, Any] = dict(
        provider="test",
        model="m",
        api_key="k",
        base_url="http://localhost",
        enable_search=False,
        max_pages=5,
    )
    defaults.update(overrides)
    return Settings(**defaults)


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def _intel(**overrides: Any) -> CompanyIntel:
    defaults: dict[str, Any] = dict(
        company_name="Acme",
        company_overview="Acme builds tools. It serves developers.",
        target_audience="Developers",
        contact_emails=["hello@acme.io"],
        leadership=[TeamMember(name="Jane Doe", role="CTO", linkedin_url="https://www.linkedin.com/in/jane")],
        confidence_score=0.9,
        confidence_reason="good",
    )
    defaults.update(overrides)
    return CompanyIntel(**defaults)


class _FakeLLM:
    def __init__(self, intel: CompanyIntel | None = None, *, extract_raises: Exception | None = None):
        self.intel = intel or _intel()
        self.extract_raises = extract_raises
        self.extract_calls = 0

    def extract(self, *args: Any, **kwargs: Any) -> tuple[CompanyIntel, Usage]:
        self.extract_calls += 1
        if self.extract_raises is not None:
            raise self.extract_raises
        return self.intel, Usage(prompt_tokens=50, completion_tokens=20, estimated_cost_usd=0.0001)

    def tool_call(self, *args: Any, **kwargs: Any) -> tuple[ToolCall, Usage]:
        return ToolCall("finish", {}), Usage()


class _FakeSearch:
    backend = "fake"
    last_error = None

    def __init__(self, close_raises: bool = False):
        self.close_raises = close_raises
        self.closed = False

    async def find_linkedin(self, name: str, company: str, domain_root: str) -> str | None:
        return None

    async def aclose(self) -> None:
        self.closed = True
        if self.close_raises:
            raise RuntimeError("close failed")


class _FakeCrawler:
    def __init__(
        self,
        pages: list[PageContent] | None = None,
        pages_by_domain: dict[str, list[PageContent]] | None = None,
    ):
        self.pages = pages or []
        self.pages_by_domain = pages_by_domain or {}
        self.last_candidates: list[tuple[str, int]] = []
        self.crawled: list[str] = []

    async def __aenter__(self) -> _FakeCrawler:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def crawl_site(self, domain: str) -> tuple[list[PageContent], list[str], list[str]]:
        self.crawled.append(domain)
        pages = self.pages_by_domain.get(domain, self.pages)
        return list(pages), [], []

    async def fetch_single(self, url: str) -> PageContent:
        return PageContent(url=url, text="extra " * 50, clean_chars=300, html_chars=800)


def _page(**overrides: Any) -> PageContent:
    defaults: dict[str, Any] = dict(
        url="https://acme.io",
        final_url="https://acme.io/",
        status_code=200,
        title="Acme",
        text="Acme builds developer tools for API teams. " * 10,
        html_chars=9000,
        clean_chars=410,
        emails=["hello@acme.io"],
    )
    defaults.update(overrides)
    return PageContent(**defaults)


def test_run_closes_search_with_errors_suppressed() -> None:
    search = _FakeSearch(close_raises=True)
    agent = LeadEnrichmentAgent(_settings(), llm=cast(LLMClient, _FakeLLM()), search=cast(Any, search))
    agent.crawler = cast(Crawler, _FakeCrawler([_page()]))
    reports = _run(agent.run(["acme.io"]))
    assert len(reports) == 1 and reports[0].status == "ok"
    assert search.closed is True


def test_enrich_isolated_catches_unexpected_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    async def boom(self: Any, domain: str) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(LeadEnrichmentAgent, "enrich", boom)
    agent = LeadEnrichmentAgent(_settings(), llm=cast(LLMClient, _FakeLLM()), search=None)
    report = _run(agent._enrich_isolated("bad.io"))
    assert report.status == "failed"
    assert "unexpected error" in report.errors[0]


def test_enrich_empty_domain_and_empty_crawl() -> None:
    agent = LeadEnrichmentAgent(_settings(), llm=cast(LLMClient, _FakeLLM()), search=None)
    crawler = _FakeCrawler([])
    agent.crawler = cast(Crawler, crawler)
    empty_report = _run(agent.enrich("  "))
    assert empty_report.status == "failed" and crawler.crawled == []
    no_pages = _run(agent.enrich("empty.io"))
    assert no_pages.status == "failed"
    assert any("no usable page content" in error for error in no_pages.errors)


def test_apply_extra_pages_success_failure_and_token_gate() -> None:
    llm = _FakeLLM()
    agent = LeadEnrichmentAgent(_settings(), llm=cast(LLMClient, llm), search=None)
    state = EnrichmentState(domain="acme.io", started=0.0)
    usable = [_page()]
    new_page = _page(url="https://acme.io/team", final_url="https://acme.io/team", emails=["team@acme.io"])
    extended = _intel(company_name="Acme Extended")
    llm.intel = extended
    result = _run(agent._apply_extra_pages(state, _intel(), usable, [new_page]))
    assert result.company_name == "Acme Extended"
    assert llm.extract_calls == 1

    failing_llm = _FakeLLM(extract_raises=RuntimeError("rate limit"))
    agent2 = LeadEnrichmentAgent(_settings(), llm=cast(LLMClient, failing_llm), search=None)
    state2 = EnrichmentState(domain="acme.io", started=0.0)
    kept = _intel()
    result2 = _run(agent2._apply_extra_pages(state2, kept, [_page()], [new_page]))
    assert result2 is kept
    assert any("re-extraction failed" in step for step in state2.steps)

    no_new_evidence = _page(url="https://acme.io/about", final_url="https://acme.io/about", emails=[])
    state3 = EnrichmentState(domain="acme.io", started=0.0)
    kept3 = _intel()
    result3 = _run(agent2._apply_extra_pages(state3, kept3, [_page()], [no_new_evidence]))
    assert result3 is kept3
    assert any("skipped re-extraction" in step for step in state3.steps)


def test_worth_reextracting_branches() -> None:
    agent = LeadEnrichmentAgent(_settings(), llm=cast(LLMClient, _FakeLLM()), search=None)
    existing = [_page()]
    assert agent._worth_reextracting(_intel(), existing, [_page(emails=["new@acme.io"])]) is True
    assert agent._worth_reextracting(_intel(leadership=[]), existing, [_page(emails=[])]) is True
    assert agent._worth_reextracting(_intel(confidence_score=0.4), existing, [_page(emails=[])]) is True
    assert agent._worth_reextracting(_intel(), existing, [_page(emails=[])]) is False


def test_normalize_intel_dedupes_and_clamps() -> None:
    intel = _intel(
        company_name="Acme\u2011Inc",
        confidence_score=2.5,
        contact_emails=["Hello@Acme.io", "hello@acme.io", "bad"],
        leadership=[
            TeamMember(name="Jane Doe", role="CTO", linkedin_url="https://example.com/in/jane"),
            TeamMember(name=" jane doe ", role="CTO", linkedin_url="https://www.linkedin.com/in/jane-doe/"),
            TeamMember(name="", role="Ghost", linkedin_url=None),
        ],
    )
    LeadEnrichmentAgent._normalize_intel(intel)
    assert intel.company_name == "Acme-Inc"
    assert intel.confidence_score == 1.0
    assert intel.contact_emails == ["hello@acme.io"]
    assert len(intel.leadership) == 1
    assert intel.leadership[0].linkedin_url is None


class _FakeFetcher:
    def __init__(self, pages: list[PageContent] | None = None):
        self.pages = list(pages or [])
        self.browser_available = False
        self.browser_error = None
        self.started = False
        self.closed = False

    async def start(self) -> None:
        self.started = True

    async def close(self) -> None:
        self.closed = True

    async def safe_context(self, warnings: list[str]) -> Any:
        return "ctx"

    async def fetch_page(self, context: Any, url: str, warnings: list[str]) -> PageContent:
        return self.pages.pop(0)

    async def fetch_single(self, url: str) -> PageContent:
        return PageContent(url=url, text="single", clean_chars=6, html_chars=10)


def test_crawler_context_manager_and_fetch_single_delegate() -> None:
    crawler = Crawler(_settings())
    fake = _FakeFetcher()
    crawler.fetcher = cast(Any, fake)

    async def scenario() -> PageContent:
        async with crawler as entered:
            assert entered is crawler
            return await entered.fetch_single("https://acme.io/x")

    page = _run(scenario())
    assert fake.started is True and fake.closed is True
    assert page.text == "single"


def test_crawler_subpages_handles_budget_visited_blocked_errors_and_discovery() -> None:
    budget_crawler = Crawler(_settings(domain_budget_s=0))
    fake = _FakeFetcher([])
    budget_crawler.fetcher = cast(Any, fake)
    warnings: list[str] = []
    steps: list[str] = []
    _run(budget_crawler._crawl_subpages(None, {"https://acme.io/about": 9}, set(), [], steps, warnings))
    assert any("time budget" in warning for warning in warnings)
    _run(budget_crawler.close())

    blocked_page = PageContent(url="https://acme.io/b", blocked=True, status_code=403)
    error_page = PageContent(url="https://acme.io/c", error="HTTP 404")
    discovered_page = PageContent(
        url="https://acme.io/d",
        final_url="https://acme.io/d",
        text="ok",
        links=[
            {"href": "https://acme.io/contact", "text": "Contact"},
            {"href": "https://acme.io/a", "text": "About"},
        ],
    )
    contact_page = PageContent(url="https://acme.io/contact", text="contact", links=[])
    crawler = Crawler(_settings(max_pages=10, domain_budget_s=60))
    crawler.fetcher = cast(Any, _FakeFetcher([blocked_page, error_page, discovered_page, contact_page]))
    pool = {
        "https://acme.io/a": 10,
        "https://acme.io/b": 9,
        "https://acme.io/c": 8,
        "https://acme.io/d": 7,
    }
    visited = {url_key("https://acme.io/a")}
    pages: list[PageContent] = []
    warnings2: list[str] = []
    steps2: list[str] = []
    _run(crawler._crawl_subpages("ctx", pool, visited, pages, steps2, warnings2))
    assert [page.url for page in pages] == [
        "https://acme.io/b",
        "https://acme.io/d",
        "https://acme.io/contact",
    ]
    assert any("blocked" in warning for warning in warnings2)
    assert any("HTTP 404" in warning for warning in warnings2)
    assert any("dynamic discovery: +1 candidate" in step for step in steps2)
    _run(crawler.close())


class _FakePWContext:
    def __init__(self) -> None:
        self.scripts: list[str] = []
        self.closed = False

    async def add_init_script(self, script: str) -> None:
        self.scripts.append(script)

    async def close(self) -> None:
        self.closed = True


class _FakeBrowserLifecycle:
    def __init__(self) -> None:
        self.closed = False
        self.context_kwargs: dict[str, Any] = {}

    async def new_context(self, **kwargs: Any) -> _FakePWContext:
        self.context_kwargs = kwargs
        return _FakePWContext()

    async def close(self) -> None:
        self.closed = True


class _FakePlaywright:
    def __init__(self, browser: _FakeBrowserLifecycle, *, fail: bool = False) -> None:
        self.browser = browser
        self.fail = fail
        self.stopped = False
        self.chromium = SimpleNamespace(launch=self._launch)

    async def _launch(self, **kwargs: Any) -> _FakeBrowserLifecycle:
        if self.fail:
            raise RuntimeError("no chromium")
        return self.browser

    async def start(self) -> _FakePlaywright:
        return self

    async def stop(self) -> None:
        self.stopped = True


def test_fetcher_browser_lifecycle_success_and_launch_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    browser = _FakeBrowserLifecycle()
    pw = _FakePlaywright(browser)
    monkeypatch.setitem(sys.modules, "playwright.async_api", SimpleNamespace(async_playwright=lambda: pw))
    fetcher = PageFetcher(_settings())
    _run(fetcher.start())
    assert fetcher.browser_available is True
    context = _run(fetcher.new_context())
    assert context.scripts
    assert browser.context_kwargs["locale"] == "en-US"
    assert _run(fetcher.safe_context([])) is not None
    _run(fetcher.close())
    assert browser.closed is True and pw.stopped is True
    assert fetcher.browser_available is False

    failing_pw = _FakePlaywright(_FakeBrowserLifecycle(), fail=True)
    monkeypatch.setitem(
        sys.modules, "playwright.async_api", SimpleNamespace(async_playwright=lambda: failing_pw)
    )
    failing = PageFetcher(_settings())
    _run(failing.start())
    assert failing.browser_available is False
    assert failing.browser_error is not None and "chromium launch failed" in failing.browser_error
    _run(failing.close())


def test_fetcher_safe_context_failure_and_fetch_single_browser_path(monkeypatch: pytest.MonkeyPatch) -> None:
    fetcher = PageFetcher(_settings())

    async def broken_context() -> Any:
        raise RuntimeError("context failed")

    monkeypatch.setattr(fetcher, "new_context", broken_context)
    warnings: list[str] = []
    assert _run(fetcher.safe_context(warnings)) is None
    assert warnings and "browser context failed" in warnings[0]

    context = _FakePWContext()

    async def good_context() -> _FakePWContext:
        return context

    async def fake_browser(ctx: Any, url: str) -> PageContent:
        return PageContent(url=url, text="w" * 300)

    fetcher._browser = object()  # simulate an active browser
    monkeypatch.setattr(fetcher, "new_context", good_context)
    monkeypatch.setattr(fetcher, "_fetch_browser", fake_browser)
    page = _run(fetcher.fetch_single("https://acme.io/team"))
    assert page.text == "w" * 300
    assert context.closed is True
    _run(fetcher.close())
