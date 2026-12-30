from __future__ import annotations

import asyncio
import http.server
import threading
from typing import Any, cast

import pytest

from lead_enrichment.agent import LeadEnrichmentAgent
from lead_enrichment.config import Settings
from lead_enrichment.crawler import Crawler
from lead_enrichment.fetcher import PageContent, detect_blocked
from lead_enrichment.llm import LLMClient, ToolCall, Usage
from lead_enrichment.models import CompanyIntel


class _SiteHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass

    def _send(self, status: int, body: str) -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        filler = "Acme builds developer tooling for API teams. " * 12
        routes = {
            "/": (
                200,
                "<html><body><h1>Acme</h1><p>Acme builds developer tools.</p>"
                "<a href='/about'>About</a> <a href='/contact'>Contact</a> "
                "<a href='/pricing'>Pricing</a></body></html>",
            ),
            "/about": (
                200,
                f"<html><body><h1>About Acme</h1><p>{filler} Contact hello@acme.io.</p></body></html>",
            ),
            "/contact": (
                403,
                "<html><title>Access Denied</title><body>Access Denied - bot detection</body></html>",
            ),
            "/pricing": (404, "<html><title>Not Found</title><body>Page not found</body></html>"),
        }
        status, body = routes.get(self.path, (404, "<html><body>Not found</body></html>"))
        self._send(status, body)


@pytest.fixture(scope="module")
def local_site_url() -> str:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SiteHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    thread.join(timeout=3)


def _http_settings(**overrides: Any) -> Settings:
    defaults: dict[str, Any] = dict(
        provider="test",
        model="test-model",
        api_key="test-key",
        base_url="http://localhost",
        max_pages=4,
        enable_search=False,
    )
    defaults.update(overrides)
    return Settings(**defaults)


def test_detect_blocked_flags_status_and_markers():
    assert detect_blocked(403, "", "") is True
    assert detect_blocked(200, "Just a moment...", "checking your browser") is True
    assert detect_blocked(200, "About Acme", "Acme builds developer tools") is False


def test_crawl_survives_404_and_403_pages(local_site_url: str) -> None:
    async def scenario() -> tuple[list[PageContent], list[str], list[str]]:
        settings = _http_settings()
        crawler = Crawler(settings)  # browser never started -> HTTP fallback mode
        try:
            return await crawler.crawl_site(local_site_url)
        finally:
            await crawler.close()

    pages, warnings, _steps = asyncio.run(scenario())
    by_url = {page.url.rstrip("/"): page for page in pages}

    assert by_url[local_site_url].error is None
    assert by_url[f"{local_site_url}/about"].emails == ["hello@acme.io"]
    blocked_page = next(page for page in pages if page.url.endswith("/contact"))
    assert blocked_page.blocked is True
    assert blocked_page.status_code == 403
    assert any("blocked" in warning for warning in warnings)
    assert any("404" in warning for warning in warnings)


def test_crawl_survives_unreachable_domain() -> None:
    async def scenario() -> list[PageContent]:
        crawler = Crawler(_http_settings())
        try:
            pages, _warnings, _steps = await crawler.crawl_site("nonexistent.invalid")
            return pages
        finally:
            await crawler.close()

    pages = asyncio.run(scenario())
    assert len(pages) == 1
    assert pages[0].error is not None


def test_crawl_forwards_live_steps(local_site_url: str) -> None:
    seen: list[str] = []

    async def scenario() -> None:
        crawler = Crawler(_http_settings())
        try:
            await crawler.crawl_site(local_site_url, on_step=seen.append)
        finally:
            await crawler.close()

    asyncio.run(scenario())
    assert any(step.startswith("homepage /:") for step in seen)
    assert any(step.startswith("subpage /about") for step in seen)


class _ExplodingCrawler:
    async def __aenter__(self) -> _ExplodingCrawler:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def crawl_site(self, domain: str) -> Any:
        raise RuntimeError("boom")


def test_agent_isolates_per_domain_crawler_failure() -> None:
    agent = LeadEnrichmentAgent(_http_settings(), llm=cast(LLMClient, object()), search=None)
    agent.crawler = cast(Crawler, _ExplodingCrawler())
    reports = asyncio.run(agent.run(["first.example", "second.example"]))
    assert len(reports) == 2
    assert all(report.status == "failed" for report in reports)
    assert all("crawler crashed" in report.errors[0] for report in reports)


