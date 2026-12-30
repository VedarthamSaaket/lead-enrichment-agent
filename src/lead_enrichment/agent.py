"""Lead-enrichment pipeline: crawl, extract, plan gap-closing tools, finalize."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from typing import Literal

from .config import Settings
from .crawler import Crawler
from .extractor import normalize_text
from .fetcher import PageContent
from .llm import LLMClient
from .models import CompanyIntel, DomainReport, PageSummary, TeamMember
from .planner import EnrichmentState, PlannerLoop, StepLog
from .prompts import SYSTEM_PROMPT, build_extraction_prompt
from .search import SearchClient
from .signals import dedupe_emails, merge_emails, valid_linkedin

Status = Literal["ok", "partial", "failed"]


class LeadEnrichmentAgent:
    """Multi-step agent: crawl -> extract -> plan gap-closing tool calls -> re-extract."""

    def __init__(
        self,
        settings: Settings,
        llm: LLMClient | None = None,
        search: SearchClient | None = None,
        on_step: Callable[[str], None] | None = None,
    ) -> None:
        """Create the LLM client, optional search client and crawler."""
        self.settings = settings
        self.llm = llm or LLMClient(settings)
        self.search = search if search is not None else (
            SearchClient() if settings.enable_search else None
        )
        self.crawler = Crawler(settings)
        self.on_step = on_step

    async def run(self, domains: list[str]) -> list[DomainReport]:
        """Enrich every domain sequentially, isolating failures per domain."""
        reports: list[DomainReport] = []
        async with self.crawler:
            try:
                for domain in domains:
                    reports.append(await self._enrich_isolated(domain))
            finally:
                if self.search is not None:
                    with contextlib.suppress(Exception):
                        await self.search.aclose()
        return reports

    async def _enrich_isolated(self, domain: str) -> DomainReport:
        try:
            return await self.enrich(domain)
        except Exception as exc:  # defensive: isolate unexpected per-domain failures
            return self._failed(domain, f"unexpected error: {type(exc).__name__}: {str(exc)[:220]}")

    @staticmethod
    def _failed(domain: str, reason: str) -> DomainReport:
        return DomainReport(
            domain=domain, status="failed", errors=[reason], steps=[f"failed: {reason}"]
        )

    @staticmethod
    def _elapsed(started: float) -> float:
        return round(time.monotonic() - started, 2)

    async def enrich(self, domain: str) -> DomainReport:
        """Run the full enrichment pipeline for one domain; never raises."""
        domain = (domain or "").strip().lower()
        if not domain:
            return self._failed(domain, "empty domain input")
        state = EnrichmentState(domain=domain, started=time.monotonic())
        state.pages, raw_warnings, state.steps = await self._crawl(domain)
        if self.on_step is not None and not isinstance(state.steps, StepLog):
            state.steps = StepLog(self.on_step, state.steps)
        state.warnings, state.errors = self._split_warnings(raw_warnings)
        for note in state.warnings:
            state.steps.append(f"note: {note}")

        usable = self._usable_pages(state.pages)
        if not usable:
            state.errors.append("no usable page content retrieved")
            state.steps.append("aborting: homepage unreadable (blocked, 404 or timeout)")
            return self._report(state, "failed")

        intel = await self._extract_into(state, usable, "extraction")
        if intel is None:
            return self._report(state, "partial")

        planner = PlannerLoop(self.settings, self.llm, self.search, self.crawler)
        new_pages = await planner.run(state, intel)
        if new_pages:
            intel = await self._apply_extra_pages(state, intel, usable, new_pages)
        intel = self._finalize_intel(state, intel, usable)
        return self._report(state, "partial" if self._is_degraded(state) else "ok", intel)

    @staticmethod
    def _split_warnings(warnings: list[str]) -> tuple[list[str], list[str]]:
        """Separate recovered-fetch notes (warnings) from real crawl errors."""
        recovered = [
            warning.removeprefix("recovered: ")
            for warning in warnings
            if warning.startswith("recovered: ")
        ]
        errors = [warning for warning in warnings if not warning.startswith("recovered: ")]
        return recovered, errors

    @staticmethod
    def _is_degraded(state: EnrichmentState) -> bool:
        """True when any crawl error occurred or any page was blocked/failed."""
        return bool(state.errors) or any(page.blocked or page.error for page in state.pages)

    async def _crawl(self, domain: str) -> tuple[list[PageContent], list[str], list[str]]:
        try:
            if self.on_step is not None:
                return await self.crawler.crawl_site(domain, on_step=self.on_step)
            return await self.crawler.crawl_site(domain)
        except Exception as exc:  # pragma: no cover - crawl_site is defensive
            return [], [f"crawler crashed: {type(exc).__name__}: {str(exc)[:200]}"], []

    @staticmethod
    def _usable_pages(pages: list[PageContent]) -> list[PageContent]:
        return [page for page in pages if page.text.strip() and not page.blocked and page.error is None]

    async def _extract_into(
        self, state: EnrichmentState, usable: list[PageContent], label: str
    ) -> CompanyIntel | None:
        """Run structured LLM extraction over cleaned pages and record token usage."""
        site_emails = sorted({email for page in usable for email in page.emails})
        site_linkedin = sorted({url for page in usable for url in page.linkedin_urls})
        prompt_chars = self._prompt_chars(usable)
        state.steps.append(
            f"llm {label} via {self.settings.provider}/{self.settings.model} on "
            f"{prompt_chars} cleaned chars (~{prompt_chars // 4} tokens est.)"
        )
        try:
            intel, usage = await asyncio.to_thread(
                self.llm.extract,
                CompanyIntel,
                SYSTEM_PROMPT,
                build_extraction_prompt(
                    state.domain,
                    usable,
                    site_emails,
                    site_linkedin,
                    max_total_chars=self.settings.max_total_chars,
                ),
            )
        except Exception as exc:
            state.errors.append(f"llm {label} failed: {type(exc).__name__}: {str(exc)[:200]}")
            state.steps.append(f"llm {label} failed")
            return None
        state.usage.add(usage)
        state.steps.append(
            f"llm {label} ok: {usage.prompt_tokens} prompt + "
            f"{usage.completion_tokens} completion tokens (~${usage.estimated_cost_usd:.6f})"
        )
        return intel

    async def _apply_extra_pages(
        self,
        state: EnrichmentState,
        intel: CompanyIntel,
        usable: list[PageContent],
        new_pages: list[PageContent],
    ) -> CompanyIntel:
        """Add crawled pages, re-extracting only when the new evidence is meaningful."""
        state.pages.extend(new_pages)
        worth = self._worth_reextracting(intel, usable, new_pages)
        usable.extend(new_pages)
        if not worth:
            state.steps.append("extra page(s) added no new evidence; skipped re-extraction (token saving)")
            return intel
        extended = await self._extract_into(state, usable, "re-extraction")
        if extended is None:
            state.steps.append("re-extraction failed; keeping first extraction")
            return intel
        return extended

    def _finalize_intel(
        self, state: EnrichmentState, intel: CompanyIntel, usable: list[PageContent]
    ) -> CompanyIntel:
        domain_root = state.domain.removeprefix("www.")
        site_emails = sorted({email for page in usable for email in page.emails})
        intel.contact_emails = merge_emails(site_emails, intel.contact_emails, domain_root)
        self._normalize_intel(intel)
        return intel

    def _report(
        self, state: EnrichmentState, status: Status, intel: CompanyIntel | None = None
    ) -> DomainReport:
        return DomainReport(
            domain=state.domain,
            status=status,
            company=intel,
            pages=[self._page_summary(page) for page in state.pages],
            errors=state.errors,
            warnings=state.warnings,
            steps=state.steps,
            tokens_used=state.usage.total_tokens,
            estimated_cost_usd=state.usage.estimated_cost_usd,
            duration_seconds=self._elapsed(state.started),
        )

    def _worth_reextracting(
        self, intel: CompanyIntel, existing_pages: list[PageContent], new_pages: list[PageContent]
    ) -> bool:
        known_emails = {email for page in existing_pages for email in page.emails}
        new_emails = {email for page in new_pages for email in page.emails} - known_emails
        if new_emails:
            return True
        if not intel.leadership:
            return True
        return float(intel.confidence_score) < 0.65

    @staticmethod
    def _normalize_intel(intel: CompanyIntel) -> None:
        intel.company_name = normalize_text(intel.company_name)
        intel.company_overview = normalize_text(intel.company_overview)
        intel.target_audience = normalize_text(intel.target_audience)
        intel.confidence_reason = normalize_text(intel.confidence_reason)
        intel.contact_emails = dedupe_emails(intel.contact_emails)
        intel.confidence_score = max(0.0, min(1.0, float(intel.confidence_score)))
        cleaned: list[TeamMember] = []
        seen_names: set[str] = set()
        for member in intel.leadership:
            key = (member.name or "").strip().lower()
            if not key or key in seen_names:
                continue
            seen_names.add(key)
            member.name = normalize_text(member.name)
            member.role = normalize_text(member.role)
            member.linkedin_url = valid_linkedin((member.linkedin_url or "").strip())
            cleaned.append(member)
        intel.leadership = cleaned

    @staticmethod
    def _page_summary(page: PageContent) -> PageSummary:
        return PageSummary(
            url=page.url,
            final_url=page.final_url,
            status_code=page.status_code,
            title=page.title,
            html_chars=page.html_chars,
            clean_chars=page.clean_chars,
            blocked=page.blocked,
            error=page.error,
        )

    def _prompt_chars(self, pages: list[PageContent]) -> int:
        per_page_budget = max(1200, self.settings.max_total_chars // max(len(pages), 1))
        total = sum(min(len(page.text.strip()), per_page_budget) for page in pages)
        return min(total, self.settings.max_total_chars)
