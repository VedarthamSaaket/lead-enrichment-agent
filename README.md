# Lead Enrichment Agent

An autonomous Python agent that takes company domains as input, crawls their public web
presence with headless Chromium (Playwright), converts the rendered DOM into compact markdown,
and extracts structured company intelligence with an LLM using strict JSON-Schema structured
outputs.

Built as the take-home assignment for the **SoftwareBrio AI Engineer Intern** role.
The sample run in this repo (`output.json` / `output.csv`) was generated against
`postman.com`, `supabase.com`, and `vapi.ai`.

---

## Feature highlights

| Requirement | Implementation |
|---|---|
| **Automated browsing** | Playwright headless Chromium (`PageFetcher`), realistic UA + stealth init script, waits for `networkidle`, settles and scrolls to trigger lazy content. |
| **Subpage discovery** | Dynamic BFS: `rank_subpages()` scores same-site links on keyword path segments / short anchors; every fetched page can add new candidates to the priority pool (capped by `MAX_PAGES`, default 5). |
| **Token optimization** | `trafilatura` markdown extraction + BeautifulSoup fallback; strips scripts, styles, SVGs, nav/header/footer; removes repeated boilerplate lines; per-page (8k chars) and total (24k chars) budgets. **0.58%** of raw HTML reaches the LLM in the sample run. |
| **Structured LLM output** | Pydantic v2 `CompanyIntel`; strict `json_schema` `response_format`; automatic downgrade to `json_object` → plain JSON + schema hint when a provider rejects strict mode; one validation-repair retry. |
| **Resilience** | Per-page and per-domain failure isolation; retries with exponential backoff; request timeouts; anti-bot/blocked detection; HTTP fallback when Playwright fails or returns thin/blocked content; 404/403 tolerable. The run never crashes on a failing site. |
| **Bonus — search integration** | `search_linkedin` tool: Tavily or SerpAPI when API keys are set, otherwise a headless-browser Google search (types query into google.com, resolves Google redirect links to final URLs). Conservative name + company matching. |
| **Bonus — agentic loop** | Custom multi-step tool-calling loop (`PlannerLoop`): LLM planner chooses `search_linkedin` / `crawl_url` / `finish` from detected gaps, with deterministic fallback, action caps, candidate pruning, and evidence-gated re-extraction. |
| **Bonus — cost tracking** | Per-call token usage from the API response, price table per model, per-domain and totals in `output.json`, printed in the CLI summary. |
| **Bonus — web console** | Local dependency-free UI (`lead-enrichment-web`): domain input, live trace streaming via the agent's `on_step` listener, result cards, JSON/CSV downloads; sample `output.json` preloaded. |

---

## Architecture

```
domains (CLI args / --domains-file)
        │
        ▼
   Crawler ──► PageFetcher ──► Playwright Chromium
        │                └──► HTTP fallback (httpx)
        │   BFS pool: rank same-site links → fetch best → discover more
        ▼
 extractor / fetcher  →  clean markdown + emails + LinkedIn hints
        │  (char budgets, boilerplate de-dupe, ~0.6% of raw HTML)
        ▼
 LLMClient.extract  →  strict json_schema → Pydantic
        │  (repair retry, json_object/plain downgrade, backoff retries)
        ▼
 PlannerLoop  →  gaps → tool call → search_linkedin | crawl_url | finish
        │  (max 4 steps, max 1 extra crawl, re-extraction gate)
        ▼
 finalize  →  merge/dedupe emails, normalize text, validate LinkedIn, clamp score
        ▼
 DomainReport[]  →  output.json + output.csv  +  CLI summary
```

### Project structure

