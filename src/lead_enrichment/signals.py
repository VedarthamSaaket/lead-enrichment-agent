"""Deterministic email / LinkedIn normalization helpers."""

from __future__ import annotations

from .extractor import EMAIL_RE, LINKEDIN_RE


def dedupe_emails(candidates: list[str]) -> list[str]:
    """Normalize, validate and de-duplicate email candidates."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in candidates:
        email = (raw or "").strip().lower().strip(".,;:()[]<>\"'")
        if (not email or "@" not in email or email in seen) or not EMAIL_RE.fullmatch(email):
            continue
        seen.add(email)
        out.append(email)
    return out


def merge_emails(site_emails: list[str], llm_emails: list[str], domain_root: str) -> list[str]:
    """Site-detected emails are ground truth; LLM emails kept only on the company's domain."""
    kept_llm = [
        email
        for email in llm_emails
        if email.lower().rsplit("@", 1)[-1].endswith(domain_root.lower())
    ]
    return dedupe_emails([*site_emails, *kept_llm])


def valid_linkedin(url: str | None) -> str | None:
    """Return the canonical LinkedIn profile URL only if it is an /in/ profile."""
    if not url:
        return None
    match = LINKEDIN_RE.search(url)
    return match.group(0).rstrip("/") if match else None
