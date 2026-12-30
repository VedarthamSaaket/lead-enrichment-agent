"""Zero-dependency local web UI for the lead-enrichment agent."""

from __future__ import annotations

import argparse
import asyncio
import csv
import io
import json
import os
import re
import threading
import time
import uuid
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv

from .agent import LeadEnrichmentAgent
from .cli import report_to_csv_row, report_to_payload
from .config import DEFAULT_PROVIDERS, Settings
from .models import DomainReport

WEBUI_DIR = Path(__file__).resolve().parent / "webui"
REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_JSON = REPO_ROOT / "output.json"
SAMPLE_CSV = REPO_ROOT / "output.csv"
MAX_DOMAINS = 5
MAX_BODY_BYTES = 64 * 1024
DOMAIN_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")

STATIC_ROUTES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/static/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
}

Runner = Callable[[list[str], Settings, Callable[[str], None]], list[DomainReport]]


def parse_domains(raw: str | list[str]) -> list[str]:
    """Normalize free-form domain input (newlines, commas, spaces) and de-duplicate."""
    tokens = raw if isinstance(raw, list) else raw.replace(",", " ").split()
    domains: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        text = str(token).strip().lower()
        if not text:
            continue
        if "://" in text:
            text = urlparse(text).hostname or ""
        text = text.split("/")[0].strip(".")
        if text.startswith("www."):
            text = text[4:]
        if not DOMAIN_RE.match(text):
            raise ValueError(f"invalid domain: {token!r}")
        if text not in seen:
            seen.add(text)
            domains.append(text)
    if not domains:
        raise ValueError("provide at least one company domain")
    if len(domains) > MAX_DOMAINS:
        raise ValueError(f"at most {MAX_DOMAINS} domains per run")
    return domains


def run_agent_job(
    domains: list[str], settings: Settings, on_step: Callable[[str], None]
) -> list[DomainReport]:
    """Run the enrichment pipeline synchronously, forwarding live trace steps."""
    agent = LeadEnrichmentAgent(settings, on_step=on_step)
    return asyncio.run(agent.run(domains))


def reports_to_csv(reports: list[DomainReport]) -> str:
    """Flatten domain reports into CSV text using the CLI's row schema."""
    if not reports:
        return ""
    rows = [report_to_csv_row(report) for report in reports]
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(rows[0].keys()))
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()


@dataclass
class Job:
    """In-memory state for one enrichment run, mutated by its worker thread."""

    id: str
    domains: list[str]
    max_pages: int
    enable_search: bool
    created: float = field(default_factory=time.monotonic)
    started: float | None = None
    finished: float | None = None
    status: str = "queued"
    events: list[dict[str, object]] = field(default_factory=list)
    payload: dict | None = None
    reports: list[DomainReport] = field(default_factory=list)
    error: str | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)

    def emit(self, step: str) -> None:
        """Record one trace step with its elapsed time since the run started."""
        with self.lock:
            elapsed = time.monotonic() - (self.started or self.created)
            self.events.append({"step": step, "t": round(elapsed, 2)})

    def snapshot(self) -> dict[str, object]:
        """Return a JSON-serializable view of the job for API polling."""
        with self.lock:
            elapsed = (
                0.0
                if self.started is None
                else (self.finished or time.monotonic()) - self.started
            )
            return {
                "id": self.id,
                "status": self.status,
                "domains": list(self.domains),
                "max_pages": self.max_pages,
                "enable_search": self.enable_search,
                "elapsed_seconds": round(elapsed, 1),
                "events": list(self.events),
                "payload": self.payload,
                "error": self.error,
            }


