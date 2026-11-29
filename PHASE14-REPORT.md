# Phase 14 Report — Documentation

**Date:** 2026-11-29 · **Status:** COMPLETE

Phase 14 wrote the project's documentation set: a repo README plus
four guides under `docs/`. Every command, file path, schedule, limit,
and count in these docs was checked against the actual code and
workflow files in this tree before writing; nothing was invented.
No secrets, tokens, or personal data appear in any of them. No code
was changed, `data/ane.db` was not touched, and nothing was committed
or pushed.

## Files written

| File | Lines | Grounded in |
|---|---|---|
| `README.md` | 236 | `backend/app/run_cycle.py` (5-step cycle, isolation rule, exit codes), `backend/app/config.py` (defaults: 50 feeds, 8 extractions, 20 publishes, 500 requests/cycle, 3 Jina calls, 240 s jobs budget), `.github/workflows/collect.yml` (`*/15`, `ane-collect`, `[skip ci]`, rebase+retry), `.github/workflows/deploy.yml` (`0 */2`, `ane-deploy`, hash change detection), `scripts/cf_pages_deploy.py` (project `usnews7`, empty-deploy refusal), `backend/app/seed_sources.py` (55 sources, Mode A/B permissions), `backend/app/config.py` (200-word gate, 1,130 px HD gate, 1,200 px resize), PHASE1-ASSESSMENT.md (public-repo decision D1, 500/month cap, ~11,500–12,600 min/month), PHASE12-FIX-REPORT.md (282/282 tests), PHASE12-REPORT.md §5/§8 (35 verified / 20 `unverified_vm`, 7 wrong-URL feeds) |
| `docs/setup.md` | 263 | `backend/app/migrate.py` (CLI `status`/`migrate`, `NNNN_description.sql`, `schema_migrations` ledger, idempotency, `--target`), `backend/migrations/0001–0004` (filenames), `backend/app/seed_sources.py` (`--no-verify`, `--report-only`, `unverified_vm` rule, idempotent by slug), `backend/app/run_cycle.py` (all flags: `--dry-run`, `--skip-*`, `--max-feeds`, `--max-jobs`, `--max-seconds`, `--limit`; `data/last_cycle.json`), `backend/app/workers/run_jobs.py` (`--retry-failed`, `--max-jobs`), `backend/app/workers/publish_ready.py` (`--out`, `--limit`), `backend/app/sitegen/build.py` (`--db`, `--out`), `backend/requirements.txt` + `backend/requirements-test.txt` (pinned versions), `backend/app/config.py` (full `ANE_*` variable table and defaults), PHASE12-FIX-REPORT.md (282 passed, `ANE_RUN_LIVE=1` full-suite command), `.github/workflows/tests.yml` (pytest + secrets scan) |
| `docs/deployment.md` | 246 | PHASE1-ASSESSMENT.md (repo `lawmint2018-commits/autonomous-news-engine`, public decision D1, 2,000 vs ~11,500 min/month, 500 builds/month), `.github/workflows/collect.yml` (schedule, concurrency, commit-back, `[skip ci]`, `fetch-depth: 0`), `.github/workflows/deploy.yml` (schedule, hash vs `data/last_deploy_hash.txt`, `data/last_deploy.json`, env names), `.github/workflows/tests.yml` (push/PR, `ane-tests`, secrets scan), `.github/workflows/backup.yml` (Sundays 03:00 UTC, 90-day artifact), `.github/workflows/manual.yml` (all 7 operations and their exact commands), `scripts/cf_pages_deploy.py` (env-only credentials, project auto-create with `production_branch: main`, hash scheme, `EMPTY_DEPLOY_REFUSED`, result JSON), `backend/app/config.py` (`ANE_SITE_URL` default `https://usnews7.com`, `ANE_MAX_DEPLOYS_PER_DAY` 16) |
| `docs/maintenance.md` | 308 | `backend/app/run_cycle.py` (`data/last_cycle.json` fields, `data/health.json`, step-isolation), `backend/app/services/monitoring.py` (`last_cycle.json`/`last_deploy.json` health inputs), `backend/app/verify_unverified.py` + PHASE12-REPORT.md §5 (the 20 `unverified_vm` sources with per-source pass-2 errors; error mix 7×404, 6×403, 2× transport 403, 1×401, 2× disconnect, 1× timeout, 1× HTTP 200 non-XML; 0 verified in pass 2; the 7 clean 404s: USGS, HUD, EPA, FTC, FBI, European Parliament, Wikinews), `backend/app/services/source_manager.py` (`--toggle-source`, `--test-feed`, `add_source`/`update_source`/`delete_source` rules incl. delete refusal when articles exist), `backend/app/services/backup_manager.py` (backup/verify/rotate/restore CLI, 7 daily + 4 weekly retention, sqlite3 backup API, `backups.json` manifest), `.github/workflows/backup.yml` (90-day retention, artifact name) |
| `docs/recovery.md` | 319 | `backend/app/run_cycle.py` (exit 0 with step failures vs exit 1 on start failure; `system_logs` component `run_cycle`), `.github/workflows/collect.yml` / `deploy.yml` / `manual.yml` (rebase + one push retry, concurrency groups `ane-collect`/`ane-deploy`, `cancel-in-progress: false`), `scripts/cf_pages_deploy.py` (error names `EMPTY_DEPLOY_REFUSED`, `UPLOAD_FAILED`, `UPSERT_FAILED`, `DEPLOYMENT_FAILED`; missing-env messages; project auto-create), `backend/app/services/backup_manager.py` (restore/verify CLI; snapshot filename `ane-<YYYYMMDD-HHMMSS>.db`), `backend/app/migrate.py` (failed migration rolls back, no version recorded), `backend/app/config.py` (`ANE_SQLITE_BUSY_TIMEOUT_MS` 30,000), `docs/deployment.md` §5 (domain re-attach is a dashboard step, not code) |

**Total: 1,372 lines across 5 files.**

## Grounding notes (what was deliberately not claimed)

- **Repo existence:** the local tree has no `.git` directory, so the
  docs name the repo as decided in PHASE1-ASSESSMENT.md
  (`lawmint2018-commits/autonomous-news-engine`, public, owner decision
  D1) and tell the reader how to add the remote — they do not assert a
  local remote already exists.
- **Runner re-check:** the 20 `unverified_vm` sources and the 7
  wrong-URL feeds are reported exactly as in PHASE12-REPORT.md §5
  (two VM passes; 0 verified in pass 2). The docs state throughout
  that only a GitHub Actions runner result is authoritative, and that
  no source may be marked `failed` from a VM check — per
  `backend/app/seed_sources.py` and `backend/app/verify_unverified.py`.
- **Repo loss (§5 of recovery):** the docs state honestly that if no
  clone exists anywhere, the code has no other copy in this project,
  and that snapshot artifacts are reachable only while the repo
  exists (90-day retention) — no backup location was invented.
- **Deployment state:** Phase 13 (repo creation, first live
  collect/deploy, custom-domain re-attach) was in progress when these
  docs were written; the docs describe the mechanisms as built in
  Phase 9 (`deploy.yml`, `cf_pages_deploy.py`) and mark the domain
  re-attach as Phase 13 work, not as already done.
- **Counts verified from code:** 55 sources in the seed registry (35
  verified / 20 `unverified_vm` per PHASE12-REPORT.md §5); 4 migration
  files; 5 workflows; 282/282 tests (PHASE12-FIX-REPORT.md).
