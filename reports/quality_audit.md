# Quality Audit

- Project score: **91.4/100**
- Project breakdown: file quality 50%, test coverage 20%, lint 15%, modularity 15%
- Functions: 160 (avg 94.7/100)
- Files: 14 (avg 90.4/100)
- Test coverage: 96.1%
- Lint / dead-code issues: 0

## Lowest-scoring functions

| Score | Function | File | Lines | Branches | Typed | Doc |
|---|---|---|---|---|---|---|
| 80 | `enrich` | src/lead_enrichment/agent.py | 29 | 9 | yes | yes |
| 80 | `run` | src/lead_enrichment/planner.py | 30 | 9 | yes | yes |
| 80 | `_tool_crawl_url` | src/lead_enrichment/planner.py | 26 | 9 | yes | yes |
| 80 | `_pick_linkedin` | src/lead_enrichment/search.py | 26 | 11 | yes | yes |
| 80 | `_serve_job` | src/lead_enrichment/web.py | 38 | 10 | yes | yes |
| 84 | `_crawl_subpages` | src/lead_enrichment/crawler.py | 29 | 7 | yes | yes |
| 84 | `_tool_search_linkedin` | src/lead_enrichment/planner.py | 30 | 7 | yes | yes |
| 84 | `build_planner_prompt` | src/lead_enrichment/prompts.py | 30 | 6 | yes | yes |
| 85 | `_enrich_isolated` | src/lead_enrichment/agent.py | 5 | 2 | yes | no |
| 85 | `_failed` | src/lead_enrichment/agent.py | 4 | 0 | yes | no |
| 85 | `_elapsed` | src/lead_enrichment/agent.py | 2 | 0 | yes | no |
| 85 | `_crawl` | src/lead_enrichment/agent.py | 7 | 3 | yes | no |
| 85 | `_usable_pages` | src/lead_enrichment/agent.py | 2 | 2 | yes | no |
| 85 | `_finalize_intel` | src/lead_enrichment/agent.py | 8 | 1 | yes | no |
| 85 | `_report` | src/lead_enrichment/agent.py | 15 | 1 | yes | no |

## Per-file scores

| Score | File | LOC | Functions | Avg fn | Lint issues |
|---|---|---|---|---|---|
| 85.0 | src/lead_enrichment/__init__.py | 3 | 0 | 75.0 | 0 |
| 89.6 | src/lead_enrichment/agent.py | 232 | 18 | 89.4 | 0 |
| 94.8 | src/lead_enrichment/cli.py | 185 | 12 | 98.0 | 0 |
| 97.7 | src/lead_enrichment/config.py | 101 | 4 | 96.2 | 0 |
| 95.8 | src/lead_enrichment/crawler.py | 143 | 11 | 93.0 | 0 |
| 87.7 | src/lead_enrichment/extractor.py | 321 | 16 | 96.1 | 0 |
| 87.6 | src/lead_enrichment/fetcher.py | 281 | 22 | 96.0 | 0 |
| 87.6 | src/lead_enrichment/llm.py | 293 | 20 | 96.0 | 0 |
| 85.0 | src/lead_enrichment/models.py | 55 | 0 | 75.0 | 0 |
| 83.9 | src/lead_enrichment/planner.py | 291 | 15 | 89.9 | 0 |
| 95.0 | src/lead_enrichment/prompts.py | 102 | 3 | 91.7 | 0 |
| 94.2 | src/lead_enrichment/search.py | 235 | 14 | 97.0 | 0 |
| 100.0 | src/lead_enrichment/signals.py | 28 | 3 | 100.0 | 0 |
| 82.2 | src/lead_enrichment/web.py | 369 | 22 | 95.3 | 0 |
