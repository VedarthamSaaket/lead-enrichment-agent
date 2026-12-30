"""Crawl strategy: homepage crawl plus dynamic, priority-ranked subpage discovery."""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable
from urllib.parse import urlparse

from .config import Settings
from .extractor import normalize_domain_to_url, rank_subpages
from .fetcher import PageContent, PageFetcher, url_key
from .planner import StepLog

PROBE_PATHS = ("/about", "/contact")


class Crawler:
    """Playwright-backed crawler with dynamic link discovery and HTTP fallback.

    crawl_site() never raises: every page failure is captured in the returned
    warnings/pages instead of aborting the crawl.
    """

    def __init__(self, settings: Settings) -> None:
        """Create the crawler and its page fetcher."""
        self.settings = settings
        self.last_candidates: list[tuple[str, int]] = []
        self.fetcher = PageFetcher(settings)

    async def __aenter__(self) -> Crawler:
        await self.fetcher.start()
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()

    async def close(self) -> None:
        """Close the underlying fetcher (browser + HTTP client)."""
        await self.fetcher.close()

    async def crawl_site(
        self, domain: str, on_step: Callable[[str], None] | None = None
    ) -> tuple[list[PageContent], list[str], list[str]]:
        """Crawl the homepage plus dynamically discovered relevant subpages.

        Returns (pages, warnings, steps). One failing page never aborts the crawl.
        """
        warnings: list[str] = []
        steps = StepLog(on_step)
        start_url = normalize_domain_to_url(domain)
        self.last_candidates = []
        pages: list[PageContent] = []
        use_browser = self.fetcher.browser_available
        if use_browser:
            steps.append(f"headless chromium: crawl starting at {start_url}")
        else:
            warnings.append(self.fetcher.browser_error or "headless browser unavailable -> HTTP fallback")
            steps.append("headless browser unavailable; using plain HTTP fetch")

        context = await self.fetcher.safe_context(warnings) if use_browser else None
        try:
            home = await self.fetcher.fetch_page(context, start_url, warnings)
            self._log_page("homepage", home, steps)
            pages.append(home)
            if home.error is not None or not home.text.strip():
                return pages, warnings, steps
            pool, visited = self._initial_pool(home, start_url, steps)
            await self._crawl_subpages(context, pool, visited, pages, steps, warnings)
            self.last_candidates = sorted(pool.items(), key=lambda item: (-item[1], item[0]))
        finally:
            if context is not None:
                with contextlib.suppress(Exception):
                    await context.close()
        return pages, warnings, steps

    def _initial_pool(
        self, home: PageContent, start_url: str, steps: list[str]
    ) -> tuple[dict[str, int], set[str]]:
        """Build the initial candidate pool and visited key set from the homepage."""
        home_url = home.final_url or start_url
        visited = {url_key(home.url), url_key(home_url)}
        pool: dict[str, int] = {}
        self._merge_candidates(pool, home.links, home_url, visited)
        if not pool and self.settings.max_pages > 1:
            steps.append("no keyword-matching links found; probing conventional paths")
            for path in PROBE_PATHS:
                pool[start_url + path] = 5
        return pool, visited

    async def _crawl_subpages(
        self,
        context: object | None,
        pool: dict[str, int],
        visited: set[str],
        pages: list[PageContent],
        steps: list[str],
        warnings: list[str],
    ) -> None:
        """Fetch the highest-scored candidates, re-ranking after each new page."""
        deadline = time.monotonic() + self.settings.domain_budget_s
        while len(pages) < self.settings.max_pages and pool:
            if time.monotonic() > deadline:
                warnings.append("domain time budget reached; skipped remaining subpages")
                return
            url = max(pool, key=lambda candidate: (pool[candidate], candidate))
            pool.pop(url)
            if url_key(url) in visited:
                continue
            visited.add(url_key(url))
            page = await self.fetcher.fetch_page(context, url, warnings)
            self._record_subpage(url, page, pages, steps, warnings)
            discovered_before = len(pool)
            self._merge_candidates(pool, page.links, page.final_url or url, visited)
            added = len(pool) - discovered_before
            if added > 0:
                steps.append(
                    f"dynamic discovery: +{added} candidate link(s) from {urlparse(url).path or '/'}"
                )

    @staticmethod
    def _record_subpage(
        url: str,
        page: PageContent,
        pages: list[PageContent],
        steps: list[str],
        warnings: list[str],
    ) -> None:
        """Store or report a fetched subpage without ever aborting the crawl."""
        if page.error is not None:
            warnings.append(f"subpage failed {url}: {page.error}")
            return
        if page.blocked:
            warnings.append(f"subpage blocked {url} (status {page.status_code})")
        pages.append(page)
        Crawler._log_page("subpage", page, steps)

    def _merge_candidates(
        self, pool: dict[str, int], links: list[dict[str, str]], base_url: str, visited: set[str]
    ) -> None:
        """Add newly discovered same-site links to the candidate pool, keeping top scores."""
        for candidate_url, score in rank_subpages(base_url, links):
            if url_key(candidate_url) in visited:
                continue
            if score > pool.get(candidate_url, 0):
                pool[candidate_url] = score

    async def fetch_single(self, url: str) -> PageContent:
        """Fetch one extra URL (used by the agent loop) via a short-lived browser context."""
        return await self.fetcher.fetch_single(url)

    @staticmethod
    def _log_page(kind: str, page: PageContent, steps: list[str]) -> None:
        path = urlparse(page.url).path or "/"
        if page.error:
            steps.append(f"{kind} {path} failed: {page.error}")
        elif page.blocked:
            steps.append(f"{kind} {path} blocked (status {page.status_code})")
        else:
            steps.append(
                f"{kind} {path}: {page.status_code}, {page.clean_chars} clean chars "
                f"from {page.html_chars} raw html chars ({page.fetcher})"
            )
