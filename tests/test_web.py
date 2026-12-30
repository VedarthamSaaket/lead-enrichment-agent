"""Tests for the local web console and its job manager."""

from __future__ import annotations

import csv
import io
import json
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from lead_enrichment import web
from lead_enrichment.config import Settings
from lead_enrichment.models import CompanyIntel, DomainReport, PageSummary, TeamMember
from lead_enrichment.planner import StepLog
from lead_enrichment.web import Job, JobManager, make_server, parse_domains, reports_to_csv


def _report(domain: str = "postman.com") -> DomainReport:
    return DomainReport(
        domain=domain,
        status="ok",
        company=CompanyIntel(
            company_name="Postman",
            company_overview="Postman is an API platform.",
            target_audience="Developers building APIs.",
            contact_emails=["help@postman.com"],
            leadership=[
                TeamMember(
                    name="Abhinav Asthana",
                    role="CEO",
                    linkedin_url="https://www.linkedin.com/in/abhinavasthana",
                )
            ],
            confidence_score=0.9,
            confidence_reason="Strong evidence on the site.",
        ),
        pages=[
            PageSummary(url=f"https://{domain}/", status_code=200, html_chars=1000, clean_chars=120)
        ],
        steps=["headless chromium: crawl starting", "homepage /: 200"],
        tokens_used=1234,
        estimated_cost_usd=0.000123,
        duration_seconds=12.5,
    )


def _wait_for(job: Job, timeout: float = 3.0) -> dict[str, Any]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        snapshot = job.snapshot()
        if snapshot["status"] in ("completed", "failed"):
            return snapshot
        time.sleep(0.02)
    raise AssertionError("job did not finish in time")


def _api_call(
    server: Any, path: str, method: str = "GET", body: object = None, raw: bytes | None = None
) -> tuple[int, dict[str, str], bytes]:
    url = f"http://127.0.0.1:{server.server_port}{path}"
    data = raw if raw is not None else (json.dumps(body).encode("utf-8") if body is not None else None)
    headers = {"Content-Type": "application/json"} if data is not None else {}
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers), error.read()


def _poll_api(server: Any, job_id: str, timeout: float = 3.0) -> dict[str, Any]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        status, _headers, body = _api_call(server, f"/api/jobs/{job_id}")
        assert status == 200
        snapshot = json.loads(body)
        if snapshot["status"] in ("completed", "failed"):
            return snapshot
        time.sleep(0.02)
    raise AssertionError("job did not finish in time")


def _start_server(manager: JobManager) -> tuple[Any, threading.Thread]:
    server = make_server("127.0.0.1", 0, manager)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _stop_server(server: Any, thread: threading.Thread) -> None:
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


