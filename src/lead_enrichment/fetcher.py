"""Single-page fetching: headless Chromium with HTTP fallback and signal extraction."""

from __future__ import annotations

import asyncio
import contextlib
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import httpx

from .config import Settings
from .extractor import (
    clean_html_to_markdown,
    extract_emails,
    extract_linkedin_urls,
    links_to_emails,
    links_to_linkedin,
    parse_links_from_html,
)

BLOCK_MARKERS = (
    "just a moment",
    "enable javascript and cookies",
    "verify you are human",
    "access denied",
    "attention required",
    "are you a robot",
    "unusual traffic",
    "request blocked",
    "bot detection",
    "cf-chl",
    "checking your browser",
)

SELECTOR_JS = (
    "els => els.slice(0, 600).map(e => ({href: e.href, "
    "text: ((e.innerText || e.getAttribute('aria-label') || '') + '').trim().slice(0, 120)}))"
)


@dataclass
class PageContent:
    """Cleaned content and deterministic hints for one fetched page."""

    url: str
    final_url: str | None = None
    status_code: int | None = None
    title: str = ""
    text: str = ""
    html_chars: int = 0
    clean_chars: int = 0
    links: list[dict[str, str]] = field(default_factory=list)
    emails: list[str] = field(default_factory=list)
    linkedin_urls: list[str] = field(default_factory=list)
    blocked: bool = False
    error: str | None = None
    fetcher: str = "playwright"


def detect_blocked(status: int | None, title: str, text: str) -> bool:
    """Heuristically detect HTTP blocks, bot challenges and captcha interstitials."""
    if status in (401, 403, 429, 503):
        return True
    head = f"{title} {text[:2500]}".lower()
    return len(text) < 3000 and any(marker in head for marker in BLOCK_MARKERS)


def short_error(exc: Exception) -> str:
    """Return a compact one-line description of an exception."""
    message = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
    return f"{type(exc).__name__}: {message[:220]}"


def url_key(url: str) -> str:
    """Normalize a URL to a scheme-less key for de-duplication."""
    parsed = urlparse(url)
    host = parsed.netloc.lower().removeprefix("www.")
    return f"{host}{parsed.path.rstrip('/').lower() or '/'}"


def _populate_signals(page: PageContent) -> PageContent:
    """Attach deterministic email/LinkedIn hints extracted from text and links."""
    page.emails = sorted(set(extract_emails(page.text)) | set(links_to_emails(page.links)))
    page.linkedin_urls = sorted(
        set(extract_linkedin_urls(page.text)) | set(links_to_linkedin(page.links))
    )
    return page


