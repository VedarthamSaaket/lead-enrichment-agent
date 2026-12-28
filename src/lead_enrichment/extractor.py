"""HTML-to-text cleaning, deterministic signal extraction and subpage ranking."""

from __future__ import annotations

import re
from urllib.parse import unquote, urljoin, urlparse

from bs4 import BeautifulSoup

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
LINKEDIN_RE = re.compile(
    r"https?://(?:[a-z]{2,3}\.)?linkedin\.com/in/[A-Za-z0-9_%\-]+/?", re.IGNORECASE
)

JUNK_EMAIL_MARKERS = (
    "example.com",
    "example.org",
    "sentry.io",
    "wixpress.com",
    "domain.com",
    "email.com",
    "@2x",
    "@3x",
)
JUNK_EMAIL_SUFFIXES = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".webp",
    ".css",
    ".js",
)

SUBPAGE_KEYWORDS: dict[str, int] = {
    "about": 10,
    "about-us": 10,
    "company": 9,
    "who-we-are": 10,
    "our-story": 8,
    "team": 10,
    "our-team": 10,
    "leadership": 10,
    "leaders": 9,
    "founders": 9,
    "founder": 9,
    "people": 7,
    "management": 8,
    "contact": 9,
    "contact-us": 9,
    "get-in-touch": 7,
    "pricing": 6,
    "plans": 5,
    "mission": 5,
    "customers": 4,
}

SKIP_SEGMENTS = {
    "blog",
    "docs",
    "documentation",
    "api",
    "reference",
    "login",
    "signin",
    "signup",
    "sign-up",
    "register",
    "privacy",
    "terms",
    "legal",
    "cookies",
    "cookie-policy",
    "careers",
    "jobs",
    "changelog",
    "status",
    "sitemap",
    "support",
    "help",
    "community",
    "events",
    "webinars",
    "security",
    "trust",
    "partners",
    "customer-stories",
    "case-studies",
    "stories",
    "press-media",
    "press",
    "newsroom",
}

SKIP_EXTENSIONS = (
    "pdf",
    "png",
    "jpg",
    "jpeg",
    "gif",
    "svg",
    "webp",
    "zip",
    "mp4",
    "mp3",
    "css",
    "js",
    "xml",
    "json",
    "ico",
    "woff",
    "woff2",
)

_UNICODE_MAP = str.maketrans(
    {
        "\u2010": "-",
        "\u2011": "-",
        "\u2012": "-",
        "\u2013": "-",
        "\u2014": "-",
        "\u00a0": " ",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
    }
)


def normalize_text(value: str) -> str:
    """Normalize unicode punctuation (non-breaking hyphens, quotes) to ASCII."""
    return (value or "").translate(_UNICODE_MAP).strip()


def _keyword_patterns() -> dict[str, tuple[int, re.Pattern[str]]]:
    """Compile word-boundary regexes for every subpage keyword."""
    patterns: dict[str, tuple[int, re.Pattern[str]]] = {}
    for keyword, weight in SUBPAGE_KEYWORDS.items():
        words = r"[\s\-_/]".join(re.escape(part) for part in keyword.split("-"))
        patterns[keyword] = (weight, re.compile(r"\b" + words + r"\b"))
    return patterns


KEYWORD_PATTERNS = _keyword_patterns()


def normalize_domain_to_url(domain: str) -> str:
    """Convert a bare domain (or URL) into a clean site root URL."""
    value = (domain or "").strip().lower()
    if not value:
        raise ValueError("empty domain")
    if not value.startswith(("http://", "https://")):
        value = f"https://{value}"
    parsed = urlparse(value)
    scheme = parsed.scheme or "https"
    host = parsed.netloc.lower().removeprefix("www.")
    if not host:
        raise ValueError(f"invalid domain: {domain!r}")
    return f"{scheme}://{host}"


