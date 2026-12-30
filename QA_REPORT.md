# QA / QC Report — Lead Enrichment Agent

**Project:** Autonomous Lead Enrichment Agent (SoftwareBrio AI Engineer Intern take-home)
**Report date:** 2026-12-28
**Environment:** macOS (arm64), Python 3.12.14 venv, Playwright Chromium 161.0.8219.4,
Groq `openai/gpt-oss-120b`, headless
**Scope:** QA testing evidence, QC controls, decision log, defect log, quality scoring iterations,
residual risks. This report is written to mirror the internship's 50% technical project
coordination / QA / delivery expectation.

---

## 1. Executive summary

| Metric | Final result |
|---|---|
| Automated tests | **83 / 83 passing** (8 test files, 0 skipped) |
| Line coverage (`src/lead_enrichment`) | **97.5%** (1,313 / 1,347 statements) |
| Lint (ruff: E,F,W,I,UP,B,SIM,RUF) | **0 findings** across src + tests + scripts |
| Dead code (vulture, confidence ≥ 80) | **0 findings** |
| Code quality score (100-pt rubric) | **95.1 / 100** — functions avg **94.7**, files avg **91.1** |
| Live run (3 target domains) | **3 ok / 0 partial / 0 failed** |
| Token efficiency | 11,485,671 raw HTML chars → 66,055 clean chars (**0.58%**) → 20,460 LLM tokens |
| Cost tracking | **$0.004653** estimated for all 3 domains |

---

## 2. QA strategy

1. **Unit tests** for deterministic logic (extraction, ranking, schemas, cost math, search matching).
2. **Resilience / integration tests** using a local `http.server` with 200 / 403 / 404 routes and an
   unreachable `.invalid` domain — no external network required.
3. **Failure injection** with fakes: exploding crawler, failing LLM, raising planner, raising
   search close, Playwright launch/context failures, HTTP fallback scenarios.
4. **LLM contract tests** with a fake OpenAI-compatible client: strict schema call, validation
   repair, schema→json_object→plain downgrade, 429/500/timeout retries, Retry-After, auth error,
   tool-call parsing.
5. **Live verification runs** against `postman.com`, `supabase.com`, `vapi.ai` after every major
   phase; outputs parsed and inspected for field quality and traces.
6. **Static analysis**: `ruff`, `vulture`, stdlib `ast`-based quality audit (`scripts/quality_audit.py`).

### 2.1 Test inventory (83 tests)

| Test file | Tests | Focus |
|---|---:|---|
| `tests/test_extractor.py` | 10 | HTML→markdown cleaning, script/style stripping, line de-dupe, email/LinkedIn regex, subpage ranking & skip rules, URL normalization (scheme/port/www) |
| `tests/test_config_cli.py` | 12 | env helpers, provider resolution, missing keys, custom/Ollama providers, CLI parsing, domains-file, payload/CSV flattening, main() success/error/interrupt paths |
| `tests/test_agent_units.py` | 6 | email dedupe/merge, LinkedIn validation, strict JSON schema shape, cost estimation, LinkedIn candidate matching |
| `tests/test_resilience.py` | 7 | 403/404 local server crawl, unreachable domain, per-domain isolation, LLM failure → partial, planner tool execution, crawl-action cap + re-extraction gate |
| `tests/test_llm.py` | 16 | strict schema output, repair retry (invalid/empty), mode downgrade chain, backoff & retry-after, auth/non-retryable errors, tool-call parsing, schema hint injection |
| `tests/test_fetch_search.py` | 12 | Google browser result collection & redirect resolution, sorry-page handling, backend selection, Tavily/SerpAPI parsing, search error capture, browser fetch success/error/blocked/404, HTTP fallback recovery, retry path, crawler probe fallback |
| `tests/test_planner.py` | 10 | finish action, no-gap skip, LLM failure fallback, crawl fallback, invalid tool name fallback, disabled-search/unknown-tool execution, search edge cases, crawl URL validation & failures, gap variants, candidate helpers, tool availability |
| `tests/test_pipeline_edges.py` | 10 | search close error suppression, unexpected error isolation, empty domain/crawl, extra-page re-extraction success/failure/token gate, `_worth_reextracting` branches, intel normalization/dedupe/clamp, crawler context manager, subpage loop (budget, visited, blocked, error, discovery), Playwright lifecycle success/failure, context failure & fetch_single browser path |

