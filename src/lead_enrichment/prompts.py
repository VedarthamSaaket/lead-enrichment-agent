"""Prompt templates for structured extraction and the gap-closing planner."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .crawler import PageContent

SYSTEM_PROMPT = """You are a precise B2B lead-enrichment analyst.
Extract structured company intelligence ONLY from the supplied website content.
Rules:
- Never invent facts, people, emails, or URLs that are not supported by the content.
- Use the provided deterministic hints (emails / LinkedIn URLs detected on the pages) when relevant.
- If something is unknown, return an empty list for list fields, "Unknown" for text fields, and
  lower the confidence score accordingly.
- company_overview must be exactly two concise sentences.
- contact_emails: only generic/public company emails (e.g. info@, sales@, support@, contact@, hello@).
  Do not include personal addresses or placeholder examples.
- leadership: only real, named people whose role is stated on the pages. linkedin_url is null
  unless a LinkedIn profile URL is present in the content or hints.
- confidence_score must be a number between 0.0 and 1.0 reflecting completeness and reliability.
Return valid JSON matching the requested schema."""


def build_site_context(pages: list[PageContent], max_total_chars: int) -> str:
    """Concatenate per-page markdown under SOURCE headers within a total char budget."""
    usable = [page for page in pages if page.text.strip()]
    if not usable:
        return ""
    per_page_budget = max(1200, max_total_chars // len(usable))
    blocks: list[str] = []
    for page in usable:
        text = page.text.strip()[:per_page_budget]
        blocks.append(f"### SOURCE: {page.url}\n{text}")
    context = "\n\n".join(blocks)
    if len(context) > max_total_chars:
        context = context[:max_total_chars]
    return context


def build_extraction_prompt(
    domain: str,
    pages: list[PageContent],
    detected_emails: list[str],
    detected_linkedin: list[str],
    max_total_chars: int = 24000,
) -> str:
    """Build the user prompt for structured company-intelligence extraction."""
    context = build_site_context(pages, max_total_chars)
    emails_line = ", ".join(detected_emails) if detected_emails else "(none detected)"
    linkedin_line = ", ".join(detected_linkedin) if detected_linkedin else "(none detected)"
    visited = "\n".join(f"- {page.url}" for page in pages)
    return f"""Target domain: {domain}

Pages visited:
{visited}

Deterministic hints extracted from the pages:
- emails detected on pages: {emails_line}
- LinkedIn profile URLs detected: {linkedin_line}

Cleaned website content (markdown; navigation/scripts/boilerplate already stripped):
<<<
{context}
>>>

Task:
1. company_name: official name.
2. company_overview: exactly 2 concise sentences describing what the company does.
3. target_audience: who the product is built for (specific ICP, e.g. "Backend developers building APIs").
4. contact_emails: public/generic company emails found in the content above.
5. leadership: named founders/executives/team members with role/title and linkedin_url (only if
   visibly present in the content or hints; otherwise null).
6. confidence_score: 0.0-1.0 based on how complete and explicit the evidence is.
7. confidence_reason: one short sentence explaining the score.

Base every field strictly on the content above."""


PLANNER_SYSTEM_PROMPT = """You are the planning step of an autonomous lead-enrichment agent.
Structured intelligence has already been extracted from a company's website.
Inspect the detected gaps, candidate URLs, and already-searched people, then call exactly ONE tool:
- search_linkedin: look up a named person's LinkedIn profile on the web.
- crawl_url: fetch one more same-company page to gather missing evidence.
- finish: stop, when the remaining gaps cannot be closed with the available tools.
Rules:
- Prefer search_linkedin for leaders missing LinkedIn URLs.
- Only pass a URL from the candidate list (or another clearly relevant same-domain URL) to crawl_url.
- Never search a person listed as already searched.
- Always call exactly one tool."""


def build_planner_prompt(
    domain: str,
    intel: object,
    gaps: list[str],
    candidates: list[str],
    searched: set[str],
) -> str:
    """Build the planner prompt describing gaps, candidate URLs and searched people."""
    intel_json = json.dumps(
        intel.model_dump() if hasattr(intel, "model_dump") else intel,  # type: ignore[union-attr]
        indent=2,
        ensure_ascii=False,
    )
    gaps_block = "\n".join(f"- {gap}" for gap in gaps) or "- (none)"
    candidates_block = "\n".join(f"- {url}" for url in candidates) or "- (none)"
    searched_block = ", ".join(sorted(searched)) or "(none)"
    return f"""Company domain: {domain}

Current extracted intelligence (JSON):
{intel_json}

Detected gaps:
{gaps_block}

Unvisited same-domain candidate URLs:
{candidates_block}

People already searched: {searched_block}

Call exactly one tool now."""