class _StaticCrawler:
    def __init__(self, page: PageContent | None = None):
        self.page = page
        self.last_candidates: list[tuple[str, int]] = []
        self.fetch_calls: list[str] = []

    async def __aenter__(self) -> _StaticCrawler:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def crawl_site(self, domain: str) -> Any:
        if self.page is None:
            return [], [], []
        return [self.page], [], []

    async def fetch_single(self, url: str) -> PageContent:
        self.fetch_calls.append(url)
        return PageContent(
            url=url,
            final_url=url,
            status_code=200,
            title="Team",
            text="Jane Doe is the CTO of Acme. " * 10,
            html_chars=5000,
            clean_chars=270,
        )


def _base_page() -> PageContent:
    return PageContent(
        url="https://acme.io",
        final_url="https://acme.io/",
        status_code=200,
        title="Acme",
        text="Acme builds developer tools for API teams. " * 10,
        html_chars=9000,
        clean_chars=410,
        emails=["hello@acme.io"],
    )


class _FailingLLM:
    def extract(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("rate limited")

    def tool_call(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("rate limited")


def test_agent_returns_partial_when_llm_fails() -> None:
    agent = LeadEnrichmentAgent(_http_settings(), llm=cast(LLMClient, _FailingLLM()), search=None)
    agent.crawler = cast(Crawler, _StaticCrawler(_base_page()))
    report = asyncio.run(agent.enrich("acme.io"))
    assert report.status == "partial"
    assert report.company is None
    assert any("llm extraction failed" in error for error in report.errors)


class _FakeSearch:
    backend = "fake"

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.last_error: str | None = None

    async def find_linkedin(self, name: str, company: str, domain_root: str) -> str | None:
        self.calls.append(name)
        return "https://www.linkedin.com/in/jane-doe-123"

    async def aclose(self) -> None:
        return None


class _ScriptedLLM:
    def __init__(self, actions: list[ToolCall], intel: CompanyIntel | None = None):
        self.actions = list(actions)
        self.extract_calls = 0
        self.intel = intel or CompanyIntel(
            company_name="Acme",
            company_overview="Acme builds developer tools. It serves API teams.",
            target_audience="API teams",
            contact_emails=["hello@acme.io"],
            leadership=[{"name": "Jane Doe", "role": "CTO", "linkedin_url": None}],  # type: ignore[list-item]
            confidence_score=0.9,
            confidence_reason="good coverage",
        )

    def extract(self, *args: Any, **kwargs: Any) -> tuple[CompanyIntel, Usage]:
        self.extract_calls += 1
        return self.intel, Usage(prompt_tokens=100, completion_tokens=50, estimated_cost_usd=0.0001)

    def tool_call(self, *args: Any, **kwargs: Any) -> tuple[ToolCall, Usage]:
        action = self.actions.pop(0) if self.actions else ToolCall("finish", {})
        return action, Usage(prompt_tokens=20, completion_tokens=5, estimated_cost_usd=0.00001)


def test_agent_loop_executes_planned_search_and_finishes() -> None:
    search = _FakeSearch()
    llm = _ScriptedLLM([ToolCall("search_linkedin", {"name": "Jane Doe"})])
    agent = LeadEnrichmentAgent(
        _http_settings(enable_search=True),
        llm=cast(LLMClient, llm),
        search=cast(Any, search),
    )
    agent.crawler = cast(Crawler, _StaticCrawler(_base_page()))
    report = asyncio.run(agent.enrich("acme.io"))
    assert report.status == "ok"
    assert report.company is not None
    assert report.company.leadership[0].linkedin_url == "https://www.linkedin.com/in/jane-doe-123"
    assert search.calls == ["Jane Doe"]
    assert any("tool search_linkedin" in step for step in report.steps)


def test_agent_loop_caps_crawl_actions_and_skips_redundant_reextraction() -> None:
    crawl_action = ToolCall("crawl_url", {"url": "https://acme.io/team"})
    intel = CompanyIntel(
        company_name="Acme",
        company_overview="Acme builds developer tools. It serves API teams.",
        target_audience="API teams",
        contact_emails=[],
        leadership=[{"name": "Jane Doe", "role": "CTO", "linkedin_url": None}],  # type: ignore[list-item]
        confidence_score=0.9,
        confidence_reason="good coverage",
    )
    llm = _ScriptedLLM([crawl_action] * 5, intel=intel)
    crawler = _StaticCrawler(_base_page())
    agent = LeadEnrichmentAgent(_http_settings(), llm=cast(LLMClient, llm), search=None)
    agent.crawler = cast(Crawler, crawler)
    report = asyncio.run(agent.enrich("acme.io"))
    assert len(crawler.fetch_calls) == 1  # MAX_CRAWL_ACTIONS
    assert llm.extract_calls == 1  # no new evidence -> no re-extraction
    assert report.status == "ok"
    assert any("skipped re-extraction" in step for step in report.steps)
    assert any("action limit reached" in step for step in report.steps)