### 2.2 Coverage by module (final run)

| Module | Statements | Covered | % |
|---|---:|---:|---:|
| `agent.py` | 149 | 148 | 99.3% |
| `cli.py` | 108 | 107 | 99.1% |
| `config.py` | 48 | 48 | 100% |
| `crawler.py` | 98 | 95 | 96.9% |
| `extractor.py` | 166 | 159 | 95.8% |
| `fetcher.py` | 176 | 174 | 98.9% |
| `llm.py` | 186 | 183 | 98.4% |
| `models.py` | 35 | 35 | 100% |
| `planner.py` | 173 | 173 | 100% |
| `prompts.py` | 30 | 28 | 93.3% |
| `search.py` | 156 | 141 | 90.4% |
| `signals.py` | 20 | 20 | 100% |
| `__init__.py` | 2 | 2 | 100% |
| **Total** | **1,347** | **1,313** | **97.5%** |

Artifacts: `reports/coverage.json`, `reports/quality_audit.{md,json}`.

---

## 3. Resilience verification matrix

| # | Failure scenario | Handling mechanism | Test evidence | Result |
|---|---|---|---|---|
| R1 | Page returns 404 | `PageFetcher` records `HTTP {status}`; crawl warning; continues | `test_crawl_survives_404_and_403_pages` | Pass |
| R2 | Page returns 403 / bot block | `detect_blocked()` → `blocked=True`; warning; page kept for reporting | `test_crawl_survives_404_and_403_pages`, `test_detect_blocked_flags_status_and_markers` | Pass |
| R3 | Captcha / challenge HTML (200) | marker + short-text heuristic in `detect_blocked` | `test_detect_blocked_flags_status_and_markers` | Pass |
| R4 | Domain unreachable / DNS fail | `_fetch_http` catches, returns error `PageContent`; report `failed` | `test_crawl_survives_unreachable_domain` | Pass |
| R5 | Page navigation error / timeout | retry once after 1 s; error logged; crawl continues | `test_fetcher_fetch_browser_handles_errors_blocked_and_link_fallback`, `test_fetcher_retry_and_single_fetch_paths` | Pass |
| R6 | Playwright browser fetch thin/blocked | HTTP fallback; recovery logged as `warnings` (not error) | `test_fetcher_http_fallback_records_recovered_warning` | Pass |
| R7 | Playwright unavailable / launch fails | `_browser_error` recorded; crawler switches to HTTP-only mode | `test_fetcher_browser_lifecycle_success_and_launch_failure` | Pass |
| R8 | Browser context creation fails | `safe_context` returns None with warning; HTTP path continues | `test_fetcher_safe_context_failure_and_fetch_single_browser_path` | Pass |
| R9 | One domain crashes unexpectedly | `_enrich_isolated` catches → `failed` report; next domain runs | `test_enrich_isolated_catches_unexpected_exception` | Pass |
| R10 | Crawler itself raises | `_crawl()` catches → `crawler crashed` error → `failed` report | `test_agent_isolates_per_domain_crawler_failure` | Pass |
| R11 | LLM rate limit (429) with Retry-After | exponential backoff honouring header | `test_call_with_backoff_retries_transient_errors` | Pass |
| R12 | LLM 5xx / timeout / connection error | retried up to 3 attempts → `LLMError` | `test_call_with_backoff_retries_timeouts_and_connection_errors`, `test_call_with_backoff_exhausts_retries_and_wraps_auth_error` | Pass |
| R13 | LLM auth error | wrapped into clear `LLMError("authentication failed…")` | same test | Pass |
| R14 | LLM returns invalid JSON | one repair message; still invalid → error → domain `partial` | `test_extract_repairs_invalid_json_then_succeeds`, `test_extract_raises_after_two_invalid_responses`, `test_agent_returns_partial_when_llm_fails` | Pass |
| R15 | Provider rejects `json_schema` | downgrade `json_object` → plain + schema hint → `LLMError` | `test_extract_downgrades_schema_mode_to_json_object`, `test_extract_downgrades_to_plain_mode_and_then_raises` | Pass |
| R16 | Planner LLM fails / returns invalid tool | deterministic fallback action; gap trace logged | `test_planner_falls_back_when_llm_raises`, `test_plan_action_invalid_tool_name_uses_fallback` | Pass |
| R17 | Planner repeats crawl on same URL | candidates pruned by `tried` keys; execution-side `MAX_CRAWL_ACTIONS=1`; skip logged | `test_agent_loop_caps_crawl_actions_and_skips_redundant_reextraction`, `test_tool_crawl_url_validation_success_and_failures` | Pass |
| R18 | Planner proposes off-domain URL | host must equal domain or subdomain; refused + logged | `test_tool_crawl_url_validation_success_and_failures` | Pass |
| R19 | Planner re-searches same person | `searched` set; gaps exclude searched people | `test_tool_search_linkedin_edge_cases` | Pass |
| R20 | Search engine blocked / empty | `search()` catches, sets `last_error`, returns `[]`; never raises | `test_search_captures_errors_without_raising`, `test_google_browser_handles_sorry_and_missing_search_box` | Pass |
| R21 | Search close fails at shutdown | `contextlib.suppress` in `run()` finally block | `test_run_closes_search_with_errors_suppressed` | Pass |
| R22 | Extra crawl adds no new evidence | re-extraction skipped (token saving) | `test_agent_loop_caps_crawl_actions_and_skips_redundant_reextraction`, `test_apply_extra_pages_success_failure_and_token_gate` | Pass |
| R23 | Homepage unreadable (blocked/404/timeout) | abort cleanly with `status="failed"`, errors recorded | `test_enrich_empty_domain_and_empty_crawl`, `test_agent_returns_partial_when_llm_fails` | Pass |
| R24 | Domain time budget (90 s) exceeded | remaining subpages skipped with warning | `test_crawler_subpages_handles_budget_visited_blocked_errors_and_discovery` | Pass |
| R25 | Keyboard interrupt | CLI exits code 130 with `interrupted` message | `test_main_handles_keyboard_interrupt` | Pass |
| R26 | CLI misconfiguration (no domain / no API key) | clean stderr message + exit code 2 (no traceback) | `test_main_errors` | Pass |

