"""Gap-closing planner: bounded tool-calling loop and enrichment state."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from .config import Settings
from .extractor import rank_subpages
from .fetcher import PageContent, url_key
from .llm import LLMClient, ToolCall, Usage
from .models import CompanyIntel, TeamMember
from .prompts import PLANNER_SYSTEM_PROMPT, build_planner_prompt
from .search import SearchClient

PLANNER_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_linkedin",
            "description": "Search the web for a named leader's LinkedIn profile URL.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Full name of the person"}
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "crawl_url",
            "description": "Fetch one more same-company page to gather missing evidence.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "Same-domain URL from the candidate list",
                    }
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "finish",
            "description": "Stop enriching: no remaining gap can be closed.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
]

ALLOWED_TOOLS = {"search_linkedin", "crawl_url", "finish"}
LOW_CONFIDENCE_THRESHOLD = 0.65


class StepLog(list[str]):
    """Trace-step list that forwards every appended step to an optional listener."""

    def __init__(
        self, on_step: Callable[[str], None] | None = None, initial: Iterable[str] = ()
    ) -> None:
        super().__init__(initial)
        self._on_step = on_step

    def append(self, step: str) -> None:
        super().append(step)
        if self._on_step is not None:
            self._on_step(step)


@dataclass
class EnrichmentState:
    """Mutable per-domain run state shared across pipeline and planner steps."""

    domain: str
    started: float
    pages: list[PageContent] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)


class PlannerLoop:
    """Bounded planner loop: detect gaps, call one tool per step, collect extra pages."""

    MAX_AGENT_STEPS = 4
    MAX_CRAWL_ACTIONS = 1

    def __init__(
        self,
        settings: Settings,
        llm: LLMClient,
        search: SearchClient | None,
        crawler: Any,
    ) -> None:
        """Wire the planner to the shared LLM, search client and crawler."""
        self.settings = settings
        self.llm = llm
        self.search = search
        self.crawler = crawler

    async def run(self, state: EnrichmentState, intel: CompanyIntel) -> list[PageContent]:
        """Run planner tool calls until gaps close, the planner finishes, or the cap hits."""
        new_pages: list[PageContent] = []
        tried = self._tried_keys(state.pages)
        candidates = self._initial_candidates(tried)
        searched: set[str] = set()
        crawl_actions = 0
        for _ in range(self.MAX_AGENT_STEPS):
            candidates = [url for url in candidates if url_key(url) not in tried]
            gaps = self._detect_gaps(intel, searched)
            if not gaps:
                break
            allow_crawl = crawl_actions < self.MAX_CRAWL_ACTIONS
            call = await self._plan_action(
                state, intel, gaps, candidates if allow_crawl else [], searched, allow_crawl
            )
            if call is None or call.name == "finish":
                state.steps.append("agent loop: finish")
                break
            if call.name == "crawl_url":
                if not allow_crawl:
                    state.steps.append("tool crawl_url skipped: action limit reached")
                    continue
                crawl_actions += 1
            page = await self._execute_action(call, state, intel, searched, tried)
            if page is not None:
                new_pages.append(page)
                crawled = str(call.arguments.get("url", ""))
                candidates = self._refresh_candidates(candidates, page, crawled, tried)
        return new_pages

    @staticmethod
    def _tried_keys(pages: list[PageContent]) -> set[str]:
        keys = {url_key(page.url) for page in pages}
        keys.update(url_key(page.final_url) for page in pages if page.final_url)
        return keys

    def _initial_candidates(self, tried: set[str]) -> list[str]:
        return [url for url, _score in self.crawler.last_candidates if url_key(url) not in tried]

    @staticmethod
    def _refresh_candidates(
        candidates: list[str], page: PageContent, crawled_url: str, tried: set[str]
    ) -> list[str]:
        """Remove the crawled URL and prepend links discovered on the new page."""
        crawled_key = url_key(crawled_url)
        refreshed = [url for url in candidates if url_key(url) != crawled_key]
        for candidate_url, _score in rank_subpages(page.final_url or crawled_url, page.links):
            if url_key(candidate_url) not in tried and candidate_url not in refreshed:
                refreshed.append(candidate_url)
        return refreshed

    async def _execute_action(
        self,
        call: ToolCall,
        state: EnrichmentState,
        intel: CompanyIntel,
        searched: set[str],
        tried: set[str],
    ) -> PageContent | None:
        """Execute one planner tool call; returns a crawled page when applicable."""
        if call.name == "search_linkedin":
            if self.search is None:
                state.steps.append("tool search_linkedin skipped: search disabled")
                return None
            name = str(call.arguments.get("name", ""))
            await self._tool_search_linkedin(name, state.domain, intel, searched, state.steps)
            return None
        if call.name == "crawl_url":
            url = str(call.arguments.get("url", "")).strip()
            return await self._tool_crawl_url(url, state.domain, tried, state.steps)
        state.steps.append(f"agent loop: unknown tool '{call.name}'")
        return None

    def _available_tools(self, allow_crawl: bool = True) -> list[dict[str, Any]]:
        """Tool schemas currently offered to the planner."""
        excluded = set()
        if self.search is None:
            excluded.add("search_linkedin")
        if not allow_crawl:
            excluded.add("crawl_url")
        return [tool for tool in PLANNER_TOOLS if tool["function"]["name"] not in excluded]

    def _detect_gaps(self, intel: CompanyIntel, searched: set[str]) -> list[str]:
        """Describe remaining data gaps that the planner could still close."""
        gaps: list[str] = []
        missing = [
            member.name
            for member in intel.leadership
            if not member.linkedin_url and member.name.lower() not in searched
        ]
        if missing and self.search is not None:
            gaps.append("Leaders missing LinkedIn URLs: " + ", ".join(missing[:5]))
        if not intel.contact_emails:
            gaps.append("No public contact emails found on the crawled pages")
        if not intel.leadership:
            gaps.append("No named leadership/team members identified")
        if float(intel.confidence_score) < LOW_CONFIDENCE_THRESHOLD:
            gaps.append(f"Confidence score is low ({float(intel.confidence_score):.2f})")
        return gaps

    async def _plan_action(
        self,
        state: EnrichmentState,
        intel: CompanyIntel,
        gaps: list[str],
        candidates: list[str],
        searched: set[str],
        allow_crawl: bool,
    ) -> ToolCall:
        """Ask the LLM planner for one tool call, falling back to deterministic logic."""
        prompt = build_planner_prompt(state.domain, intel, gaps, candidates[:6], searched)
        try:
            call, planner_usage = await asyncio.to_thread(
                self.llm.tool_call,
                PLANNER_SYSTEM_PROMPT,
                prompt,
                self._available_tools(allow_crawl),
            )
            state.usage.add(planner_usage)
            if call is not None and call.name in ALLOWED_TOOLS:
                state.steps.append(f"agent planner -> {call.name}({call.arguments})")
                return call
            state.steps.append("agent planner returned no usable tool call; deterministic fallback")
        except Exception as exc:
            state.errors.append(f"planner failed: {type(exc).__name__}: {str(exc)[:160]}")
            state.steps.append("agent planner failed; deterministic fallback")
        return self._fallback_action(intel, candidates, searched)

    def _fallback_action(
        self, intel: CompanyIntel, candidates: list[str], searched: set[str]
    ) -> ToolCall:
        """Deterministic planner fallback used when the LLM planner is unavailable."""
        if self.search is not None:
            for member in intel.leadership:
                if not member.linkedin_url and member.name.lower() not in searched:
                    return ToolCall("search_linkedin", {"name": member.name})
        if candidates:
            return ToolCall("crawl_url", {"url": candidates[0]})
        return ToolCall("finish", {})

    async def _tool_search_linkedin(
        self,
        name: str,
        domain: str,
        intel: CompanyIntel,
        searched: set[str],
        steps: list[str],
    ) -> None:
        """Search the web for a leader's LinkedIn URL and attach it to the member."""
        name = name.strip()
        if not name or self.search is None:
            return
        key = name.lower()
        if key in searched:
            steps.append(f"tool search_linkedin({name}) skipped: already searched")
            return
        searched.add(key)
        member = self._find_member(intel, key)
        if member is None:
            steps.append(f"tool search_linkedin({name}) skipped: not in leadership list")
            return
        url = await self.search.find_linkedin(
            member.name, intel.company_name or domain, domain.removeprefix("www.")
        )
        if url:
            member.linkedin_url = url
            steps.append(f"tool search_linkedin({member.name}) -> {url}")
            return
        reason = self.search.last_error or "no confident profile match"
        steps.append(f"tool search_linkedin({member.name}) -> {reason}")

    @staticmethod
    def _find_member(intel: CompanyIntel, key: str) -> TeamMember | None:
        exact = next((m for m in intel.leadership if m.name.lower() == key), None)
        if exact is not None:
            return exact
        return next(
            (m for m in intel.leadership if key in m.name.lower() or m.name.lower() in key),
            None,
        )

    async def _tool_crawl_url(
        self, url: str, domain: str, tried: set[str], steps: list[str]
    ) -> PageContent | None:
        """Fetch one extra same-domain URL requested by the planner."""
        if not url:
            return None
        base_host = domain.lower().removeprefix("www.")
        host = urlparse(url).netloc.lower().removeprefix("www.")
        if not host or not (host == base_host or host.endswith("." + base_host)):
            steps.append(f"tool crawl_url({url}) refused: must stay on {base_host}")
            return None
        key = url_key(url)
        if key in tried:
            steps.append(f"tool crawl_url({url}) skipped: already visited")
            return None
        tried.add(key)
        page = await self.crawler.fetch_single(url)
        if page.error is None and page.text.strip() and not page.blocked:
            steps.append(
                f"tool crawl_url({url}) -> {page.clean_chars} clean chars from "
                f"{page.html_chars} raw html chars ({page.fetcher})"
            )
            return page
        reason = page.error or ("blocked" if page.blocked else "empty content")
        steps.append(f"tool crawl_url({url}) -> failed: {reason}")
        return None
