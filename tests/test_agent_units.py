from __future__ import annotations

import pytest

from lead_enrichment.llm import _to_strict_schema, estimate_cost_usd
from lead_enrichment.models import CompanyIntel
from lead_enrichment.search import SearchClient
from lead_enrichment.signals import dedupe_emails, merge_emails, valid_linkedin


def test_dedupe_emails_is_case_insensitive_and_validates():
    assert dedupe_emails(["A@X.io", "a@x.io", "not-an-email", "b@x.io"]) == [
        "a@x.io",
        "b@x.io",
    ]


def test_merge_emails_keeps_site_emails_and_only_company_domain_llm_emails():
    merged = merge_emails(
        ["site@acme.io"], ["llm@acme.io", "someone@gmail.com"], "acme.io"
    )
    assert merged == ["site@acme.io", "llm@acme.io"]


def test_valid_linkedin_extracts_profile_url_only():
    assert (
        valid_linkedin("https://www.linkedin.com/in/jane-doe/")
        == "https://www.linkedin.com/in/jane-doe"
    )
    assert valid_linkedin("https://example.com/in/jane") is None
    assert valid_linkedin(None) is None


def test_strict_schema_marks_objects_strict_and_required():
    schema = _to_strict_schema(CompanyIntel)
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"].keys())
    team = schema["$defs"]["TeamMember"]
    assert team["additionalProperties"] is False
    assert set(team["required"]) == {"name", "role", "linkedin_url"}


def test_estimate_cost_uses_price_table():
    assert estimate_cost_usd("openai/gpt-oss-120b", 1_000_000, 1_000_000) == pytest.approx(0.9)
    assert estimate_cost_usd("unknown-model", 1000, 1000) == 0.0


def test_pick_linkedin_prefers_name_and_company_match():
    strong = [
        {
            "title": "Jane Doe - CTO at Acme",
            "url": "https://www.linkedin.com/in/jane-doe-123",
            "snippet": "Acme",
        }
    ]
    assert (
        SearchClient._pick_linkedin(strong, "Jane Doe", "Acme", "acme.io")
        == "https://www.linkedin.com/in/jane-doe-123"
    )
    unrelated = [
        {"title": "Bob Smith", "url": "https://www.linkedin.com/in/bob", "snippet": "Acme"}
    ]
    assert SearchClient._pick_linkedin(unrelated, "Jane Doe", "Acme", "acme.io") is None
    weak = [
        {
            "title": "Jane Doe",
            "url": "https://www.linkedin.com/in/jane-doe-123",
            "snippet": "random",
        }
    ]
    assert (
        SearchClient._pick_linkedin(weak, "Jane Doe", "Acme", "acme.io")
        == "https://www.linkedin.com/in/jane-doe-123"
    )