Live evidence: during an earlier Postman run, Playwright returned thin content for `/product`;
the pipeline automatically retried via HTTP, logged `"recovered: playwright fetch incomplete …"`,
and still extracted all 3 founders. Final run: 0 errors / 0 warnings across all 3 domains.

---

## 4. Defects found and fixed (QA log)

| ID | Defect | How found | Fix | Evidence |
|---|---|---|---|---|
| D-01 | Subpage ranking false positives: `/product` matched keyword `about` from long anchor *"learn more about the postman api platform"*; `/customer-stories/…` matched `team` in a long case-study title; `/solutions/api-lifecycle-management` matched `management` inside a compound segment; `/auth` and `/solutions/innovation-teams` chosen over `/about` on Supabase | Live crawl inspection of first Postman/Supabase runs | `_link_score()`: path keywords require **exact segment** match; anchor keywords only for anchors ≤3 words with word-boundary regex; skipped segments expanded (`customer-stories`, `case-studies`, `press-media`, `press`, `newsroom`, `stories`) | Before: Postman fetched `/product`, `/customer-stories/anonymized`, `/company/press-media`; after: `/company/about-postman`, `/contact-us`, `/contact-sales`, `/pricing`. Tests `test_select_subpages_*` |
| D-02 | `_normalize_candidate()` hardcoded `https://` when rebuilding URLs → local `http://127.0.0.1:<port>` links became `https` and failed (`SSL: WRONG_VERSION_NUMBER`) | Local 403/404 resilience test | Preserve candidate scheme and build skip-set with matching scheme | `test_crawl_survives_404_and_403_pages` (was failing, now passes) |
| D-03 | Planner re-crawled the same visited URL repeatedly (3× `crawl_url(amazon-ring)`), then re-extracted with no new evidence: Vapi run used 12,837 tokens / 83.8 s | Trace inspection of first Vapi agent-loop run | Prune candidates by `tried` each iteration; `MAX_CRAWL_ACTIONS=1`; enforce cap at execution time; `_worth_reextracting()` gate; remove crawled URL from candidate list | Same Vapi scenario after fix: 6,910 tokens / 34.6 s (−46% tokens, −59% time); final sample run 6,869 tokens / 37.3 s with explicit step `"skipped re-extraction (token saving)"` |
| D-04 | Recovered HTTP fallback was counted as an error, forcing `status="partial"` even though the domain succeeded | Postman run status review | Split crawler messages: `recovered: …` → `warnings`; real failures → `errors`; status degrades only on real errors/blocked pages | `_split_warnings()` + tests; QA matrix R6 |
| D-05 | Planner could still request `crawl_url` after the cap because the tool list was advisory only | Code review + planned edge test | Execution-side checks in `PlannerLoop.run()` (`action limit reached`, `search disabled`, `unknown tool`) | `test_agent_loop_caps_crawl_actions_and_skips_redundant_reextraction`, `test_execute_action_unknown_tool_and_disabled_search` |
| D-06 | Search fallback candidates: DuckDuckGo returned HTTP 202 challenge, SearX.be served "Verifying your browser…", Bing HTML/RSS returned off-topic results → search would silently return nothing | Manual probe of 8 endpoints (see §5) | Browser-driven Google search: type query into google.com homepage (direct `/search` URLs hit `/sorry/`), resolve `google.com/goto?url=` redirects via `context.request.get(max_redirects=0)` → 302 `Location` | `search.py::_google_browser`, `_resolve_redirect`; tests `test_fetch_search.py`; live: 6/6 LinkedIn URLs found for Postman/Supabase/Vapi leaders |
| D-07 | `_to_strict_schema` initially didn't test `additionalProperties`/`required` nesting or provider rejection | LLM contract tests | Strict schema walker + mode downgrade chain + repair messages | `tests/test_llm.py` (16 tests) |
| D-08 | 73 ruff issues including S110 bare try/except/pass, unused import, quoted annotations, line length | Static analysis iteration | Added `[tool.ruff]` config (line length 110, target py310, selected E,F,W,I,UP,B,SIM,RUF); `contextlib.suppress` for cleanup paths; removed unused imports; split helpers | ruff 0 findings; audit lint component 100/100 |
| D-09 | Quality-audit weighting inconsistency (modularity & lint components capped at 15 but weighted like 100-point components; functionless files scored 0) | Audit design review | Normalized every component to 0–100 (file 50%, coverage 20%, lint 15%, modularity 15%); neutral 75 for declarative files (`models.py`, `__init__.py`) | Documented in rubric header (`scripts/quality_audit.py`) and §8 |
| D-10 | Oversized functions/files: `agent.enrich` (91 lines/22 branches), `PlannerLoop.run` (65/19), `crawl_site` (81/24), `agent.py` 491 LOC, `crawler.py` 392 LOC | Quality audit iteration | Split `fetcher.py` (page I/O) from `crawler.py` (strategy); split `planner.py` (loop/tools) + `signals.py` from `agent.py`; extracted `_extract_into`, `_apply_extra_pages`, `_crawl_subpages`, `_record_subpage`, `_split_warnings`, `_is_degraded`, `_execute_action`; added docstrings + `-> None` annotations | see §8 scores: functions avg 78.8 → 94.7, files avg 56.6 → 91.1, no file >350 LOC, no function >80 lines |

