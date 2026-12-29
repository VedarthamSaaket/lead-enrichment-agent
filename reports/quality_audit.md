# Quality Audit

- Project score: **95.1/100**
- Project breakdown: file quality 50%, test coverage 20%, lint 15%, modularity 15%
- Functions: 136 (avg 94.7/100)
- Files: 13 (avg 91.1/100)
- Test coverage: 97.5%
- Lint / dead-code issues: 0

## Lowest-scoring functions

| Score | Function | File | Lines | Branches | Typed | Doc |
|---|---|---|---|---|---|---|
| 80 | `run` | src/lead_enrichment/planner.py | 30 | 9 | yes | yes |
| 80 | `_tool_crawl_url` | src/lead_enrichment/planner.py | 26 | 9 | yes | yes |
| 80 | `_pick_linkedin` | src/lead_enrichment/search.py | 26 | 11 | yes | yes |
| 84 | `_crawl_subpages` | src/lead_enrichment/crawler.py | 29 | 7 | yes | yes |
| 84 | `_tool_search_linkedin` | src/lead_enrichment/planner.py | 30 | 7 | yes | yes |
| 84 | `build_planner_prompt` | src/lead_enrichment/prompts.py | 30 | 6 | yes | yes |
| 85 | `_enrich_isolated` | src/lead_enrichment/agent.py | 5 | 2 | yes | no |
| 85 | `_failed` | src/lead_enrichment/agent.py | 4 | 0 | yes | no |
| 85 | `_elapsed` | src/lead_enrichment/agent.py | 2 | 0 | yes | no |
| 85 | `_crawl` | src/lead_enrichment/agent.py | 5 | 2 | yes | no |
| 85 | `_usable_pages` | src/lead_enrichment/agent.py | 2 | 2 | yes | no |
| 85 | `_finalize_intel` | src/lead_enrichment/agent.py | 8 | 1 | yes | no |
| 85 | `_report` | src/lead_enrichment/agent.py | 15 | 1 | yes | no |
| 85 | `_worth_reextracting` | src/lead_enrichment/agent.py | 10 | 4 | yes | no |
| 85 | `_normalize_intel` | src/lead_enrichment/agent.py | 19 | 5 | yes | no |

## Per-file scores

| Score | File | LOC | Functions | Avg fn | Lint issues |
|---|---|---|---|---|---|
| 85.0 | src/lead_enrichment/__init__.py | 3 | 0 | 75.0 | 0 |
| 89.9 | src/lead_enrichment/agent.py | 225 | 18 | 89.9 | 0 |
| 94.8 | src/lead_enrichment/cli.py | 185 | 12 | 98.0 | 0 |
| 97.7 | src/lead_enrichment/config.py | 101 | 4 | 96.2 | 0 |
| 95.8 | src/lead_enrichment/crawler.py | 139 | 11 | 93.0 | 0 |
| 87.7 | src/lead_enrichment/extractor.py | 321 | 16 | 96.1 | 0 |
| 87.6 | src/lead_enrichment/fetcher.py | 281 | 22 | 96.0 | 0 |
| 87.6 | src/lead_enrichment/llm.py | 293 | 20 | 96.0 | 0 |
| 85.0 | src/lead_enrichment/models.py | 55 | 0 | 75.0 | 0 |
| 84.4 | src/lead_enrichment/planner.py | 279 | 13 | 90.7 | 0 |
| 95.0 | src/lead_enrichment/prompts.py | 102 | 3 | 91.7 | 0 |
| 94.2 | src/lead_enrichment/search.py | 235 | 14 | 97.0 | 0 |
| 100.0 | src/lead_enrichment/signals.py | 28 | 3 | 100.0 | 0 |
