from __future__ import annotations

import asyncio
from typing import Any, cast

from lead_enrichment.config import Settings
from lead_enrichment.fetcher import PageContent, url_key
from lead_enrichment.llm import LLMClient, ToolCall, Usage
from lead_enrichment.models import CompanyIntel, TeamMember
from lead_enrichment.planner import (
    ALLOWED_TOOLS,
    LOW_CONFIDENCE_THRESHOLD,
    PLANNER_TOOLS,
    EnrichmentState,
    PlannerLoop,
)


def _settings(**overrides: Any) -> Settings:
    defaults: dict[str, Any] = dict(
        provider="test", model="m", api_key="k", base_url="http://localhost", enable_search=True
    )
    defaults.update(overrides)
    return Settings(**defaults)


def _intel(**overrides: Any) -> CompanyIntel:
    defaults: dict[str, Any] = dict(
        company_name="Acme",
        company_overview="Acme builds tools. It serves developers.",
        target_audience="Developers",
        contact_emails=["hello@acme.io"],
        leadership=[TeamMember(name="Jane Doe", role="CTO", linkedin_url=None)],
        confidence_score=0.9,
        confidence_reason="good",
    )
    defaults.update(overrides)
    return CompanyIntel(**defaults)


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


class _FakeSearch:
    backend = "fake"

    def __init__(
        self,
        url: str | None = "https://www.linkedin.com/in/jane-doe",
        last_error: str | None = None,
    ):
        self.url = url
        self.last_error = last_error
        self.calls: list[str] = []

    async def find_linkedin(self, name: str, company: str, domain_root: str) -> str | None:
        self.calls.append(name)
        return self.url

    async def aclose(self) -> None:
        return None


class _ScriptedLLM:
    def __init__(self, calls: list[ToolCall] | None = None, raises: Exception | None = None):
        self.calls = list(calls or [])
        self.raises = raises
        self.tool_schemas: list[list[dict[str, Any]]] = []

    def tool_call(
        self, system_prompt: str, user_prompt: str, tools: list[dict[str, Any]], max_output_tokens: int = 200
    ) -> tuple[ToolCall | None, Usage]:
        self.tool_schemas.append(tools)
        if self.raises is not None:
            raise self.raises
        call = self.calls.pop(0) if self.calls else ToolCall("finish", {})
        return call, Usage(prompt_tokens=10, completion_tokens=5, estimated_cost_usd=0.00001)


class _FakeCrawler:
    def __init__(
        self,
        pages: list[PageContent] | None = None,
        candidates: list[tuple[str, int]] | None = None,
    ):
        self.pages = list(pages or [])
        self.last_candidates = list(candidates or [])
        self.fetch_calls: list[str] = []

    async def fetch_single(self, url: str) -> PageContent:
        self.fetch_calls.append(url)
        return self.pages.pop(0) if self.pages else PageContent(url=url, text="x" * 300)


def test_planner_finish_action_breaks_loop() -> None:
    planner = PlannerLoop(
        _settings(), cast(LLMClient, _ScriptedLLM([ToolCall("finish", {})])), None, _FakeCrawler()
    )
    state = EnrichmentState(domain="acme.io", started=0.0)
    intel = _intel(contact_emails=[])  # creates a gap so the planner is invoked
    pages = _run(planner.run(state, intel))
    assert pages == []
    assert "agent loop: finish" in state.steps


def test_planner_no_gaps_skips_llm_and_search_fallback_attaches_url() -> None:
    search = _FakeSearch()
    planner = PlannerLoop(
        _settings(),
        cast(LLMClient, _ScriptedLLM([ToolCall("search_linkedin", {"name": "Jane Doe"})])),
        search,
        _FakeCrawler(),
    )
    state = EnrichmentState(domain="acme.io", started=0.0)
    intel = _intel()
    _run(planner.run(state, intel))
    assert intel.leadership[0].linkedin_url == "https://www.linkedin.com/in/jane-doe"
    assert any("agent planner -> search_linkedin" in step for step in state.steps)
    # now no gaps remain, so a second run makes no LLM call
    llm_calls_before = len(state.steps)
    _run(planner.run(EnrichmentState(domain="acme.io", started=0.0), intel))
    assert len(state.steps) == llm_calls_before