---

## 5. Decision log (what was decided, when, why)

Chronological phases of the build; all live runs referenced are in the working session logs.

| Phase | Decision | Rationale / evidence | Alternatives considered & rejected |
|---|---|---|---|
| P1 — Scraping | **Playwright (headless Chromium)** as primary fetcher, **httpx** HTTP fallback | Assignment requires headless browser for JS-rendered pages; fallback protects against launch/timeouts/blocks | Selenium (slower, heavier), Puppeteer (Node, not Python), requests-only (fails JS SPAs) |
| P1 — Scraping | **Dynamic BFS priority pool** rather than fixed URL probing | Real sites put `/leadership`, `/team`, `/about` at varied paths and discover more links from nested pages (e.g. `/company` → `/company/leadership`) | Hard-coded `/about,/team,/contact` guesses (kept only as fallback probe when zero keyword links match) |
| P1 — Scraping | Strict ranking (`exact path segment` + anchor ≤3 words + skip list) | Fixed D-01 false positives observed on Postman/Supabase | Naive substring keyword matching (original; rejected after live evidence) |
| P2 — Cleaning | **trafilatura markdown** primary, **BeautifulSoup** fallback; 8k/page, 24k total char budgets; strip images & repeated lines | Requirement: no raw HTML to LLM; measured compression 0.58% | Sending raw DOM (rejected), readability-only (less reliable on SPA DOM), html2text (less boilerplate removal) |
| P3 — LLM output | **Groq `openai/gpt-oss-120b`** via OpenAI-compatible SDK; Pydantic v2 `CompanyIntel`; strict `json_schema` + repair + downgrade modes | Fast/cheap, strict structured outputs supported; provider-agnostic via `LLM_PROVIDER`; pydantic gives validation + typed schema | LangChain/Instructor (extra dependency), plain prompt-only JSON (fragile), fine-tuned model (overkill) |
| P3 — LLM output | Deterministic hints (regex emails + LinkedIn `/in/` links) injected into prompt; final email merge prefers site-detected emails, LLM emails kept only on company domain | Reduces hallucination; guarantees ground-truth contacts | Trusting LLM alone for emails (rejected) |
| P4 — Search (bonus) | Backend priority **Tavily → SerpAPI → headless-browser Google** | Paid APIs when keys exist; no-key path uses a real browser session | DDG HTML blocked (202); DDG lite blocked; SearX verification page; Bing HTML/RSS noisy; Google direct query URL → `/sorry`; Google homepage typing works; `goto` redirect resolution via `context.request.get(max_redirects=0)` returns 302 Location |
| P4 — Search | Conservative LinkedIn match: last name in slug/snippet **and** company/domain in snippet; weak match fallback only if no strong match | Avoid attaching wrong profiles | LLM verification call (extra cost/latency), first-result heuristic (too noisy) |
| P4 — Agentic (bonus) | **Custom multi-step tool-calling loop** with tools `search_linkedin`, `crawl_url`, `finish`; deterministic fallback; caps 4 steps / 1 crawl; gap types: missing LinkedIn, no emails, no leadership, confidence < 0.65 | Assignment bonus explicitly allows custom tool-calling loops; keeps cost bounded; Vapi demonstrated crawl→finish→skip re-extraction | LangGraph/Browser-Use heavy frameworks (overkill for bounded task); fixed pipeline without planner (less adaptive) |
| P4 — Cost (bonus) | Per-call usage from API response × price table (USD/1M in/out); aggregate per domain & run; record model/provider in output | Cost transparency requirement | Tokenizer estimates (less accurate than API usage) |
| P5 — QA | Test-first resilience harness with local HTTP server (200/403/404) + fakes; 83 tests, 97.5% coverage | Never-crash requirement must be proven, not assumed | Only live-site testing (non-deterministic, network dependent) |
| P5 — QA | QA/QC doc, decision log, quality audit script with 100-pt rubric | Mirrors 50% coordination/QA internship focus; makes quality measurable & improvable | Ad-hoc code review only (not measurable) |
| P6 — Delivery | Sample outputs from a real final run (`output.json`, `output.csv`), README with TPM answer + Loom outline | Required submission artifacts | Mocked sample output (rejected — must be generated by the script) |

