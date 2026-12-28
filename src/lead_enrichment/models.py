"""Pydantic schemas for LLM structured output and pipeline reports."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class TeamMember(BaseModel):
    """One named leader/founder with role and optional LinkedIn profile URL."""

    name: str = Field(description="Full name of the person as written on the site.")
    role: str = Field(description="Job title or role, e.g. 'Co-founder & CEO'.")
    linkedin_url: str | None = Field(
        default=None,
        description="LinkedIn profile URL (https://www.linkedin.com/in/...) or null if not found.",
    )


class CompanyIntel(BaseModel):
    """Structured company intelligence extracted from the crawled website content."""

    company_name: str = Field(description="Official company name.")
    company_overview: str = Field(
        description="Concise 2-sentence summary of what the company does."
    )
    target_audience: str = Field(
        description="Target audience / ICP: who the product is built for."
    )
    contact_emails: list[str] = Field(
        description="Generic or public contact emails found on the site (info@, sales@, support@)."
    )
    leadership: list[TeamMember] = Field(
        description="Named founders/leaders with their roles and LinkedIn URLs if discoverable."
    )
    confidence_score: float = Field(
        description="Estimated quality/completeness of the extracted data, between 0.0 and 1.0."
    )
    confidence_reason: str = Field(
        description="One short sentence justifying the confidence score."
    )


class PageSummary(BaseModel):
    """Compact crawl metadata for one visited page."""

    url: str
    final_url: str | None = None
    status_code: int | None = None
    title: str = ""
    html_chars: int = 0
    clean_chars: int = 0
    blocked: bool = False
    error: str | None = None


class DomainReport(BaseModel):
    """Full result record for one domain: intel, crawl metadata, trace and cost."""

    domain: str
    status: Literal["ok", "partial", "failed"]
    company: CompanyIntel | None = None
    pages: list[PageSummary] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)
    tokens_used: int = 0
    estimated_cost_usd: float = 0.0
    duration_seconds: float = 0.0
