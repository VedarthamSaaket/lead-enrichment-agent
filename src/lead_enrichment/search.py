"""Web search for LinkedIn enrichment: Tavily / SerpAPI / headless-browser Google."""

from __future__ import annotations

import contextlib
import os
import re
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import httpx

from .config import USER_AGENT
from .extractor import LINKEDIN_RE

GOOGLE_HOME = "https://www.google.com/"
GOOGLE_SEARCH_RE = re.compile(r"/search\?")
GOOGLE_RESULTS_JS = """() => {
    const out = [];
    document.querySelectorAll('#search a').forEach(a => {
        const h3 = a.querySelector('h3');
        if (h3) out.push({
            title: (h3.innerText || '').trim().slice(0, 120),
            href: a.href,
            snippet: ((a.parentElement ? a.parentElement.innerText : '') || '').slice(0, 300),
        });
    });
    return out.slice(0, 10);
}"""


class SearchClient:
    """Web search for LinkedIn enrichment.

    Backend priority: Tavily (API key) -> SerpAPI (API key) -> headless-browser Google.
    The browser backend drives a real Chromium session and resolves Google redirect
    links to their final destination URL.
    """

    def __init__(self, timeout: float = 12.0) -> None:
        """Read optional API keys and prepare the async HTTP client."""
        self.timeout = timeout
        self.tavily_key = os.getenv("TAVILY_API_KEY", "").strip()
        self.serpapi_key = os.getenv("SERPAPI_API_KEY", "").strip()
        self.last_error: str | None = None
        self._http = httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"},
        )
        self._playwright = None
        self._browser = None
        self._browser_error: str | None = None

    @property
    def backend(self) -> str:
        """Name of the active search backend."""
        if self.tavily_key:
            return "tavily"
        if self.serpapi_key:
            return "serpapi"
        return "browser-google"

    async def aclose(self) -> None:
        """Close the HTTP client and any browser resources, ignoring cleanup errors."""
        with contextlib.suppress(Exception):
            await self._http.aclose()
        await self._stop_browser()

    async def _stop_browser(self) -> None:
        with contextlib.suppress(Exception):
            if self._browser is not None:
                await self._browser.close()
        with contextlib.suppress(Exception):
            if self._playwright is not None:
                await self._playwright.stop()
        self._browser = None
        self._playwright = None

    async def _ensure_browser(self) -> bool:
        """Lazily start Chromium for the browser-search backend; False on failure."""
        if self._browser is not None:
            return True
        if self._browser_error is not None:
            return False
        try:
            from playwright.async_api import async_playwright

            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(
                headless=True,
                args=["--disable-blink-features=AutomationControlled", "--disable-dev-shm-usage"],
            )
            return True
        except Exception as exc:
            self._browser_error = f"{type(exc).__name__}: {str(exc)[:160]}"
            await self._stop_browser()
            return False

    async def search(self, query: str, max_results: int = 5) -> list[dict[str, str]]:
        """Run a web query; returns normalized result dicts, never raises."""
        self.last_error = None
        try:
            if self.tavily_key:
                return await self._tavily(query, max_results)
            if self.serpapi_key:
                return await self._serpapi(query, max_results)
            return await self._google_browser(query, max_results)
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {str(exc)[:160]}"
            return []

    async def find_linkedin(self, name: str, company: str, domain_root: str) -> str | None:
        """Search for a person's LinkedIn profile; requires a conservative name+company match."""
        if not name or not company:
            return None
        results = await self.search(f'"{name}" {company} linkedin', max_results=5)
        return self._pick_linkedin(results, name, company, domain_root)

    @staticmethod
    def _pick_linkedin(
        results: list[dict[str, str]], name: str, company: str, domain_root: str
    ) -> str | None:
        """Choose the best LinkedIn /in/ URL matching both the person and the company."""
        tokens = [token for token in re.split(r"\W+", name.lower()) if len(token) > 1]
        if not tokens:
            return None
        last_name = tokens[-1]
        company_l = company.lower()
        root_l = domain_root.lower()
        weak_candidates: list[str] = []
        for result in results:
            blob = f"{result.get('title', '')} {result.get('snippet', '')}"
            match = LINKEDIN_RE.search(result.get("url", "")) or LINKEDIN_RE.search(blob)
            if not match:
                continue
            url = match.group(0).rstrip("/")
            slug = url.rsplit("/in/", 1)[-1].lower()
            blob_l = blob.lower()
            name_hit = last_name in slug or last_name in blob_l
            company_hit = company_l in blob_l or root_l in blob_l
            if name_hit and company_hit:
                return url
            if name_hit:
                weak_candidates.append(url)
        return weak_candidates[0] if weak_candidates else None

    async def _tavily(self, query: str, max_results: int) -> list[dict[str, str]]:
        """Query the Tavily search API."""
        response = await self._http.post(
            "https://api.tavily.com/search",
            json={
                "api_key": self.tavily_key,
                "query": query,
                "max_results": max_results,
                "search_depth": "basic",
            },
        )
        response.raise_for_status()
        payload = response.json()
        return [
            {
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "snippet": item.get("content", ""),
            }
            for item in payload.get("results", [])[:max_results]
        ]

    async def _serpapi(self, query: str, max_results: int) -> list[dict[str, str]]:
        """Query the SerpAPI Google engine."""
        response = await self._http.get(
            "https://serpapi.com/search.json",
            params={"engine": "google", "q": query, "api_key": self.serpapi_key},
        )
        response.raise_for_status()
        payload = response.json()
        return [
            {
                "title": item.get("title", ""),
                "url": item.get("link", ""),
                "snippet": item.get("snippet", ""),
            }
            for item in payload.get("organic_results", [])[:max_results]
        ]

    async def _google_browser(self, query: str, max_results: int) -> list[dict[str, str]]:
        """Run a Google query in headless Chromium (typing into the search box)."""
        if not await self._ensure_browser():
            return []
        context = await self._browser.new_context(
            user_agent=USER_AGENT,
            locale="en-US",
            viewport={"width": 1280, "height": 900},
        )
        await context.add_init_script(
            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});"
        )
        page = await context.new_page()
        try:
            if not await self._submit_google_query(page, query):
                return []
            return await self._collect_google_results(page, context, max_results)
        finally:
            with contextlib.suppress(Exception):
                await context.close()

    @staticmethod
    async def _submit_google_query(page: Any, query: str) -> bool:
        """Type a query into Google's search box and wait for the results page."""
        await page.goto(GOOGLE_HOME, wait_until="domcontentloaded", timeout=25000)
        await page.wait_for_timeout(800)
        box = await page.query_selector("textarea[name=q], input[name=q]")
        if box is None:
            return False
        await box.fill(query)
        await box.press("Enter")
        with contextlib.suppress(Exception):
            await page.wait_for_url(GOOGLE_SEARCH_RE, timeout=15000)
        await page.wait_for_timeout(1800)
        return "/sorry/" not in page.url

    @staticmethod
    async def _collect_google_results(
        page: Any, context: Any, max_results: int
    ) -> list[dict[str, str]]:
        """Read result titles/snippets and resolve redirect links to real URLs."""
        raw = await page.evaluate(GOOGLE_RESULTS_JS)
        results: list[dict[str, str]] = []
        for item in raw[:max_results]:
            href = item.get("href") or ""
            final_url = await SearchClient._resolve_redirect(context, href)
            results.append(
                {
                    "title": item.get("title", ""),
                    "url": final_url or href,
                    "snippet": item.get("snippet", ""),
                }
            )
        return results

    @staticmethod
    async def _resolve_redirect(context: Any, href: str) -> str:
        """Resolve Google `/url?q=` or `/goto?url=` wrappers to the destination URL."""
        if not href:
            return ""
        parsed = urlparse(href)
        if parsed.path == "/url":
            target = parse_qs(parsed.query).get("q")
            if target:
                return unquote(target[0])
        if "google.com/goto" in href or "google.com/url" in href:
            with contextlib.suppress(Exception):
                response = await context.request.get(href, max_redirects=0)
                location = response.headers.get("location", "")
                if location:
                    return location
        return href