| Path | Role | Lines |
|---|---|---|
| `src/lead_enrichment/cli.py` | CLI arguments, JSON/CSV outputs, summary printing | 215 |
| `src/lead_enrichment/agent.py` | Per-domain pipeline: crawl → extract → agent loop → finalize → report | 252 |
| `src/lead_enrichment/planner.py` | Gap detection + bounded tool-calling loop (`search_linkedin`, `crawl_url`, `finish`) | 303 |
| `src/lead_enrichment/crawler.py` | Crawl strategy: homepage, dynamic subpage pool, visited tracking | 159 |
| `src/lead_enrichment/fetcher.py` | Single-page fetching: Chromium snapshot, HTTP fallback, blocked detection, signals | 318 |
| `src/lead_enrichment/extractor.py` | HTML → markdown, email/LinkedIn extraction, subpage ranking | 366 |
| `src/lead_enrichment/llm.py` | OpenAI-compatible client, strict schema conversion, repair, tool calls, costs | 340 |
| `src/lead_enrichment/search.py` | Search backends: Tavily / SerpAPI / headless-browser Google | 258 |
| `src/lead_enrichment/signals.py` | Email de-dupe/merge and LinkedIn URL validation | 36 |
| `src/lead_enrichment/prompts.py` | Extraction and planner prompt templates | 124 |
| `src/lead_enrichment/models.py` | Pydantic schemas (`CompanyIntel`, `DomainReport`, …) | 70 |
| `src/lead_enrichment/config.py` | Env/CLI settings, provider defaults | 115 |
| `src/lead_enrichment/web.py` | Local stdlib web console: job API, live trace polling, JSON/CSV downloads | 414 |
| `src/lead_enrichment/webui/` | Frontend assets: `index.html`, `styles.css`, `app.js` (vanilla JS, no build step) | 1,642 |
| `tests/` (9 files) | 96 unit / resilience / integration / web tests | 2,307 |
| `scripts/quality_audit.py` | Per-function, per-file and project quality scoring (100-point rubric) | 325 |
| `output.json` / `output.csv` | Sample output for the 3 target domains | — |
| `reports/quality_audit.md` | Latest function/file/project quality report | — |
| `QA_REPORT.md` | QA testing, QC measures, decision log, scoring iterations | — |

---

## Quick start

Prerequisites: **Python 3.10+** and network access (first run downloads Chromium).

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"          # or: pip install -r requirements.txt
playwright install chromium

cp .env.example .env             # then add your LLM API key
```

### Environment variables (`.env`)

| Variable | Required | Purpose |
|---|---|---|
| `LLM_PROVIDER` | no | `groq` (default), `openai`, `together`, `ollama`, or any custom name |
| `LLM_MODEL` | no | Overrides the provider default model |
| `GROQ_API_KEY` | with `groq` | Groq API key (default model: `openai/gpt-oss-120b`) |
| `OPENAI_API_KEY` / `TOGETHER_API_KEY` | with that provider | Provider API keys |
| `LLM_API_KEY` / `LLM_BASE_URL` | for custom/override | Generic OpenAI-compatible credentials (also for Ollama: no key needed) |
| `MAX_PAGES` | no | Max pages per domain incl. homepage (default `5`) |
| `PAGE_TIMEOUT_MS` | no | Per-page navigation timeout (default `25000`) |
| `ENABLE_SEARCH` | no | `true`/`false` to toggle LinkedIn web search (default `true`) |
| `TAVILY_API_KEY` / `SERPAPI_API_KEY` | no | Use a paid search API; otherwise headless-browser Google is used |

`ollama` needs no API key (`LLM_PROVIDER=ollama LLM_MODEL=llama3.1`).

### Run

```bash
python -m lead_enrichment postman.com supabase.com vapi.ai \
    --output output.json --csv output.csv

# or, after editable install, the console script:
lead-enrichment postman.com supabase.com vapi.ai --output output.json --csv output.csv