class JobManager:
    """Creates jobs, runs them on background threads and stores their results."""

    def __init__(self, runner: Runner | None = None) -> None:
        """Store the runner and the in-memory job registry."""
        self._runner = runner or run_agent_job
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def submit(self, domains: list[str], max_pages: int, enable_search: bool) -> Job:
        """Create a job and start its worker thread."""
        job = Job(
            id=uuid.uuid4().hex,
            domains=domains,
            max_pages=max_pages,
            enable_search=enable_search,
        )
        with self._lock:
            self._jobs[job.id] = job
        thread = threading.Thread(target=self._execute, args=(job,), daemon=True)
        thread.start()
        return job

    def get(self, job_id: str) -> Job | None:
        """Return a job by id, or None when unknown."""
        with self._lock:
            return self._jobs.get(job_id)

    def _execute(self, job: Job) -> None:
        """Run one job's pipeline on its worker thread and store the result or error."""
        job.started = time.monotonic()
        job.status = "running"
        try:
            settings = Settings.load(max_pages=job.max_pages, enable_search=job.enable_search)
            job.emit(
                f"run started: {len(job.domains)} domain(s) | provider={settings.provider} "
                f"model={settings.model} | max_pages={settings.max_pages}"
            )
            reports = self._runner(job.domains, settings, job.emit)
            payload = report_to_payload(reports, settings)
            with job.lock:
                job.reports = reports
                job.payload = payload
                job.status = "completed"
        except Exception as exc:
            with job.lock:
                job.error = f"{type(exc).__name__}: {exc}"
                job.status = "failed"
        finally:
            job.finished = time.monotonic()


def read_meta() -> dict[str, object]:
    """Return UI metadata: resolved provider/model plus available sample output."""
    settings: Settings | None = None
    error: str | None = None
    try:
        settings = Settings.load()
    except ValueError as exc:
        error = str(exc)
    if settings is not None:
        provider, model = settings.provider, settings.model
        max_pages, enable_search = settings.max_pages, settings.enable_search
    else:
        name = (os.getenv("LLM_PROVIDER") or "groq").strip().lower()
        defaults = DEFAULT_PROVIDERS.get(name, {})
        provider = name
        model = os.getenv("LLM_MODEL") or defaults.get("model", "")
        try:
            max_pages = int(os.getenv("MAX_PAGES", "5") or 5)
        except ValueError:
            max_pages = 5
        enable_search = True
    return {
        "provider": provider,
        "model": model,
        "configured": settings is not None,
        "config_error": error,
        "max_pages": max_pages,
        "enable_search": enable_search,
        "sample_available": SAMPLE_JSON.exists(),
        "sample_csv_available": SAMPLE_CSV.exists(),
    }


