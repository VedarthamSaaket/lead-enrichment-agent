from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from lead_enrichment.config import Settings
from lead_enrichment.crawler import Crawler
from lead_enrichment.fetcher import PageContent, PageFetcher
from lead_enrichment.search import GOOGLE_HOME, SearchClient


def _settings(**overrides: Any) -> Settings:
    defaults: dict[str, Any] = dict(
        provider="test",
        model="test-model",
        api_key="key",
        base_url="http://localhost",
        max_pages=4,
        enable_search=False,
    )
    defaults.update(overrides)
    return Settings(**defaults)


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


class _FakeBox:
    def __init__(self, page: _FakeGooglePage):
        self.page = page

    async def fill(self, query: str) -> None:
        self.page.filled = query

    async def press(self, key: str) -> None:
        self.page.pressed = key


class _FakeGooglePage:
    def __init__(self, *, raw: list[dict[str, str]] | None = None, has_box: bool = True, sorry: bool = False):
        self.raw = raw or []
        self.has_box = has_box
        self.url = "https://www.google.com/sorry/index" if sorry else GOOGLE_HOME
        self.filled = ""
        self.pressed = ""

    async def goto(self, url: str, **kwargs: Any) -> None:
        self.goto_url = url

    async def wait_for_timeout(self, ms: int) -> None:
        return None

    async def query_selector(self, selector: str) -> _FakeBox | None:
        return _FakeBox(self) if self.has_box else None

    async def wait_for_url(self, pattern: Any, timeout: int = 0) -> None:
        return None

    async def evaluate(self, script: str) -> list[dict[str, str]]:
        return self.raw


class _FakeRequest:
    def __init__(self, location: str = "", raise_error: bool = False):
        self.location = location
        self.raise_error = raise_error
        self.calls: list[str] = []

    async def get(self, href: str, max_redirects: int = 0) -> Any:
        self.calls.append(href)
        if self.raise_error:
            raise RuntimeError("request failed")
        return SimpleNamespace(headers={"location": self.location})


class _FakeContext:
    def __init__(self, page: _FakeGooglePage, location: str = "", raise_error: bool = False):
        self.page = page
        self.request = _FakeRequest(location, raise_error)
        self.closed = False
        self.init_scripts: list[str] = []

    async def add_init_script(self, script: str) -> None:
        self.init_scripts.append(script)

    async def new_page(self) -> _FakeGooglePage:
        return self.page

    async def close(self) -> None:
        self.closed = True


class _FakeBrowser:
    def __init__(self, context: _FakeContext):
        self.context = context
        self.kwargs: dict[str, Any] = {}

    async def new_context(self, **kwargs: Any) -> _FakeContext:
        self.kwargs = kwargs
        return self.context


