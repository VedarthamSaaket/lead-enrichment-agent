from __future__ import annotations

import pytest

from lead_enrichment.extractor import (
    clean_html_to_markdown,
    extract_emails,
    extract_linkedin_urls,
    links_to_emails,
    links_to_linkedin,
    normalize_domain_to_url,
    normalize_text,
    rank_subpages,
    select_subpages,
)

BASE = "https://acme.io"

LINKS = [
    ("https://acme.io/about", "About"),
    ("https://acme.io/about-us", "About us"),
    ("https://acme.io/contact-us", "Contact us"),
    ("https://acme.io/pricing", "Pricing"),
    ("https://acme.io/blog/how-we-built-it", "Blog"),
    ("https://acme.io/docs/api", "Docs"),
    ("https://acme.io/careers", "Careers"),
    ("https://acme.io/login", "Log in"),
    ("https://twitter.com/acme", "Twitter"),
    ("https://acme.io/solutions/innovation-teams", "Innovation Teams"),
    ("https://acme.io/product", "Learn more about the Acme platform"),
    ("https://acme.io/customer-stories/bigco", "A customer story"),
    ("https://acme.io/company/press-media", "Press"),
    ("https://acme.io/team", "Team"),
    ("https://acme.io/company", "Company"),
]


def _as_link_dicts() -> list[dict[str, str]]:
    return [{"href": href, "text": text} for href, text in LINKS]


def test_normalize_domain_to_url_handles_www_and_ports():
    assert normalize_domain_to_url("WWW.Postman.com") == "https://postman.com"
    assert normalize_domain_to_url("http://127.0.0.1:8765") == "http://127.0.0.1:8765"
    with pytest.raises(ValueError):
        normalize_domain_to_url("")


def test_clean_html_to_markdown_drops_scripts_and_styles():
    html = """<html><head><style>p{color:red}</style></head><body>
    <nav>Nav Home Pricing</nav>
    <main><h1>About Acme</h1>
    <p>Acme builds developer tools. Contact hello@acme.io.</p>
    <script>var secret = 1;</script></main></body></html>"""
    markdown = clean_html_to_markdown(html, "https://acme.io/about")
    assert "Acme builds developer tools" in markdown
    assert "hello@acme.io" in markdown
    assert "var secret" not in markdown
    assert "color:red" not in markdown


def test_clean_html_to_markdown_dedupes_repeated_lines():
    repeated = "<p>Same boilerplate line repeated</p>" * 5
    html = f"<html><body>{repeated}<p>Real content here</p></body></html>"
    markdown = clean_html_to_markdown(html)
    assert markdown.count("Same boilerplate line repeated") <= 2
    assert "Real content here" in markdown


def test_extract_emails_filters_junk_and_assets():
    text = "sales@acme.io, support@acme.io, test@example.com, logo@2x.png, x@file.css"
    assert extract_emails(text) == ["sales@acme.io", "support@acme.io"]


def test_extract_linkedin_urls_only_profiles():
    text = "https://www.linkedin.com/in/jane-doe/ and https://linkedin.com/company/acme"
    assert extract_linkedin_urls(text) == ["https://www.linkedin.com/in/jane-doe"]


def test_links_to_emails_and_linkedin():
    links = [
        {"href": "mailto:sales@acme.io?subject=hi", "text": "Email"},
        {"href": "https://www.linkedin.com/in/jane-doe/", "text": "Jane"},
    ]
    assert links_to_emails(links) == ["sales@acme.io"]
    assert links_to_linkedin(links) == ["https://www.linkedin.com/in/jane-doe"]


def test_normalize_text_ascii_punctuation():
    assert normalize_text("open\u2011source \u201ctools\u201d") == 'open-source "tools"'


def test_select_subpages_ranks_relevant_and_skips_noise():
    urls = select_subpages(BASE, _as_link_dicts(), max_pages=4)
    assert urls == [
        "https://acme.io/about",
        "https://acme.io/about-us",
        "https://acme.io/team",
        "https://acme.io/company",
    ]


def test_select_subpages_rejects_long_anchor_and_noise_paths():
    all_urls = select_subpages(BASE, _as_link_dicts(), max_pages=20)
    assert "https://acme.io/product" not in all_urls
    assert "https://acme.io/solutions/innovation-teams" not in all_urls
    assert "https://acme.io/customer-stories/bigco" not in all_urls
    assert "https://acme.io/company/press-media" not in all_urls
    assert "https://twitter.com/acme" not in all_urls
    assert "https://acme.io/team" in all_urls


def test_rank_subpages_respects_skip_urls():
    ranked = rank_subpages(
        BASE, _as_link_dicts(), skip_urls={"https://acme.io/about"}
    )
    assert "https://acme.io/about" not in [url for url, _ in ranked]
