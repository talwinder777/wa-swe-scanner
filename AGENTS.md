# Project Memory — wa-swe-scanner

> Agent memory map. Treat as the source of truth for this repo; update it when the code, data, or workflow changes.

## What this project does
A daily job scanner for **mid-to-senior Software Engineering roles (SDE 2 / SDE 3 / Senior) in the United States (prompt updated from Seattle-only on 2026-12-27), targeting $150K+ total comp**. Broader target includes frontend/full-stack/security and AI/ML/agent roles with a SWE background.
It pulls open roles from public ATS APIs (Greenhouse, Ashby, Apple, Workday), deduplicates against SQLite, scores new roles with a local Ollama model, and writes a ranked Markdown report per day.

## Data flow / pipeline
```
data/company_sources.csv  (enabled companies + ats_type + slug)
        │
        ▼
src/main.py  run()  ──► fetch_company() ──► src/fetchers/ats.py (Greenhouse / Ashby / Apple / Workday, 24h freshness)
        │
        ▼
src/db.py is_new_job(job_key)  ── skip if already in data/jobs.db (seen_jobs)
        │
        ├─ --baseline : save each open job as seen, NO filtering/scoring/report
        │
        ▼
main.py passes_filters()  (only EXCLUDE_TITLE is active; INCLUDE_TITLE & LOCATION_MATCH are commented out)
        │
        ▼
src/rank_ollama.py score_job()  ── Ollama model `qwen3:14b`, temp 0.1, strict JSON {match, score, reason}
        │
        ▼
save_job() → outputs/YYYY-MM-DD.md (only `match: true` jobs, sorted by score desc)
```