---

## 6. Token / cost efficiency evidence (final run)

| Domain | Pages | Raw HTML chars | Clean chars sent (budgeted) | Ratio | Tokens | Est. cost | Duration |
|---|---:|---:|---:|---:|---:|---:|---:|
| postman.com | 5 | 3,532,889 | 22,880 | 0.65% | 7,310 | $0.001599 | 69.6 s |
| supabase.com | 5 | 2,040,481 | 26,143 | 1.28% | 6,281 | $0.001484 | 41.9 s |
| vapi.ai | 6 | 5,912,301 | 17,032 | 0.29% | 6,869 | $0.001570 | 37.3 s |
| **Total** | **16** | **11,485,671** | **66,055** | **0.58%** | **20,460** | **$0.004653** | — |

- Budget enforcement: `max_page_chars=8000`, `max_total_chars=24000` per extraction call;
  re-extraction only when new evidence (email / missing leadership / confidence < 0.65).
- Planner overhead is bounded by 4 steps / 1 crawl / 5 searches and included in totals.
- Compression is computed and recorded in `output.json → totals.context_compression_ratio`.

---

## 7. Live-run QA checklist (final sample run, 2026-12-28)

| Check | Result |
|---|---|
| All 3 domains attempted, none crashed | ✅ 3 ok / 0 partial / 0 failed |
| Homepage + relevant subpages fetched via Chromium | ✅ 4–6 pages each; e.g. Postman: `/`, `/company/contact-us`, `/company/contact-sales`, `/company/about-postman`, `/pricing` |
| Overview is 2 sentences, grounded in pages | ✅ manual review of all 3 |
| ICP specific | ✅ e.g. "Developers and engineering teams building, testing, and managing APIs" |
| Public emails extracted / empty handled | ✅ Postman 3, Supabase 5, Vapi `[]` with lowered confidence 0.70 |
| Leadership names/roles accurate + LinkedIn URLs resolved | ✅ Postman 3/3 founders (all via search tool), Supabase 2 leaders, Vapi 1 leader |
| Confidence scores calibrated & in 0–1 | ✅ 0.93 / 0.85 / 0.70; reasons included |
| Agent trace present (`steps`) — planner calls, tool results, caps applied | ✅ e.g. Vapi `search_linkedin` → `crawl_url` → `finish` → `"skipped re-extraction (token saving)"` |
| Cost/token accounting in output & summary | ✅ 20,460 tokens, $0.004653 |
| JSON + CSV valid & parseable | ✅ parsed and tabulated for this report |
| Secrets not in output/logs | ✅ `.env` gitignored; API keys never printed; tests use dummy keys |