def test_planner_falls_back_when_llm_raises() -> None:
    planner = PlannerLoop(
        _settings(),
        cast(LLMClient, _ScriptedLLM(raises=RuntimeError("planner down"))),
        _FakeSearch(),
        _FakeCrawler(),
    )
    state = EnrichmentState(domain="acme.io", started=0.0)
    intel = _intel()
    _run(planner.run(state, intel))
    assert intel.leadership[0].linkedin_url == "https://www.linkedin.com/in/jane-doe"
    assert any("planner failed" in error for error in state.errors)
    assert any("deterministic fallback" in step for step in state.steps)


def test_planner_fallback_crawl_and_finish() -> None:
    crawler = _FakeCrawler(
        candidates=[("https://acme.io/team", 10)],
        pages=[PageContent(url="https://acme.io/team", text="Team " * 50)],
    )
    planner = PlannerLoop(
        _settings(enable_search=False),
        cast(LLMClient, _ScriptedLLM(raises=RuntimeError("down"))),
        None,
        crawler,
    )
    state = EnrichmentState(domain="acme.io", started=0.0)
    pages = _run(planner.run(state, _intel(contact_emails=[])))
    assert len(pages) == 1
    assert crawler.fetch_calls == ["https://acme.io/team"]
    assert "agent loop: finish" in state.steps


def test_plan_action_invalid_tool_name_uses_fallback() -> None:
    class _BadToolLLM:
        def tool_call(self, *args: Any, **kwargs: Any) -> tuple[ToolCall, Usage]:
            return ToolCall("bogus", {}), Usage()

    planner = PlannerLoop(
        _settings(enable_search=False), cast(LLMClient, _BadToolLLM()), None, _FakeCrawler()
    )
    state = EnrichmentState(domain="acme.io", started=0.0)
    call = _run(planner._plan_action(state, _intel(), ["gap"], ["https://acme.io/team"], set(), True))
    assert call == ToolCall("crawl_url", {"url": "https://acme.io/team"})
    assert any("no usable tool call" in step for step in state.steps)


def test_execute_action_unknown_tool_and_disabled_search() -> None:
    planner = PlannerLoop(_settings(), cast(LLMClient, object()), None, _FakeCrawler())
    state = EnrichmentState(domain="acme.io", started=0.0)
    intel = _intel()
    result = _run(
        planner._execute_action(
            ToolCall("search_linkedin", {"name": "Jane"}), state, intel, set(), set()
        )
    )
    assert result is None
    assert any("search disabled" in step for step in state.steps)
    _run(planner._execute_action(ToolCall("mystery", {}), state, intel, set(), set()))
    assert any("unknown tool" in step for step in state.steps)


def test_tool_search_linkedin_edge_cases() -> None:
    search = _FakeSearch(url=None, last_error="no confident profile match")
    planner = PlannerLoop(_settings(), cast(LLMClient, object()), search, _FakeCrawler())
    intel = _intel()
    steps: list[str] = []
    _run(planner._tool_search_linkedin("", "acme.io", intel, set(), steps))
    assert steps == []
    _run(planner._tool_search_linkedin("Jane Doe", "acme.io", intel, {"jane doe"}, steps))
    assert any("already searched" in step for step in steps)
    _run(planner._tool_search_linkedin("Nobody", "acme.io", intel, set(), steps))
    assert any("not in leadership list" in step for step in steps)
    _run(planner._tool_search_linkedin("Jane", "acme.io", intel, set(), steps))
    assert any("no confident profile match" in step for step in steps)
    assert intel.leadership[0].linkedin_url is None
    assert PlannerLoop._find_member(intel, "jane doe").name == "Jane Doe"
    assert PlannerLoop._find_member(intel, "jane").name == "Jane Doe"
    assert PlannerLoop._find_member(intel, "nobody") is None