## File map
- `src/main.py` — Orchestrator/CLI. Reads CSV, loops enabled companies, filters, scores, saves, writes daily report. Key constants: `SOURCES_CSV` (currently `data/company_sources_final-v3.csv`), `OUTPUT_DIR`, `INCLUDE_TITLE` (unused), `EXCLUDE_TITLE` (phrase blocklist for non-SWE roles), `MANAGEMENT_TITLE`/`IC_ENGINEERING_TITLE` (exclude manager/director/etc. unless title names an IC engineering role), `LOCATION_MATCH`. Supports `--baseline`. Blocklist-only strategy: `INCLUDE_TITLE` stays disabled to avoid false negatives; Ollama handles semantic filtering.
- `src/fetchers/ats.py` — `fetch_greenhouse(company, slug)` (boards-api.greenhouse.io `?content=true`), `fetch_ashby(company, slug)` (api.ashbyhq.com posting-api), `fetch_apple(company, slug)` (jobs.apple.com `/api/v1/search` + `/api/v1/jobDetails/{positionId}`; CSRF handshake, US-only `postLocation-USA`, sorted newest with 24h cutoff, skips Apple Retail `APPST`, dedupes multi-location postings by `positionId`, builds full description from detail sections), and timing wrapper `fetch_workday(company, slug)` delegating to `src/fetchers/workday.py`. Helpers `strip_html`, `is_fresh` (24h window based on `updated_at`/`publishedAt`; if missing date, returns True). Job keys: `gh:<slug>:<id>` / `ashby:<slug>:<id>` / `apple:<positionId>` / `wd:<tenant>:<site>:<jobReqId>`. Job dict fields: job_key, company, title, location, url, posted_at, description.
- `src/fetchers/workday.py` — Workday CXS fetcher: parses `myworkdayjobs.com` URL into host/tenant/site, dynamically finds US location facet (fallback to detail `country` for tenants without one), paginates `/wday/cxs/{tenant}/{site}/jobs` 20/page until empty, prefilters `postedOn` Today/Yesterday + SWE title regex (date-level 24h approximation), fetches detail `/jobPostingInfo` for description/startDate/externalUrl, logs per-company timing in `ats.fetch_workday`. No exact timestamp in Workday API; `posted_at` is `startDate` (YYYY-MM-DD).
- `src/db.py` — SQLite at `data/jobs.db`, table `seen_jobs` (PK `job_key`, company, title, location, url, posted_at, first_seen_at, ollama_score, fit_reason). Functions `init_db()`, `is_new_job()`, `save_job()` (INSERT OR IGNORE).
- `src/rank_ollama.py` — `score_job(title, location, description)`; description truncated to 12,000 chars; returns parsed JSON dict. Prompt updated 2026-12-27: US-based/US-remote only; includes SWE/SDE/backend/frontend/full-stack/mobile/distributed/cloud/infra/platform/networking/systems/security/DevOps/SRE/tooling plus AI/ML/agent roles with core SWE requirement; mid-to-senior IC only (SDE 2/3/Senior; excludes Staff/Principal); excludes intern/new grad, management, sales/pre-sales, recruiting, legal, finance, marketing, ops, QA-only, pure research/data science; $150K+ target (don't reject if comp unstated); judge by description not title; `match=true` iff score >= 75.
- `scripts/delete_db_entries.py` — Ad-hoc dev helper that deletes rows with `posted_at >= '2026-12-26'`. Not part of pipeline; used to reset test data. Update/parameterize if reused.
- `data/company_sources_final-v3.csv` — Active company list referenced by `main.SOURCES_CSV` (expanded on 2026-12-27; ~19KB, includes Reddit, ClickHouse, Samsara, Scale AI, Twilio, PlayStation, etc.; Apple row `Apple,apple,apple,true`; 21 verified Workday rows enabled with clean `myworkdayjobs.com` URLs except Disney/Hulu left as portal). Columns: `company,ats_type,slug_or_url,enabled`. Older `company_sources.csv` / `company_sources2.csv` also present.
- `scripts/probe_workday_api.py`, `scripts/test_workday_recent.py` — Test-only Workday probes (list/detail shape, US facets, same-day counts, timings); not part of pipeline.
- `data/Seattle_Area_SDE2_SDE3_Senior_Companies-v3.xlsx` — Curated master list (~212 companies across categories with hubs, levels, comp, notes). Source of candidates for the CSV; **not yet wired in**. Sheets: `Summary`, `Companies`.
- `data/jobs.db` — Local state (gitignored). As of 2026-12-26: 121 rows; Anthropic 74, Databricks 21, others small; only 3 scored (all legal-counsel roles, false matches); none marked by EXCLUDE_TITLE (regex didn't match them).
- `outputs/YYYY-MM-DD.md` — Daily report (gitignored). Report for 2026-12-26 says no matches.

## How to run (from repo root — paths are CWD-relative)
```powershell
# Daily scan
.venv\Scripts\python.exe src\main.py

# One-time baseline: mark all current jobs seen, skip Ollama
.venv\Scripts\python.exe src\main.py --baseline
```
Local deps: `httpx`, `ollama` (Python client 0.6.5), `openpyxl`. Requires a running local Ollama server with `qwen3:14b` pulled.

## Conventions
- Adding a company = append a row to `data/company_sources.csv` (`enabled=true`).
- Adding an ATS = add `fetch_<ats>()` in `src/fetchers/ats.py` returning the standard job dict, `elif` dispatch in `main.fetch_company()`.
- All imports assume `src/` is on `sys.path` (works when running `src/main.py` directly). Run from repo root so relative data/output paths resolve.
- Reports overwrite same-day file. Job freshness window is 24h.

## Known state / gotchas
- `passes_filters()` enforces `EXCLUDE_TITLE` (phrase blocklist) and the management conditional (`MANAGEMENT_TITLE` without `IC_ENGINEERING_TITLE`). Blocklist-only by design; `INCLUDE_TITLE`/`LOCATION_MATCH` stay commented out. Some non-SWE titles with unexpected wording (e.g. Analytics Engineer, AI Insights Lead) still reach Ollama; LLM decides. Prompt currently says United States but still lists only SWE/SDE/Backend/Distributed Systems/Cloud/Infra/Networking/Systems; frontend/full-stack/security/AI clauses not added yet.
- 24h `is_fresh` filter in fetchers means older still-open roles are never seen on a normal run (baseline/initial scan needed to capture full board).
- No tests, no requirements/pyproject. Git: branch `master`, single commit `faf2325`.
- `.gitignore` was written incorrectly via PowerShell (contains literal `@"` / `"@` wrapping lines); cleanup needed if touching ignore rules.
- Ollama failure in `main.py` logs a warning but still saves the job unscored (with `ollama_score=None`), so it won't be re-scored later.
- `rank_ollama.py` criteria are hardcoded; user profile/preferences are not in a config file.

## Likely next steps (not yet done — ask before doing)
1. Re-enable title/location filters or tighten `EXCLUDE_TITLE`.
2. Populate `company_sources.csv` from the Excel master list.
3. Config for target profile/comp + Ollama model.
4. Tests/fixtures for filters, freshness, dedupe; requirements.txt.
5. Handle scoring failures (retry / don't mark seen) and 24h cutoff gaps.