---

## 8. Code quality rubric and iterations

### 8.1 Rubric (implemented in `scripts/quality_audit.py`)

**Function (100):** length ≤25/40/60/80 lines → 25/20/12/6/0 · complete type hints → 25
(partial 15, none 5) · decision points ≤5/8/12 → 25/18/10/4 · docstring → 15 · params ≤4/6 → 10/6/3.

**File (100):** 60% avg function score (declarative files with 0 functions use neutral 75) ·
20% size (≤150/250/350 LOC → 20/16/10/5) · 10% module docstring · 10% static-check cleanliness
(10 − 2 per ruff/vulture finding).

**Project (100):** 50% average file score · 20% test coverage · 15% lint cleanliness
(100 − 2 per finding) · 15% modularity (100 − 20 per file >350 LOC, − 10 per function >80 lines).

### 8.2 Iteration history

| Milestone | Actions | Measurements |
|---|---|---|
| Baseline (initial working pipeline) | 10 modules, 23 tests, no ruff config | **41.1/100** (original weighting): 90 functions avg **78.8**, 10 files avg **56.6**, coverage **60.2%**, 66 lint/dead-code findings; largest functions `enrich` 91 lines / 22 branches, `_run_agent_loop` 65/19, `crawl_site` 81/24 |
| Iteration 1 — lint + decomposition | `[tool.ruff]` config; 73 → 0 findings (contextlib.suppress, imports, annotations); split `fetcher.py` out of `crawler.py`; split `planner.py` + `signals.py` out of `agent.py`; added module/function docstrings; expanded tests to 63, coverage → 90.9% | Score under original weighting 60.0; analysis revealed weighting inconsistency → rubric normalized to 0–100 components (D-09) |
| Iteration 2 — contract & edge tests | Added `test_llm.py`, `test_config_cli.py`, `test_fetch_search.py` (+32 tests); docstrings + `-> None` annotations on all `__init__`s and helpers; split `enrich` with `_split_warnings` / `_is_degraded` | **93.4/100** — 127 functions avg 91.2, files avg 87.7, coverage 90.9%, lint 0 |
| Iteration 3 — per-function polish | Docstrings & `Any` param annotations on fetcher/search/planner helpers | **93.7/100** — 136 functions avg **94.7**, files avg **91.1**, coverage 90.9% |
| Iteration 4 — edge-case coverage | Added `test_planner.py`, `test_pipeline_edges.py` (+20 tests → 83 total) | **95.1/100** — coverage **97.5%**, functions avg **94.7**, files avg **91.1**, lint **0**, modularity **100** |

### 8.3 Final per-file audit