@pytest.fixture
def live_server(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setattr(web.WebHandler, "log_message", lambda *args, **kwargs: None)

    def runner(domains: list[str], settings: Settings, on_step: Callable[[str], None]) -> list[DomainReport]:
        on_step("headless chromium: crawl starting at https://postman.com")
        on_step("homepage /: 200")
        return [_report(domain) for domain in domains]

    server, thread = _start_server(JobManager(runner=runner))
    yield server
    _stop_server(server, thread)


def test_parse_domains_normalizes_and_validates() -> None:
    raw = "postman.com, https://www.Supabase.com/pricing\npostman.com"
    assert parse_domains(raw) == ["postman.com", "supabase.com"]
    assert parse_domains(["Vapi.ai", "www.vapi.ai"]) == ["vapi.ai"]
    with pytest.raises(ValueError, match="at least one"):
        parse_domains("   ")
    with pytest.raises(ValueError, match="invalid domain"):
        parse_domains("notadomain")
    with pytest.raises(ValueError, match="at most"):
        parse_domains("a.com b.com c.com d.com e.com f.com")


def test_reports_to_csv_flattens_reports() -> None:
    text = reports_to_csv([_report()])
    rows = list(csv.DictReader(io.StringIO(text)))
    assert rows[0]["domain"] == "postman.com"
    assert rows[0]["company_name"] == "Postman"
    assert rows[0]["contact_emails"] == "help@postman.com"
    assert reports_to_csv([]) == ""


def test_step_log_forwards_appended_steps() -> None:
    seen: list[str] = []
    log = StepLog(seen.append, ["initial"])
    log.append("first")
    log.append("second")
    assert seen == ["first", "second"]
    assert list(log) == ["initial", "first", "second"]
    assert list(StepLog(None)) == []


def test_job_manager_runs_runner_and_records_events(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    monkeypatch.setenv("LLM_API_KEY", "test-key")

    def runner(domains: list[str], settings: Settings, on_step: Callable[[str], None]) -> list[DomainReport]:
        on_step("custom step")
        return [_report(domain) for domain in domains]

    manager = JobManager(runner=runner)
    job = manager.submit(["postman.com"], 2, False)
    snapshot = _wait_for(job)
    assert snapshot["status"] == "completed"
    assert snapshot["payload"]["totals"]["domains"] == 1
    assert snapshot["payload"]["provider"] == "groq"
    assert [event["step"] for event in snapshot["events"]][-1] == "custom step"
    assert job.reports[0].domain == "postman.com"
    assert manager.get("missing") is None


def test_job_manager_marks_failed_when_runner_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    monkeypatch.setenv("LLM_API_KEY", "test-key")

    def runner(domains: list[str], settings: Settings, on_step: Callable[[str], None]) -> list[DomainReport]:
        raise RuntimeError("boom")

    job = JobManager(runner=runner).submit(["postman.com"], 2, False)
    snapshot = _wait_for(job)
    assert snapshot["status"] == "failed"
    assert snapshot["error"] == "RuntimeError: boom"


def test_read_meta_reports_missing_config(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("LLM_API_KEY", "GROQ_API_KEY", "OPENAI_API_KEY", "TOGETHER_API_KEY", "LLM_MODEL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    meta = web.read_meta()
    assert meta["configured"] is False
    assert meta["provider"] == "groq"
    assert meta["model"] == "openai/gpt-oss-120b"
    assert "missing API key" in meta["config_error"]


def test_http_console_serves_assets_and_sample(live_server: Any) -> None:
    status, headers, body = _api_call(live_server, "/")
    assert status == 200
    assert headers["Content-Type"].startswith("text/html")
    assert b"Lead Enrichment Agent" in body

    for asset in ("/static/styles.css", "/static/app.js"):
        status, _headers, asset_body = _api_call(live_server, asset)
        assert status == 200
        assert len(asset_body) > 100

    status, _headers, body = _api_call(live_server, "/api/meta")
    meta = json.loads(body)
    assert status == 200
    assert meta["configured"] is True
    assert meta["provider"] == "groq"
    assert meta["sample_available"] is True

    status, _headers, body = _api_call(live_server, "/api/sample")
    assert status == 200
    assert json.loads(body)["results"]

    status, headers, body = _api_call(live_server, "/api/sample/csv")
    assert status == 200
    assert headers["Content-Type"].startswith("text/csv")
    assert b"domain,status" in body

    status, _headers, _body = _api_call(live_server, "/api/unknown")
    assert status == 404


def test_web_assets_disable_clipboard(live_server: Any) -> None:
    status, _headers, script = _api_call(live_server, "/static/app.js")
    assert status == 200
    for token in (b"copy", b"paste", b"cut", b"contextmenu", b"selectstart", b"disableClipboard"):
        assert token in script
    status, _headers, styles = _api_call(live_server, "/static/styles.css")
    assert status == 200
    assert b"user-select: none" in styles


def test_http_job_lifecycle_and_downloads(live_server: Any) -> None:
    payload = {"domains": "postman.com, https://www.supabase.com/pricing", "max_pages": 2}
    status, _headers, body = _api_call(live_server, "/api/jobs", "POST", payload)
    assert status == 202
    created = json.loads(body)
    assert created["domains"] == ["postman.com", "supabase.com"]
    job_id = created["id"]

    snapshot = _poll_api(live_server, job_id)
    assert snapshot["status"] == "completed"
    assert snapshot["payload"]["totals"]["domains"] == 2
    assert snapshot["events"][0]["step"].startswith("run started:")

    status, headers, body = _api_call(live_server, f"/api/jobs/{job_id}/json")
    assert status == 200
    assert headers["Content-Disposition"].startswith("attachment")
    downloaded = json.loads(body)
    assert downloaded["totals"]["domains"] == 2

    status, headers, body = _api_call(live_server, f"/api/jobs/{job_id}/csv")
    assert status == 200
    assert headers["Content-Type"].startswith("text/csv")
    rows = list(csv.DictReader(io.StringIO(body.decode("utf-8"))))
    assert [row["domain"] for row in rows] == ["postman.com", "supabase.com"]


def test_http_job_validation_and_missing_routes(live_server: Any) -> None:
    status, _headers, body = _api_call(live_server, "/api/jobs", "POST", {"domains": "notadomain"})
    assert status == 400
    assert "invalid domain" in json.loads(body)["error"]

    status, _headers, body = _api_call(
        live_server, "/api/jobs", "POST", {"domains": "postman.com", "max_pages": 99}
    )
    assert status == 400
    assert "between 1 and 6" in json.loads(body)["error"]

    status, _headers, _body = _api_call(
        live_server, "/api/jobs", "POST", {"domains": "postman.com", "max_pages": "nope"}
    )
    assert status == 400

    status, _headers, body = _api_call(live_server, "/api/jobs", "POST", raw=b"{not json")
    assert status == 400
    assert "valid JSON" in json.loads(body)["error"]

    status, _headers, body = _api_call(live_server, "/api/jobs", "POST", raw=b"[]")
    assert status == 400
    assert "JSON object" in json.loads(body)["error"]

    status, _headers, _body = _api_call(live_server, "/api/jobs", "POST", raw=b"")
    assert status == 400

    status, _headers, _body = _api_call(live_server, "/api/jobs/deadbeef")
    assert status == 404

    status, _headers, _body = _api_call(live_server, "/api/jobs/deadbeef/json")
    assert status == 404

    status, _headers, _body = _api_call(live_server, "/api/other", "POST", {"domains": "postman.com"})
    assert status == 404


def test_http_job_conflicts_before_result_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()

    def runner(domains: list[str], settings: Settings, on_step: Callable[[str], None]) -> list[DomainReport]:
        release.wait(timeout=2)
        return [_report(domains[0])]

    monkeypatch.setenv("LLM_PROVIDER", "groq")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setattr(web.WebHandler, "log_message", lambda *args, **kwargs: None)
    server, thread = _start_server(JobManager(runner=runner))
    try:
        status, _headers, body = _api_call(
            server, "/api/jobs", "POST", {"domains": "postman.com", "max_pages": 2}
        )
        assert status == 202
        job_id = json.loads(body)["id"]

        status, _headers, _body = _api_call(server, f"/api/jobs/{job_id}/json")
        assert status == 409
        status, _headers, _body = _api_call(server, f"/api/jobs/{job_id}/csv")
        assert status == 409

        release.set()
        snapshot = _poll_api(server, job_id)
        assert snapshot["status"] == "completed"
    finally:
        release.set()
        _stop_server(server, thread)


def test_sample_endpoints_return_404_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(web, "SAMPLE_JSON", Path("/nonexistent-output.json"))
    monkeypatch.setattr(web, "SAMPLE_CSV", Path("/nonexistent-output.csv"))
    monkeypatch.setattr(web.WebHandler, "log_message", lambda *args, **kwargs: None)
    server, thread = _start_server(JobManager(runner=lambda *_: []))
    try:
        status, _headers, body = _api_call(server, "/api/sample")
        assert status == 404
        assert "sample output.json" in json.loads(body)["error"]
        status, _headers, body = _api_call(server, "/api/sample/csv")
        assert status == 404
        assert "sample output.csv" in json.loads(body)["error"]
    finally:
        _stop_server(server, thread)