def test_search_backend_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("TAVILY_API_KEY", "SERPAPI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    client = SearchClient()
    assert client.backend == "browser-google"
    monkeypatch.setenv("SERPAPI_API_KEY", "serp")
    assert SearchClient().backend == "serpapi"
    monkeypatch.setenv("TAVILY_API_KEY", "tav")
    assert SearchClient().backend == "tavily"
    _run(client.aclose())


def test_search_captures_errors_without_raising(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("TAVILY_API_KEY", "SERPAPI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    client = SearchClient()

    async def broken(query: str, max_results: int) -> list[dict[str, str]]:
        raise RuntimeError("blocked")

    client._google_browser = broken  # type: ignore[method-assign]
    assert _run(client.search("q")) == []
    assert client.last_error is not None and "blocked" in client.last_error
    _run(client.aclose())


def test_find_linkedin_guards_empty_and_uses_search_results() -> None:
    client = SearchClient()

    async def fake_search(query: str, max_results: int = 5) -> list[dict[str, str]]:
        return [
            {
                "title": "Jane Doe - CTO at Acme",
                "url": "https://www.linkedin.com/in/jane-doe",
                "snippet": "Acme",
            }
        ]

    client.search = fake_search  # type: ignore[method-assign]
    assert _run(client.find_linkedin("", "Acme", "acme.io")) is None
    assert _run(client.find_linkedin("Jane Doe", "", "acme.io")) is None
    found = _run(client.find_linkedin("Jane Doe", "Acme", "acme.io"))
    assert found == "https://www.linkedin.com/in/jane-doe"
    _run(client.aclose())


def test_google_browser_collects_and_resolves_results() -> None:
    client = SearchClient()
    raw = [{"title": "Jane Doe", "href": "https://www.google.com/goto?url=abc", "snippet": "Acme"}]
    page = _FakeGooglePage(raw=raw)
    context = _FakeContext(page, location="https://www.linkedin.com/in/jane-doe")
    client._browser = _FakeBrowser(context)  # type: ignore[assignment]
    results = _run(client._google_browser("Jane Doe linkedin", 3))
    assert results == [
        {
            "title": "Jane Doe",
            "url": "https://www.linkedin.com/in/jane-doe",
            "snippet": "Acme",
        }
    ]
    assert page.filled == "Jane Doe linkedin"
    assert page.pressed == "Enter"
    assert context.closed is True
    _run(client.aclose())


def test_google_browser_handles_sorry_and_missing_search_box() -> None:
    client = SearchClient()
    sorry_context = _FakeContext(_FakeGooglePage(sorry=True))
    client._browser = _FakeBrowser(sorry_context)  # type: ignore[assignment]
    assert _run(client._google_browser("q", 3)) == []
    assert sorry_context.closed is True
    box_context = _FakeContext(_FakeGooglePage(has_box=False))
    client._browser = _FakeBrowser(box_context)  # type: ignore[assignment]
    assert _run(client._google_browser("q", 3)) == []
    _run(client.aclose())


def test_resolve_redirect_variants() -> None:
    url_shortcut = "https://www.google.com/url?q=https%3A%2F%2Facme.io%2Fabout"
    assert _run(SearchClient._resolve_redirect(None, url_shortcut)) == "https://acme.io/about"
    context = SimpleNamespace(request=_FakeRequest(location="https://www.linkedin.com/in/jane"))
    assert _run(SearchClient._resolve_redirect(context, "https://www.google.com/goto?url=abc")) == "https://www.linkedin.com/in/jane"
    failing = SimpleNamespace(request=_FakeRequest(raise_error=True))
    assert _run(SearchClient._resolve_redirect(failing, "https://www.google.com/goto?url=abc")) == "https://www.google.com/goto?url=abc"
    assert _run(SearchClient._resolve_redirect(context, "")) == ""
    assert _run(SearchClient._resolve_redirect(context, "https://acme.io/about")) == "https://acme.io/about"


def test_tavily_and_serpapi_backends_parse_payloads() -> None:
    class _FakeHttp:
        def __init__(self, payload: dict[str, Any]):
            self.payload = payload
            self.calls: list[tuple[str, dict[str, Any]]] = []

        async def post(self, url: str, json: dict[str, Any]) -> Any:
            self.calls.append((url, json))
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: self.payload)

        async def get(self, url: str, params: dict[str, Any]) -> Any:
            self.calls.append((url, params))
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: self.payload)

    tavily = SearchClient()
    tavily.tavily_key = "tav"
    tavily._http = _FakeHttp({"results": [{"title": "t", "url": "u", "content": "c"}]})  # type: ignore[assignment]
    assert _run(tavily.search("q")) == [{"title": "t", "url": "u", "snippet": "c"}]
    _run(tavily.aclose())

    serp = SearchClient()
    serp.serpapi_key = "serp"
    serp._http = _FakeHttp({"organic_results": [{"title": "t", "link": "u", "snippet": "s"}]})  # type: ignore[assignment]
    assert _run(serp.search("q")) == [{"title": "t", "url": "u", "snippet": "s"}]
    _run(serp.aclose())


class _FakeBrowserPage:
    def __init__(self, html: str, status: int = 200, *, fail_goto: bool = False, fail_links: bool = False):
        self.html = html
        self.status = status
        self.fail_goto = fail_goto
        self.fail_links = fail_links
        self.url = "https://acme.io/about"
        self.closed = False

    async def goto(self, url: str, **kwargs: Any) -> Any:
        if self.fail_goto:
            raise RuntimeError("navigation timeout")
        return SimpleNamespace(status=self.status)

    async def wait_for_load_state(self, state: str, timeout: int = 0) -> None:
        raise RuntimeError("networkidle timeout")

    async def wait_for_timeout(self, ms: int) -> None:
        return None

    async def evaluate(self, script: str) -> None:
        return None

    async def title(self) -> str:
        return "About Acme"

    async def content(self) -> str:
        return self.html

    async def eval_on_selector_all(self, selector: str, script: str) -> list[dict[str, str]]:
        if self.fail_links:
            raise RuntimeError("no links")
        return [{"href": "https://www.linkedin.com/in/jane-doe", "text": "Jane"}]

    async def close(self) -> None:
        self.closed = True


class _FakeBrowserContext:
    def __init__(self, page: _FakeBrowserPage):
        self.page = page

    async def new_page(self) -> _FakeBrowserPage:
        return self.page


def test_fetcher_fetch_browser_cleans_html_and_extracts_signals() -> None:
    fetcher = PageFetcher(_settings())
    html = (
        "<html><body><h1>About Acme</h1>"
        "<p>Acme builds tools for API teams. hello@acme.io</p></body></html>"
    )
    page = _FakeBrowserPage(html)
    result = _run(fetcher._fetch_browser(_FakeBrowserContext(page), "https://acme.io/about"))
    assert result.fetcher == "playwright"
    assert result.status_code == 200
    assert "Acme builds tools" in result.text
    assert "hello@acme.io" in result.emails
    assert "https://www.linkedin.com/in/jane-doe" in result.linkedin_urls
    assert result.html_chars == len(html)
    assert result.clean_chars == len(result.text)
    assert page.closed is True
    _run(fetcher.close())


def test_fetcher_fetch_browser_handles_errors_blocked_and_link_fallback() -> None:
    fetcher = PageFetcher(_settings())
    failing = _FakeBrowserPage("", fail_goto=True)
    error_result = _run(fetcher._fetch_browser(_FakeBrowserContext(failing), "https://acme.io/about"))
    assert error_result.error is not None and "navigation timeout" in error_result.error
    blocked_page = _FakeBrowserPage("<html><body>Access Denied</body></html>", status=403)
    blocked = _run(fetcher._fetch_browser(_FakeBrowserContext(blocked_page), "https://acme.io/x"))
    assert blocked.blocked is True
    not_found = _FakeBrowserPage("<html><body>Not found</body></html>", status=404)
    missing = _run(fetcher._fetch_browser(_FakeBrowserContext(not_found), "https://acme.io/missing"))
    assert missing.error == "HTTP 404"
    fallback_page = _FakeBrowserPage(
        "<html><body><a href='/contact'>Contact</a><p>Some content</p></body></html>", fail_links=True
    )
    fallback = _run(fetcher._fetch_browser(_FakeBrowserContext(fallback_page), "https://acme.io/x"))
    assert any(link["href"].endswith("/contact") for link in fallback.links)
    _run(fetcher.close())


def test_fetcher_http_fallback_records_recovered_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    fetcher = PageFetcher(_settings())

    async def fake_http(url: str) -> PageContent:
        return PageContent(
            url=url,
            final_url=url,
            status_code=200,
            title="t",
            text="x" * 300,
            html_chars=900,
            clean_chars=300,
        )

    monkeypatch.setattr(fetcher, "_fetch_http", fake_http)
    warnings: list[str] = []
    thin = PageContent(url="https://acme.io", error="TimeoutError: x")
    recovered = _run(fetcher._maybe_http_fallback(thin, "https://acme.io", warnings))
    assert recovered.text == "x" * 300
    assert warnings and warnings[0].startswith("recovered:")
    good = PageContent(url="https://acme.io", text="y" * 400)
    assert _run(fetcher._maybe_http_fallback(good, "https://acme.io", warnings)) is good
    _run(fetcher.close())


def test_fetcher_retry_and_single_fetch_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    fetcher = PageFetcher(_settings())
    calls = {"count": 0}

    async def flaky_browser(context: Any, url: str) -> PageContent:
        calls["count"] += 1
        if calls["count"] == 1:
            return PageContent(url=url, error="TimeoutError: first")
        return PageContent(url=url, text="z" * 300)

    async def no_sleep(seconds: float) -> None:
        return None

    monkeypatch.setattr(fetcher, "_fetch_browser", flaky_browser)
    monkeypatch.setattr("lead_enrichment.fetcher.asyncio.sleep", no_sleep)
    page = _run(fetcher._fetch_with_retry(object(), "https://acme.io"))
    assert page.error is None and calls["count"] == 2

    async def fake_http(url: str) -> PageContent:
        return PageContent(url=url, text="http" * 100)

    monkeypatch.setattr(fetcher, "_fetch_http", fake_http)
    monkeypatch.setattr(fetcher, "_fetch_browser", flaky_browser)
    single = _run(fetcher.fetch_single("https://acme.io/x"))
    assert single.text
    _run(fetcher.close())


def test_crawler_initial_pool_probes_when_no_links_match() -> None:
    crawler = Crawler(_settings(max_pages=4))
    steps: list[str] = []
    home = PageContent(url="https://acme.io", final_url="https://acme.io/", links=[])
    pool, visited = crawler._initial_pool(home, "https://acme.io", steps)
    assert pool == {"https://acme.io/about": 5, "https://acme.io/contact": 5}
    assert "acme.io/" in visited
    assert any("probing conventional paths" in step for step in steps)
    _run(crawler.close())