| Score | File | LOC | Functions | Avg fn | Lint issues |
|---|---:|---:|---:|---:|---:|
| 85.0 | `src/lead_enrichment/__init__.py` | 3 | 0 | 75.0 | 0 |
| 89.9 | `src/lead_enrichment/agent.py` | 225 | 18 | 89.9 | 0 |
| 94.8 | `src/lead_enrichment/cli.py` | 185 | 12 | 98.0 | 0 |
| 97.7 | `src/lead_enrichment/config.py` | 101 | 4 | 96.2 | 0 |
| 95.8 | `src/lead_enrichment/crawler.py` | 139 | 11 | 93.0 | 0 |
| 87.7 | `src/lead_enrichment/extractor.py` | 321 | 16 | 96.1 | 0 |
| 87.6 | `src/lead_enrichment/fetcher.py` | 281 | 22 | 96.0 | 0 |
| 87.6 | `src/lead_enrichment/llm.py` | 293 | 20 | 96.0 | 0 |
| 85.0 | `src/lead_enrichment/models.py` | 55 | 0 | 75.0 | 0 |
| 84.4 | `src/lead_enrichment/planner.py` | 279 | 13 | 90.7 | 0 |
| 95.0 | `src/lead_enrichment/prompts.py` | 102 | 3 | 91.7 | 0 |
| 94.2 | `src/lead_enrichment/search.py` | 235 | 14 | 97.0 | 0 |
| 100.0 | `src/lead_enrichment/signals.py` | 28 | 3 | 100.0 | 0 |

### 8.4 Lowest-scoring functions (bottom of 136)

| Score | Function | File | Lines | Branches | Typed | Doc |
|---|---|---|---|---|---|---|
| 80 | `run` | `planner.py` | 30 | 9 | yes | yes |
| 80 | `_tool_crawl_url` | `planner.py` | 26 | 9 | yes | yes |
| 80 | `_pick_linkedin` | `search.py` | 26 | 11 | yes | yes |
| 84 | `_crawl_subpages` | `crawler.py` | 29 | 7 | yes | yes |
| 84 | `_tool_search_linkedin` | `planner.py` | 30 | 7 | yes | yes |
| 84 | `build_planner_prompt` | `prompts.py` | 30 | 6 | yes | yes |
| 85 | agent helpers (`_enrich_isolated`, `_report`, `_worth_reextracting`, `_normalize_intel`, …) | `agent.py` | 2–19 | 0–5 | yes | no |

Full per-function dump (all 136): `reports/quality_audit.md` / `reports/quality_audit.json`.

---

## 9. Requirement traceability

| Assignment requirement | Implementation | Verification |
|---|---|---|
| Input: array/list of company domains | `cli.parse_args`, `load_domains_from_args`, `--domains-file` | `test_parse_args_and_domains_file` |
| Homepage + discover `/about,/team,/company,/contact,/pricing` | `Crawler.crawl_site` + `extractor.rank_subpages` | `test_select_subpages_*`, live pages in `output.json` |
| Handle JS-rendered content with headless browser | `PageFetcher` Playwright Chromium (`networkidle`, settle, scroll, DOM anchors) | live runs; `test_fetch_search.py` browser fakes |
| No raw HTML to LLM; clean markdown; strip CSS/SVG/scripts/nav | `extractor.clean_html_to_markdown`, `_fallback_extract`, `_tidy_markdown` | `test_clean_html_to_markdown_*`; `output.json` totals 0.58% |
| LLM of choice (OpenAI/Anthropic/Groq/Together/Ollama) | `config.DEFAULT_PROVIDERS` (Groq default; OpenAI, Together, Ollama; custom base URL via `LLM_PROVIDER`/`LLM_BASE_URL`) | `test_settings_load_*`; live Groq run |
| Strict structured outputs (Pydantic/JSON schema) | `models.CompanyIntel`, `llm._to_strict_schema` + strict mode + repair + fallback | `test_extract_*`, `test_strict_schema_*` |
| Extract: 2-sentence overview, ICP, emails, leaders + LinkedIn, confidence 0–1 | `CompanyIntel` fields + prompts + normalization/clamping | output review; `test_normalize_intel_dedupes_and_clamps` |
| Fallback: 404, bot blockers, timeouts, missing elements, never crash | `fetcher.detect_blocked`, retries/backoffs, HTTP fallback, `_enrich_isolated`, warnings/errors separation, partial/failed statuses | QA matrix R1–R26, 83 tests |
| Bonus: search engine integration for LinkedIn URLs | `search.SearchClient` (Tavily/SerpAPI/browser-Google) + planner tool `search_linkedin` | `test_fetch_search.py` + live 6 LinkedIn URLs |
| Bonus: agentic framework / multi-step tool loop | `planner.PlannerLoop` (`search_linkedin`, `crawl_url`, `finish`), fallback, caps, trace in `steps` | `test_planner.py`, live `steps` trace |
| Bonus: cost & token tracking per domain | `llm.Usage`, price table, totals in JSON/CLI | `test_price_and_usage_helpers`, `test_estimate_cost_for_known_model`, output totals |
| Deliverables: GitHub repo, requirements/pyproject, README `.env` + run instructions, sample output | `pyproject.toml`, `requirements.txt`, `.env.example`, `README.md`, `output.json`, `output.csv` | files in repo root |
| Answer to 50% Project Delivery / TPM question | `README.md → Screening question — explicit confirmation` | explicit "Yes" statement |