class WebHandler(BaseHTTPRequestHandler):
    """HTTP routes for the UI assets, job API and sample/output downloads."""

    manager: JobManager
    server_version = "LeadEnrichmentWeb/0.1"

    def log_message(self, format: str, *args: object) -> None:
        """Keep server logs to a one-line request log."""
        print(f"[web] {self.address_string()} - {format % args}", flush=True)

    def do_GET(self) -> None:
        """Serve UI files, metadata, sample output and job status/downloads."""
        path = urlparse(self.path).path
        if path in STATIC_ROUTES:
            self._serve_static(*STATIC_ROUTES[path])
            return
        if path == "/api/meta":
            self._send_json(read_meta())
            return
        if path == "/api/sample":
            self._serve_sample_json()
            return
        if path == "/api/sample/csv":
            self._serve_sample_csv()
            return
        if path.startswith("/api/jobs/"):
            self._serve_job(path)
            return
        self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        """Start a new enrichment job from a JSON body."""
        path = urlparse(self.path).path
        if path != "/api/jobs":
            self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)
            return
        body = self._read_json_body()
        if body is None:
            return
        try:
            domains = parse_domains(body.get("domains", ""))
            max_pages = int(body.get("max_pages", 2))
            enable_search = bool(body.get("enable_search", False))
        except (TypeError, ValueError) as exc:
            self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        if not 1 <= max_pages <= 6:
            self._send_json({"error": "max_pages must be between 1 and 6"}, HTTPStatus.BAD_REQUEST)
            return
        job = self.manager.submit(domains, max_pages, enable_search)
        self._send_json(job.snapshot(), HTTPStatus.ACCEPTED)

    def _serve_job(self, path: str) -> None:
        """Serve a job snapshot or its JSON/CSV download for /api/jobs/<id> paths."""
        parts = [part for part in path.strip("/").split("/") if part]
        job_id = parts[2] if len(parts) >= 3 else ""
        job = self.manager.get(job_id)
        if job is None:
            self._send_json({"error": "job not found"}, HTTPStatus.NOT_FOUND)
            return
        if len(parts) == 3:
            self._send_json(job.snapshot())
            return
        if len(parts) == 4 and parts[3] == "json":
            with job.lock:
                payload = job.payload
            if payload is None:
                self._send_json({"error": "job has no result yet"}, HTTPStatus.CONFLICT)
                return
            self._send_bytes(
                json.dumps(payload, indent=2).encode("utf-8"),
                "application/json",
                f"lead-enrichment-{job_id[:8]}.json",
                download=True,
            )
            return
        if len(parts) == 4 and parts[3] == "csv":
            with job.lock:
                reports = list(job.reports)
            if not reports:
                self._send_json({"error": "job has no CSV result yet"}, HTTPStatus.CONFLICT)
                return
            self._send_bytes(
                reports_to_csv(reports).encode("utf-8"),
                "text/csv; charset=utf-8",
                f"lead-enrichment-{job_id[:8]}.csv",
                download=True,
            )
            return
        self._send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)

    def _serve_static(self, filename: str, content_type: str) -> None:
        target = WEBUI_DIR / filename
        if not target.is_file():
            self._send_json({"error": f"missing asset: {filename}"}, HTTPStatus.NOT_FOUND)
            return
        self._send_bytes(target.read_bytes(), content_type)

    def _serve_sample_json(self) -> None:
        if not SAMPLE_JSON.is_file():
            self._send_json({"error": "sample output.json not found"}, HTTPStatus.NOT_FOUND)
            return
        self._send_bytes(SAMPLE_JSON.read_bytes(), "application/json")

    def _serve_sample_csv(self) -> None:
        if not SAMPLE_CSV.is_file():
            self._send_json({"error": "sample output.csv not found"}, HTTPStatus.NOT_FOUND)
            return
        self._send_bytes(
            SAMPLE_CSV.read_bytes(), "text/csv; charset=utf-8", "output.csv", download=True
        )

    def _read_json_body(self) -> dict | None:
        """Read and decode a bounded JSON object body, or send an error response."""
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY_BYTES:
            self._send_json({"error": "invalid request body size"}, HTTPStatus.BAD_REQUEST)
            return None
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json({"error": "body must be valid JSON"}, HTTPStatus.BAD_REQUEST)
            return None
        if not isinstance(body, dict):
            self._send_json({"error": "body must be a JSON object"}, HTTPStatus.BAD_REQUEST)
            return None
        return body

    def _send_json(self, payload: object, status: int = HTTPStatus.OK) -> None:
        """Serialize a JSON payload and send it with the given status code."""
        self._send_bytes(json.dumps(payload).encode("utf-8"), "application/json", status=status)

    def _send_bytes(
        self,
        body: bytes,
        content_type: str,
        filename: str | None = None,
        status: int = HTTPStatus.OK,
        download: bool = False,
    ) -> None:
        """Send bytes with content type, optional filename/disposition and status."""
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if filename is not None:
            disposition = "attachment" if download else "inline"
            self.send_header("Content-Disposition", f'{disposition}; filename="{filename}"')
        self.end_headers()
        self.wfile.write(body)


def make_server(
    host: str = "127.0.0.1", port: int = 8000, manager: JobManager | None = None
) -> ThreadingHTTPServer:
    """Bind a threaded HTTP server wired to a job manager."""
    bound_handler = type("BoundWebHandler", (WebHandler,), {"manager": manager or JobManager()})
    server = ThreadingHTTPServer((host, port), bound_handler)
    server.daemon_threads = True
    return server


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for the local web UI server."""
    parser = argparse.ArgumentParser(
        prog="lead-enrichment-web",
        description="Serve the local Lead Enrichment Agent web console.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default 127.0.0.1).")
    parser.add_argument("--port", type=int, default=8000, help="Bind port (default 8000).")
    parser.add_argument("--open", action="store_true", help="Open the UI in the browser on start.")
    args = parser.parse_args(argv)
    load_dotenv()
    server = make_server(args.host, args.port)
    url = f"http://{args.host}:{server.server_port}/"
    print(f"Lead Enrichment Agent web console: {url} (Ctrl+C to stop)", flush=True)
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopping", flush=True)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