class PageFetcher:
    """Fetches individual pages with Playwright, falling back to plain HTTP when needed."""

    def __init__(self, settings: Settings) -> None:
        """Store settings and create the HTTP fallback client."""
        self.settings = settings
        self._playwright: Any = None
        self._browser: Any = None
        self._browser_error: str | None = None
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(20.0),
            follow_redirects=True,
            headers={
                "User-Agent": settings.user_agent,
                "Accept-Language": "en-US,en;q=0.9",
            },
        )

    @property
    def browser_available(self) -> bool:
        """True when a Chromium browser instance is running."""
        return self._browser is not None

    @property
    def browser_error(self) -> str | None:
        """Reason the browser failed to start, if any."""
        return self._browser_error

    async def start(self) -> None:
        """Launch headless Chromium; records an error instead of raising on failure."""
        try:
            from playwright.async_api import async_playwright
        except Exception as exc:  # pragma: no cover - env dependent
            self._browser_error = f"playwright unavailable: {exc}"
            return
        try:
            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(
                headless=True,
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--disable-dev-shm-usage",
                ],
            )
        except Exception as exc:
            self._browser_error = f"chromium launch failed: {short_error(exc)}"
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

    async def close(self) -> None:
        """Close the browser and HTTP client, ignoring cleanup errors."""
        await self._stop_browser()
        with contextlib.suppress(Exception):
            await self._http.aclose()

    async def new_context(self) -> Any:
        """Create a browser context with a realistic UA and basic stealth init script."""
        context = await self._browser.new_context(
            user_agent=self.settings.user_agent,
            viewport={"width": 1366, "height": 900},
            locale="en-US",
            ignore_https_errors=True,
        )
        await context.add_init_script(
            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});"
        )
        return context

    async def safe_context(self, warnings: list[str]) -> Any | None:
        """Create a context, appending a warning and returning None on failure."""
        try:
            return await self.new_context()
        except Exception as exc:
            warnings.append(f"browser context failed: {short_error(exc)}")
            return None

    async def fetch_page(self, context: Any, url: str, warnings: list[str]) -> PageContent:
        """Fetch a page with one retry, then fall back to plain HTTP when needed."""
        page = await self._fetch_with_retry(context, url)
        return await self._maybe_http_fallback(page, url, warnings)

    async def fetch_single(self, url: str) -> PageContent:
        """Fetch one URL using a short-lived browser context (or HTTP when unavailable)."""
        if self._browser is None:
            return await self._fetch_http(url)
        context = None
        page = PageContent(url=url, error="browser context unavailable")
        try:
            context = await self.new_context()
            page = await self._fetch_with_retry(context, url)
        except Exception as exc:
            page = PageContent(url=url, error=short_error(exc))
        finally:
            if context is not None:
                with contextlib.suppress(Exception):
                    await context.close()
        return await self._maybe_http_fallback(page, url, [])

    async def _maybe_http_fallback(
        self, page: PageContent, url: str, warnings: list[str]
    ) -> PageContent:
        """Retry with plain HTTP when the browser fetch errored, was blocked or thin."""
        if page.error is None and not page.blocked and len(page.text.strip()) >= 200:
            return page
        alt = await self._fetch_http(url)
        if alt.error is None and len(alt.text) > len(page.text):
            warnings.append(f"recovered: playwright fetch incomplete for {url}; used HTTP fallback")
            return alt
        return page

    async def _fetch_with_retry(self, context: Any, url: str) -> PageContent:
        last: PageContent | None = None
        for attempt in range(2):
            page = (
                await self._fetch_browser(context, url)
                if context is not None
                else await self._fetch_http(url)
            )
            last = page
            if page.error is None:
                return page
            if attempt == 0:
                await asyncio.sleep(1.0)
        assert last is not None
        return last

    async def _fetch_browser(self, context: Any, url: str) -> PageContent:
        """Render a page in Chromium, snapshot the DOM and extract cleaned content."""
        page = None
        try:
            page = await context.new_page()
            response = await page.goto(
                url, wait_until="domcontentloaded", timeout=self.settings.page_timeout_ms
            )
            status = response.status if response is not None else None
            await self._settle_page(page)
            title, html, final_url, links = await self._snapshot_page(page)
            text = clean_html_to_markdown(html, final_url or url)
            return _populate_signals(
                PageContent(
                    url=url,
                    final_url=final_url,
                    status_code=status,
                    title=title,
                    text=text,
                    html_chars=len(html),
                    clean_chars=len(text),
                    links=links,
                    blocked=detect_blocked(status, title, text),
                    error=f"HTTP {status}" if status in (404, 410) else None,
                    fetcher="playwright",
                )
            )
        except Exception as exc:
            return PageContent(url=url, error=short_error(exc), fetcher="playwright")
        finally:
            if page is not None:
                with contextlib.suppress(Exception):
                    await page.close()

    async def _settle_page(self, page: Any) -> None:
        """Wait for network idle then nudge lazy-loaded content into the DOM."""
        timeout = min(6000, self.settings.page_timeout_ms)
        with contextlib.suppress(Exception):
            await page.wait_for_load_state("networkidle", timeout=timeout)
        await page.wait_for_timeout(self.settings.settle_ms)
        with contextlib.suppress(Exception):
            await page.evaluate("window.scrollTo(0, document.body ? document.body.scrollHeight : 0)")
            await page.wait_for_timeout(500)

    async def _snapshot_page(self, page: Any) -> tuple[str, str, str, list[dict[str, str]]]:
        """Capture title, rendered HTML, final URL and anchors from a loaded page."""
        title = ((await page.title()) or "").strip()[:200]
        final_url = page.url
        html = await page.content()
        links = await self._eval_links(page, html, final_url)
        return title, html, final_url, links

    @staticmethod
    async def _eval_links(page: Any, html: str, final_url: str) -> list[dict[str, str]]:
        try:
            return await page.eval_on_selector_all("a[href]", SELECTOR_JS)
        except Exception:
            return parse_links_from_html(html, final_url)

    async def _fetch_http(self, url: str) -> PageContent:
        try:
            response = await self._http.get(url)
            html = response.text or ""
            title = self._extract_title(html)
            final_url = str(response.url)
            text = clean_html_to_markdown(html, final_url)
            links = parse_links_from_html(html, final_url)
            return _populate_signals(
                PageContent(
                    url=url,
                    final_url=final_url,
                    status_code=response.status_code,
                    title=title,
                    text=text,
                    html_chars=len(html),
                    clean_chars=len(text),
                    links=links,
                    blocked=detect_blocked(response.status_code, title, text),
                    error=f"HTTP {response.status_code}" if response.status_code in (404, 410) else None,
                    fetcher="http",
                )
            )
        except Exception as exc:
            return PageContent(url=url, error=short_error(exc), fetcher="http")

    @staticmethod
    def _extract_title(html: str) -> str:
        match = re.search(r"<title[^>]*>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
        if not match:
            return ""
        return re.sub(r"\s+", " ", match.group(1)).strip()[:200]