---

## 10. Residual risks, limitations & next steps

- **`robots.txt`**: not enforced; only public marketing pages on the target domain are fetched, but
  a robots.txt parser is the first next compliance step.
- **Search availability**: logged-out Google browser search can hit `/sorry/` throttles; it is
  detected and treated as "no result" (domain remains `ok`). Set `TAVILY_API_KEY`/`SERPAPI_API_KEY`
  for a stable production path.
- **LLM nondeterminism**: confidence score and prose vary slightly across runs (Vapi 0.78 → 0.70);
  deterministic fields (emails, LinkedIn URLs from search, page stats) are stable.
- **LinkedIn matching heuristic**: strong match requires last name + company/domain in result;
  weak matches only as fallback — residual risk of wrong profile exists for common names.
- **Anti-bot escalation**: no CAPTCHA solving/bypass; stricter sites degrade to HTTP fallback,
  then `partial`/`failed` with logged reasons by design.
- **Cost estimates**: based on a static price table; update `PRICE_TABLE_USD_PER_MILLION` for new
  models/providers.
- **Next quality targets**: 95.1 → toward 98+ by adding tests for `search._ensure_browser` failure
  path (currently 90.4% coverage) and documenting the few remaining private helper functions;
  optional HTML report export; per-page priority learning from past runs.

---

## 11. Project delivery / TPM reflection

What this build demonstrates for the 40% coordination & QA part of the role:

- **Testable acceptance criteria** derived from the assignment & rubric (traceability matrix §9).
- **QA evidence over assertion**: local failure-injection suite (R1–R26), defect log with fixes and
  before/after measurements (D-01–D-10), live-run checklist (§7).
- **Decision log** with rejected alternatives and evidence for each choice (§5) — auditable trail.
- **Measured quality**: a repeatable 100-point scoring script over functions, files, coverage,
  lint, dead code and modularity, iterated from 41.1 to 95.1 (§8).
- **Explicit confirmation**: Yes — comfortable with spending ~50% of time on technical project
  coordination (testing deliverables from other stakeholders, tracking deadlines/boards, writing
  documentation) alongside AI engineering.

---

## 12. Reproducibility

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
playwright install chromium
cp .env.example .env   # set GROQ_API_KEY (or OPENAI_API_KEY / etc.)

# tests + coverage artifact
pytest -q --cov=lead_enrichment --cov-report=json:reports/coverage.json --cov-report=term

# static checks
ruff check src tests scripts
vulture src/lead_enrichment --min-confidence 80

# quality score + reports/quality_audit.{md,json}
python scripts/quality_audit.py

# live sample output
lead-enrichment postman.com supabase.com vapi.ai --output output.json --csv output.csv
```

---

## 13. Addendum — 2026-12-30: local web console

Added a dependency-free web console (`src/lead_enrichment/web.py`, `src/lead_enrichment/webui/`)
with a job API, live trace streaming (optional `on_step` listener in the agent/crawler) and
JSON/CSV downloads (plus copy/paste, selection and context-menu lockdown), adding 13 new tests.

- Tests: **96 / 96 passing** (9 files, 0 skipped)
- Line coverage: **96.1%** (1,581 / 1,646 statements)
- Lint / dead code: **0 / 0**
- Quality audit: **91.4 / 100** — 160 functions avg **94.7**, 14 files avg **90.4**