# domains from a file (one per line, # comments allowed):
lead-enrichment --domains-file domains.txt --no-search --quiet --max-pages 3
```

| Flag | Meaning |
|---|---|
| `--provider`, `--model` | Override `LLM_PROVIDER` / `LLM_MODEL` |
| `--max-pages N` | Max pages per domain (including homepage) |
| `--no-search` | Disable the `search_linkedin` tool |
| `--output`, `--csv` | Output paths (default `output.json`; CSV optional) |
| `--domains-file` | Newline-separated domain list |
| `--quiet` | Suppress progress output |

### Web console

```bash
lead-enrichment-web --port 8000 --open    # or: python -m lead_enrichment.web --port 8000
```

A dependency-free local console (Python stdlib `ThreadingHTTPServer` + vanilla JS) for the same
pipeline: enter domains, pick max pages / LinkedIn search, watch the agent trace stream live
(forwarded step-by-step through the agent's optional `on_step` listener), then inspect and
download JSON + CSV results. `output.json` is preloaded as sample output. Text selection,
copy/paste, drag and the context menu are disabled across the page.
API: `GET /api/meta`, `GET /api/sample`, `POST /api/jobs`, `GET /api/jobs/<id>` (+ `/json`, `/csv`).

---

## Sample output (final run, 2026-12-28)

Provider `groq`, model `openai/gpt-oss-120b`; outputs: **`output.json`**, **`output.csv`**.

| Domain | Status | Confidence | Pages | Tokens | Est. cost | Time |
|---|---|---|---|---|---|---|
| postman.com | ok | 0.93 | 5 | 7,310 | $0.001599 | 69.6 s |
| supabase.com | ok | 0.85 | 5 | 6,281 | $0.001484 | 41.9 s |
| vapi.ai | ok | 0.70 | 6 | 6,869 | $0.001570 | 37.3 s |
| **Total** | **3 ok** | — | **16** | **20,460** | **$0.004653** | — |

**Token efficiency:** 11,485,671 raw HTML chars crawled → 66,055 clean chars extracted →
**0.58%** context compression ratio before the LLM (plus the events/traces shown in `steps`).

What was extracted in this run:

- **Postman** — API platform for building/testing/managing APIs; ICP: developers & engineering
  teams building APIs; emails `help@postman.com`, `info@postman.com`, `info-jp@postman.com`;
  3 co-founders (Abhinav Asthana, Ankit Sobti, Abhijit Kane) **all with LinkedIn URLs found by
  the agent's search tool**.
- **Supabase** — open-source Postgres backend platform (auth, realtime, storage, edge functions);
  ICP: developers & product teams building web/mobile/AI apps; 5 public emails; leadership
  (Jakob Steinn, Tracy Lane) with LinkedIn URLs found by search.
- **Vapi** — voice-AI agent platform (telephony, orchestration, guardrails); ICP: enterprise
  development teams building voice AI; no public email found (confidence lowered to 0.70);
  leader Jason Mitura + LinkedIn URL (search); agent also crawled one extra customers page,
  then decided **not** to re-extract because it added no new evidence (token saving).

JSON shape (`output.json`):

```json
{
  "generated_at": "…",
  "provider": "groq",
  "model": "openai/gpt-oss-120b",
  "totals": { "domains": 3, "ok": 3, "tokens_used": 20460, "estimated_cost_usd": 0.004653,
              "html_chars_crawled": 11485671, "clean_chars_extracted": 66055,
              "context_compression_ratio": 0.0058 },
  "results": [
    {
      "domain": "postman.com", "status": "ok",
      "company": {
        "company_name": "Postman",
        "company_overview": "…two sentences…",
        "target_audience": "…ICP…",
        "contact_emails": ["help@postman.com", "…"],
        "leadership": [{"name": "Abhinav Asthana", "role": "CEO and Co-founder",
                        "linkedin_url": "https://www.linkedin.com/in/abhinavasthana"}],
        "confidence_score": 0.93,
        "confidence_reason": "…"
      },
      "pages": [{"url": "…", "status_code": 200, "html_chars": 1340050, "clean_chars": 3713}],
      "errors": [], "warnings": [],
      "steps": ["headless chromium: crawl starting at …", "agent planner -> search_linkedin(…)",
                "tool search_linkedin(Abhinav Asthana) -> https://…"],
      "tokens_used": 7310, "estimated_cost_usd": 0.001599, "duration_seconds": 69.59
    }
  ]
}
```

`output.csv` columns: `domain, status, company_name, company_overview, target_audience,
contact_emails, leadership, confidence_score, pages_crawled, tokens_used, estimated_cost_usd,
duration_seconds, errors`.

---

## How it works

1. **Crawl (`crawler.py` + `fetcher.py`)** — load homepage in Chromium, snapshot the rendered DOM
   and anchors, rank same-site links (`about`, `team`, `company`, `contact`, `pricing`, …), fetch
   the top candidates, re-rank after each page (BFS), until `MAX_PAGES` or the 90 s domain budget.
   Blocked pages (401/403/429/503 or captcha markers) are flagged; 404/410 pages are reported as
   errors; every page is retried once and gets an HTTP fallback if the browser fetch is thin.
2. **Clean (`extractor.py`)** — `trafilatura` markdown (fallback: BeautifulSoup text), drop
   images/repeated lines, cap chars per page and overall. Regex-extract emails and LinkedIn
   `/in/` URLs from text **and** links; pass these as deterministic hints to the LLM.
3. **Extract (`llm.py` + `models.py`)** — strict JSON schema built from Pydantic (`additionalProperties: false`,
   all fields required); Pydantic validation; repair prompt on invalid JSON; provider
   downgrade if `json_schema` is rejected; exponential backoff with `Retry-After` support.
4. **Plan (`planner.py`)** — if gaps exist (leaders without LinkedIn URLs, no public emails,
   no leadership, confidence < 0.65), the LLM planner picks one tool: `search_linkedin`,
   `crawl_url`, or `finish`. Deterministic fallback covers planner failures. Caps: 4 steps,
   1 extra crawl, 5 LinkedIn lookups, same-domain crawling only, no repeats.
5. **Finalize (`agent.py`)** — merge deterministic + LLM emails (LLM emails kept only on the
   company's domain), normalize unicode punctuation, de-duplicate leadership, validate LinkedIn
   URLs, clamp confidence to 0–1, compute status (`ok` / `partial` / `failed`) and build the report.

---

## Reliability & error handling

| Failure | Behaviour |
|---|---|
| 404/410 page | Recorded in `warnings`, crawl continues |
| 403/429/503 or captcha interstitial | Marked `blocked`; crawl continues; report becomes `partial` if the homepage failed |
| Playwright missing / Chromium launch fails | `PageFetcher` degrades to `httpx` HTTP fetch |
| Browser fetch thin/blocked | One HTTP fallback attempt; recovery logged as a `warnings` note (not an error → status stays `ok`) |
| Page timeout / navigation error | Retried once with 1 s delay; logged; crawl continues |
| Domain unreachable | Homepage error captured → `status: failed`; next domain still runs |
| LLM rate limit / 5xx / timeout | Up to 3 retries with exponential backoff (honours `Retry-After`) |
| LLM returns invalid JSON | One repair round-trip; still invalid → error recorded, domain `partial`, run continues |
| Provider rejects `json_schema` | Downgrades to `json_object`, then plain JSON + schema hint |
| Planner LLM fails | Deterministic fallback action; domain still completes |
| Planner proposes off-domain / visited URL | Refused/skipped and logged; crawl action capped |
| Search blocked/empty | Returns `[]`, logged in `steps`, never raises |
| Any unexpected exception per domain | Caught in `_enrich_isolated` → `failed` report; remaining domains continue |

---

## Testing & quality

```bash
pytest -q --cov=lead_enrichment --cov-report=json:reports/coverage.json --cov-report=term
ruff check src tests scripts
vulture src/lead_enrichment --min-confidence 80
python scripts/quality_audit.py
```

Latest results:

- **96 tests passing** (unit, resilience, local HTTP server integration, LLM/search fakes, web console).
- **96.1% line coverage** across `src/lead_enrichment`.
- **0 ruff lint findings**, **0 vulture dead-code findings**.
- **Project quality score 91.4/100** (160 functions avg 94.7; 14 files avg 90.4).
  Details: [`reports/quality_audit.md`](reports/quality_audit.md) · full QA/QC narrative:
  [`QA_REPORT.md`](QA_REPORT.md).

---

## Submission deliverables

- [x] GitHub-ready modular repo with `pyproject.toml`, `requirements.txt`, `.env.example`, README
- [x] Sample `output.json` and `output.csv` for the 3 target domains
- [x] Dedicated QA/QC report (`QA_REPORT.md`) + quality audit (`reports/quality_audit.{md,json}`)
- [x] Local web console (`lead-enrichment-web`) with live agent trace, results cards, JSON/CSV downloads
- [x] Answer to the Project Delivery / TPM question (below)

### Screening question — explicit confirmation

> "Are you 100% comfortable spending roughly 50% of your time on technical project
> coordination—specifically testing code/deliverables submitted by other stakeholders, tracking
> deadlines/boards, and writing documentation alongside your AI engineering work? (Yes / No)"

**Yes — I am 100% comfortable spending roughly 50% of my time on technical project
coordination, including testing deliverables from other stakeholders, tracking deadlines and
boards, and writing documentation, alongside my AI engineering work.**
This submission itself demonstrates that workflow: a test matrix, a decision log, a quality
scoring rubric and a QA/QC report are included in `QA_REPORT.md`.

Submission email: `support@softwarebrio.com`, subject `[AI Intern Submission] - <Your Full Name>`,
including your LinkedIn profile URL and the answer above.

---

## Limitations & notes

- Only public marketing pages are crawled (same-domain, bounded); `robots.txt` is not actively
  enforced — a good next step for stricter compliance.
- LinkedIn lookup uses a conservative name+company heuristic; Google can throttle logged-out
  browser searches (`/sorry/` is detected and treated as no result). Paid APIs (Tavily/SerpAPI)
  are preferred when keys are configured.
- Shallow information on some sites (e.g. no public email for Vapi) lowers the confidence score.
- Confidence values vary slightly across LLM runs (0.78 vs 0.70 for Vapi in two runs).
- No CAPTCHA solving/bypass — bot blocks are detected, logged, and handled gracefully.