def _tidy_markdown(text: str) -> str:
    """Drop images, collapse whitespace and remove repeated navigation lines."""
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = text.replace("\u00a0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    kept: list[str] = []
    seen: dict[str, int] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            if kept and kept[-1] != "":
                kept.append("")
            continue
        seen[line] = seen.get(line, 0) + 1
        if seen[line] > 2 or (kept and kept[-1] == line):
            continue
        kept.append(line)
    return "\n".join(kept).strip()


def _fallback_extract(html: str) -> str:
    """Extract visible text with BeautifulSoup when trafilatura yields too little."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(
        [
            "script", "style", "noscript", "svg", "header", "nav", "footer", "form",
            "iframe", "button", "template", "aside", "canvas",
        ]
    ):
        tag.decompose()
    lines = [" ".join(raw.split()) for raw in soup.get_text("\n").splitlines()]
    return "\n".join(line for line in lines if line)


def clean_html_to_markdown(html: str, url: str = "") -> str:
    """Turn rendered HTML into compact markdown/text, dropping nav/script/style noise."""
    text = ""
    if html:
        try:
            import trafilatura

            text = (
                trafilatura.extract(
                    html,
                    url=url or None,
                    output_format="markdown",
                    include_links=True,
                    include_tables=True,
                    favor_recall=True,
                )
                or ""
            )
        except Exception:
            text = ""
    if len(text.strip()) < 200:
        fallback = _fallback_extract(html)
        if len(fallback) > len(text):
            text = fallback
    return _tidy_markdown(text)


def parse_links_from_html(html: str, base_url: str) -> list[dict[str, str]]:
    """Extract absolute anchor hrefs and labels from raw HTML."""
    soup = BeautifulSoup(html, "html.parser")
    links: list[dict[str, str]] = []
    for anchor in soup.find_all("a", href=True)[:600]:
        href = urljoin(base_url, str(anchor["href"]).strip())
        label = " ".join(anchor.get_text(" ", strip=True).split())[:120]
        links.append({"href": href, "text": label})
    return links


def extract_emails(text: str) -> list[str]:
    """Find plausible public emails, filtering image/asset placeholders."""
    found: set[str] = set()
    for match in EMAIL_RE.findall(text or ""):
        email = match.lower().strip(".,;:()[]<>\"'")
        if email.count("@") != 1 or any(marker in email for marker in JUNK_EMAIL_MARKERS):
            continue
        if email.endswith(JUNK_EMAIL_SUFFIXES) or email.startswith(("u003", "0x")):
            continue
        found.add(email)
    return sorted(found)


def extract_linkedin_urls(text: str) -> list[str]:
    """Find LinkedIn personal profile URLs (/in/ slugs) in text."""
    found: set[str] = set()
    for match in LINKEDIN_RE.finditer(text or ""):
        url = match.group(0).rstrip("/")
        if len(url.rsplit("/in/", 1)[-1]) >= 2:
            found.add(url)
    return sorted(found)


def links_to_emails(links: list[dict[str, str]]) -> list[str]:
    """Extract emails from mailto: hrefs."""
    found: set[str] = set()
    for link in links:
        href = link.get("href", "")
        if href.lower().startswith("mailto:"):
            found.update(extract_emails(href[7:].split("?", 1)[0]))
    return sorted(found)


def links_to_linkedin(links: list[dict[str, str]]) -> list[str]:
    """Extract LinkedIn profile URLs from anchor hrefs."""
    found: set[str] = set()
    for link in links:
        found.update(extract_linkedin_urls(link.get("href", "")))
    return sorted(found)


def _normalize_candidate(raw_url: str, base_host: str) -> tuple[str, str] | None:
    """Validate and normalize a same-site candidate URL; returns (url, path) or None."""
    parsed = urlparse(raw_url)
    if parsed.scheme not in ("http", "https"):
        return None
    host = parsed.netloc.lower().removeprefix("www.")
    if not (host == base_host or host.endswith("." + base_host)):
        return None
    path = unquote(parsed.path or "/").rstrip("/").lower()
    if not path:
        return None
    last_segment = path.rsplit("/", 1)[-1]
    if "." in last_segment and last_segment.rsplit(".", 1)[-1] in SKIP_EXTENSIONS:
        return None
    segments = [segment for segment in path.strip("/").split("/") if segment]
    if any(segment in SKIP_SEGMENTS for segment in segments):
        return None
    return f"{parsed.scheme}://{host}{path}", path


def _normalized_skip_set(base_url: str, skip_urls: set[str] | None) -> set[str]:
    """Build normalized keys for URLs that must not be re-crawled."""
    base_scheme = urlparse(base_url).scheme or "https"
    skip_norm: set[str] = set()
    for skip in skip_urls or set():
        parsed = urlparse(skip)
        scheme = parsed.scheme or base_scheme
        host = parsed.netloc.lower().removeprefix("www.")
        skip_norm.add(f"{scheme}://{host}{parsed.path.rstrip('/').lower() or '/'}")
    return skip_norm


def _link_score(link: dict[str, str], path: str) -> int:
    """Score one candidate link by path keywords and short anchor keywords."""
    path_segments = {
        segment.replace("_", "-") for segment in path.strip("/").split("/") if segment
    }
    anchor_plain = re.sub(r"[^a-z0-9]+", " ", (link.get("text") or "").lower()).strip()
    score = max(
        (weight for keyword, weight in SUBPAGE_KEYWORDS.items() if keyword in path_segments),
        default=0,
    )
    if score == 0 and anchor_plain and len(anchor_plain.split()) <= 3:
        for weight, pattern in KEYWORD_PATTERNS.values():
            if pattern.search(anchor_plain):
                score = max(score, weight)
    if score == 0:
        return 0
    depth = max(0, len([segment for segment in path.strip("/").split("/") if segment]) - 1)
    return max(0, score - depth * 2)


def rank_subpages(
    base_url: str,
    links: list[dict[str, str]],
    skip_urls: set[str] | None = None,
) -> list[tuple[str, int]]:
    """Rank same-site links by how likely they carry company/team/contact info.

    Returns [(normalized_url, score)] sorted by descending score.
    """
    base_parsed = urlparse(base_url)
    base_scheme = base_parsed.scheme or "https"
    base_host = base_parsed.netloc.lower().removeprefix("www.")
    skip_norm = _normalized_skip_set(base_url, skip_urls)
    scored: dict[str, int] = {}
    for link in links:
        href = link.get("href", "")
        normalized = _normalize_candidate(href, base_host) if href else None
        if normalized is None:
            continue
        norm_url, path = normalized
        if norm_url in skip_norm or f"{base_scheme}://{base_host}{path}" in skip_norm:
            continue
        score = _link_score(link, path)
        if score > 0:
            scored[norm_url] = max(scored.get(norm_url, 0), score)
    return sorted(scored.items(), key=lambda item: (-item[1], item[0]))


def select_subpages(
    base_url: str,
    links: list[dict[str, str]],
    max_pages: int,
    skip_urls: set[str] | None = None,
) -> list[str]:
    """Return up to max_pages top-ranked same-site subpage URLs."""
    if max_pages <= 0:
        return []
    return [url for url, _ in rank_subpages(base_url, links, skip_urls)[:max_pages]]
