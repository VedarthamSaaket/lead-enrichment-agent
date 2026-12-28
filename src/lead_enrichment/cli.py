"""Command-line interface for the lead-enrichment agent."""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

from .agent import LeadEnrichmentAgent
from .config import DEFAULT_PROVIDERS, Settings
from .models import CompanyIntel, DomainReport


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse CLI arguments for the lead-enrichment command."""
    parser = argparse.ArgumentParser(
        prog="lead-enrichment",
        description=(
            "Autonomous lead-enrichment agent: crawl company domains with headless "
            "Chromium and extract structured company intelligence via an LLM."
        ),
    )
    parser.add_argument("domains", nargs="*", help="Company domains, e.g. postman.com supabase.com")
    parser.add_argument(
        "--domains-file",
        help="Optional newline-separated file of domains (lines starting with # are ignored).",
    )
    parser.add_argument("--output", "-o", default="output.json", help="JSON output path.")
    parser.add_argument("--csv", dest="csv_path", default=None, help="Optional CSV output path.")
    parser.add_argument("--provider", choices=sorted(DEFAULT_PROVIDERS), default=None)
    parser.add_argument("--model", default=None)
    parser.add_argument(
        "--max-pages", type=int, default=None, help="Max pages per domain (incl. homepage)."
    )
    parser.add_argument(
        "--no-search", action="store_true", help="Disable web-search LinkedIn enrichment."
    )
    parser.add_argument("--quiet", "-q", action="store_true", help="Suppress progress output.")
    return parser.parse_args(argv)


def _domains_from_file(path: str) -> list[str]:
    """Read domains from a newline-separated file, ignoring blank/# lines."""
    text = Path(path).read_text(encoding="utf-8")
    return [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


def load_domains_from_args(args: argparse.Namespace) -> list[str]:
    """Merge positional domains and --domains-file, lowercased and de-duplicated."""
    raw_domains = [*args.domains, *(_domains_from_file(args.domains_file) if args.domains_file else [])]
    seen: set[str] = set()
    ordered: list[str] = []
    for raw in raw_domains:
        key = raw.strip().lower()
        if key and key not in seen:
            seen.add(key)
            ordered.append(key)
    return ordered


def _compression_ratio(html_chars: int, clean_chars: int) -> float:
    """Return cleaned-text size as a fraction of raw HTML size."""
    return round(clean_chars / html_chars, 4) if html_chars else 0.0


def report_to_payload(reports: list[DomainReport], settings: Settings) -> dict:
    """Build the top-level JSON payload with metadata, totals and per-domain results."""
    html_chars = sum(page.html_chars for report in reports for page in report.pages)
    clean_chars = sum(page.clean_chars for report in reports for page in report.pages)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "provider": settings.provider,
        "model": settings.model,
        "totals": {
            "domains": len(reports),
            "ok": sum(1 for report in reports if report.status == "ok"),
            "partial": sum(1 for report in reports if report.status == "partial"),
            "failed": sum(1 for report in reports if report.status == "failed"),
            "tokens_used": sum(report.tokens_used for report in reports),
            "estimated_cost_usd": round(sum(report.estimated_cost_usd for report in reports), 6),
            "html_chars_crawled": html_chars,
            "clean_chars_extracted": clean_chars,
            "context_compression_ratio": _compression_ratio(html_chars, clean_chars),
        },
        "results": [report.model_dump() for report in reports],
    }


def _format_leadership(company: CompanyIntel | None) -> str:
    """Flatten leadership members into a single human-readable CSV cell."""
    if company is None:
        return ""
    parts = []
    for member in company.leadership:
        linkedin = f" <{member.linkedin_url}>" if member.linkedin_url else ""
        parts.append(f"{member.name} ({member.role}){linkedin}")
    return "; ".join(parts)


def report_to_csv_row(report: DomainReport) -> dict[str, object]:
    """Flatten one DomainReport into a single CSV row."""
    company = report.company
    return {
        "domain": report.domain,
        "status": report.status,
        "company_name": company.company_name if company else "",
        "company_overview": company.company_overview if company else "",
        "target_audience": company.target_audience if company else "",
        "contact_emails": "; ".join(company.contact_emails) if company else "",
        "leadership": _format_leadership(company),
        "confidence_score": company.confidence_score if company else "",
        "pages_crawled": len(report.pages),
        "tokens_used": report.tokens_used,
        "estimated_cost_usd": report.estimated_cost_usd,
        "duration_seconds": report.duration_seconds,
        "errors": " | ".join(report.errors),
    }


def write_csv(path: Path, reports: list[DomainReport]) -> None:
    """Write flattened per-domain rows to a CSV file."""
    rows = [report_to_csv_row(report) for report in reports]
    if not rows:
        return
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def _run_agent(settings: Settings, domains: list[str]) -> list[DomainReport] | None:
    """Run the agent synchronously; returns None when interrupted."""
    agent = LeadEnrichmentAgent(settings)
    try:
        return asyncio.run(agent.run(domains))
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return None


def _write_outputs(reports: list[DomainReport], settings: Settings, args: argparse.Namespace) -> dict:
    """Write JSON (and optional CSV) outputs and return the JSON payload."""
    payload = report_to_payload(reports, settings)
    Path(args.output).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    if args.csv_path:
        write_csv(Path(args.csv_path), reports)
    return payload


def _print_summary(reports: list[DomainReport], payload: dict, args: argparse.Namespace) -> None:
    """Print a concise per-domain summary and pipeline totals."""
    for report in reports:
        company = report.company
        label = company.company_name if company else "-"
        confidence = f"{company.confidence_score:.2f}" if company else "-"
        print(
            f"  {report.domain:20} {report.status:8} {label[:28]:28} "
            f"conf={confidence} pages={len(report.pages)} "
            f"tokens={report.tokens_used} cost=${report.estimated_cost_usd:.6f} "
            f"({report.duration_seconds}s)"
        )
    totals = payload["totals"]
    print(
        f"Done: {totals['ok']} ok, {totals['partial']} partial, {totals['failed']} failed | "
        f"{totals['tokens_used']} tokens | ${totals['estimated_cost_usd']:.6f} | "
        f"context compression: {totals['context_compression_ratio']:.2%} of raw HTML"
    )
    suffix = f" and {args.csv_path}" if args.csv_path else ""
    print(f"Output written to {args.output}{suffix}")


def main(argv: list[str] | None = None) -> int:
    """CLI entry point: parse arguments, run the agent and write output files."""
    load_dotenv()
    args = parse_args(argv if argv is not None else sys.argv[1:])
    domains = load_domains_from_args(args)
    if not domains:
        print("error: provide at least one domain (or --domains-file)", file=sys.stderr)
        return 2
    try:
        settings = Settings.load(
            provider=args.provider,
            model=args.model,
            max_pages=args.max_pages,
            enable_search=False if args.no_search else None,
        )
    except ValueError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    if not args.quiet:
        print(
            f"Lead Enrichment Agent | provider={settings.provider} "
            f"model={settings.model} | domains={len(domains)}"
        )
    reports = _run_agent(settings, domains)
    if reports is None:
        return 130
    payload = _write_outputs(reports, settings, args)
    if not args.quiet:
        _print_summary(reports, payload, args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