def test_tool_crawl_url_validation_success_and_failures() -> None:
    ok_page = PageContent(url="https://acme.io/team", text="Team " * 50, clean_chars=250, html_chars=500)
    error_page = PageContent(url="https://acme.io/missing", error="HTTP 404")
    empty_page = PageContent(url="https://acme.io/empty", text="")
    crawler = _FakeCrawler(pages=[ok_page, error_page, empty_page])
    planner = PlannerLoop(_settings(), cast(LLMClient, object()), None, crawler)
    steps: list[str] = []
    assert _run(planner._tool_crawl_url("", "acme.io", set(), steps)) is None
    assert _run(planner._tool_crawl_url("https://evil.example/x", "acme.io", set(), steps)) is None
    tried = {url_key("https://acme.io/team")}
    assert _run(planner._tool_crawl_url("https://acme.io/team", "acme.io", tried, steps)) is None
    tried = set()
    assert _run(planner._tool_crawl_url("https://acme.io/team", "acme.io", tried, steps)) is ok_page
    assert _run(planner._tool_crawl_url("https://acme.io/missing", "acme.io", tried, steps)) is None
    assert _run(planner._tool_crawl_url("https://acme.io/empty", "acme.io", tried, steps)) is None
    assert any("refused" in step for step in steps)
    assert any("already visited" in step for step in steps)
    assert any("failed: HTTP 404" in step for step in steps)
    assert any("failed: empty content" in step for step in steps)
    assert crawler.fetch_calls == ["https://acme.io/team", "https://acme.io/missing", "https://acme.io/empty"]


def test_detect_gaps_variants() -> None:
    planner_no_search = PlannerLoop(
        _settings(enable_search=False), cast(LLMClient, object()), None, _FakeCrawler()
    )
    empty_intel = _intel(contact_emails=[], leadership=[], confidence_score=0.3)
    gaps = planner_no_search._detect_gaps(empty_intel, set())
    assert any("No public contact emails" in gap for gap in gaps)
    assert any("No named leadership" in gap for gap in gaps)
    assert any("Confidence score is low" in gap for gap in gaps)
    assert LOW_CONFIDENCE_THRESHOLD == 0.65

    planner_with_search = PlannerLoop(_settings(), cast(LLMClient, object()), _FakeSearch(), _FakeCrawler())
    intel = _intel()
    assert any("Leaders missing LinkedIn" in gap for gap in planner_with_search._detect_gaps(intel, set()))
    assert not any(
        "Leaders missing LinkedIn" in gap
        for gap in planner_with_search._detect_gaps(intel, {"jane doe"})
    )


def test_candidate_helpers_and_available_tools() -> None:
    page = PageContent(url="https://acme.io", final_url="https://acme.io/")
    tried = PlannerLoop._tried_keys([page])
    assert tried == {"acme.io/"}
    crawler = _FakeCrawler(candidates=[("https://acme.io/team", 10), ("https://acme.io", 5)])
    planner = PlannerLoop(_settings(enable_search=False), cast(LLMClient, object()), None, crawler)
    assert planner._initial_candidates(tried) == ["https://acme.io/team"]
    new_page = PageContent(
        url="https://acme.io/new",
        final_url="https://acme.io/new",
        links=[
            {"href": "https://acme.io/contact", "text": "Contact"},
            {"href": "https://acme.io/team", "text": "Team"},
            {"href": "https://acme.io/new", "text": "New"},
        ],
    )
    refreshed = planner._refresh_candidates(
        ["https://acme.io/old", "https://acme.io/new"], new_page, "https://acme.io/new", tried
    )
    assert refreshed == ["https://acme.io/old", "https://acme.io/team", "https://acme.io/contact"]
    assert [t["function"]["name"] for t in planner._available_tools(allow_crawl=False)] == ["finish"]
    search_planner = PlannerLoop(_settings(), cast(LLMClient, object()), _FakeSearch(), _FakeCrawler())
    names = {t["function"]["name"] for t in search_planner._available_tools()}
    assert names == {"search_linkedin", "crawl_url", "finish"}
    assert len(PLANNER_TOOLS) == 3 and names == ALLOWED_TOOLS
