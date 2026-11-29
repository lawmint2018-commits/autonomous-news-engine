# Autonomous News Engine — USNews7

A zero-budget, fully automated news aggregation and publishing backend.
It collects public RSS/Atom feeds every 15 minutes, extracts full article
text (where the source's licence allows it), and publishes a static news
site to Cloudflare Pages under the brand **USNews7** at
**https://usnews7.com**.

This is a new build, not a restore of the earlier USNews7 system
(owner decision D2, 2026-11-29).

## What it does

1. **Collect** — fetch due RSS/Atom feeds, discover new articles, enqueue
   extraction jobs (Phase 3 monitor, Phase 7 queue).
2. **Extract** — fetch each article page and pull out the full text and
   an image, respecting per-source permissions (Phase 5 extraction,
   Phase 6 image validation).
3. **Publish** — publish extracted articles that pass the quality gates
   (Phase 8 publishing engine).
4. **Generate** — build a deterministic static site (homepage, category
   pages, article pages, sitemap, robots.txt) from the database
   (Phase 8 site generator).
5. **Deploy** — upload the built site to Cloudflare Pages on a batched
   2-hour schedule (Phase 9 deploy workflow).

There is no live server. The site is static files; the "backend" is a
SQLite database (`data/ane.db`) that lives in this repo, updated by
GitHub Actions runs. There is no public admin endpoint — admin work is
done through GitHub Actions manual runs (see `docs/maintenance.md`).

## Architecture in brief

```
public RSS/Atom feeds
        |
        v
GitHub Actions: collect.yml  (every 15 min)
  backend/app/run_cycle.py
    1. migrate          (backend/app/migrate.py, backend/migrations/0001-0004)
    2. monitor          (backend/app/services/feed_monitor.py)
    3. jobs / extract   (backend/app/workers/run_jobs.py)
    4. publish          (backend/app/workers/publish_ready.py)
    5. sitegen          (backend/app/sitegen/build.py -> dist/)
        |
        +-- commits data/ane.db, data/last_cycle.json, storage/images
            back to the repo  ("the repo IS the datastore")
        |
        v
GitHub Actions: deploy.yml  (every 2 hours, only when dist/ changed)
  scripts/cf_pages_deploy.py  ->  Cloudflare Pages project "usnews7"
        |
        v
https://usnews7.com  (custom domain)  /  https://usnews7.pages.dev
```

Supporting workflows: `tests.yml` (pytest on every push/PR),
`backup.yml` (weekly SQLite snapshot artifact), `manual.yml`
(admin operations by hand).

Key modules:

| Area | Code |
|---|---|
| Settings (all `ANE_*` env vars) | `backend/app/config.py` |
| Database / models | `backend/app/database.py`, `backend/app/models.py` |
| Migrations | `backend/app/migrate.py`, `backend/migrations/` |
| Source registry (55 sources) | `backend/app/seed_sources.py` |
| Feed fetch / parse | `backend/app/services/feed_fetcher.py`, `feed_parser.py` |
| Monitor / discovery | `backend/app/services/feed_monitor.py`, `article_discovery.py` |
| Extraction | `backend/app/services/article_extractor.py`, `backend/worker/` (salvaged worker) |
| Images | `backend/app/services/image_*.py` |
| Queue / leases | `backend/app/workers/run_jobs.py`, `backend/app/services/queue_manager.py` |
| Publishing | `backend/app/services/publishing_engine.py` |
| Site generation | `backend/app/sitegen/build.py`, `dashboard.py` |
| Backups | `backend/app/services/backup_manager.py` |
| Security (secrets scan, validation) | `backend/app/security/` |

## Publication modes (per source, recorded honestly)

- **Mode A — full text allowed.** US federal government / public-domain
  sources, and Creative Commons sources whose licence allows verbatim
  republication with attribution. Full article text is published on
  usnews7.com.
- **Mode B — headline + excerpt + link-out only.** Commercial publishers.
  Never full text; images are measured, never republished.

Permissions live on each source row (`permission_full_text`,
`permission_images`, `permission_basis`) and in `SourcePermission`
audit rows. The seed registry sets them per source; see
`backend/app/seed_sources.py`.

## Quality gates

- Full-text articles need **≥ 200 cleaned words** (`ANE_MIN_WORD_COUNT`,
  default 200).
- A republished article image must measure **≥ 1,130 px wide** in true
  pixels (Pillow-measured; claimed dimensions are never trusted)
  (`ANE_HD_MIN_WIDTH`, default 1130). Downloaded images are resized to
  at most 1,200 px wide, JPEG quality 80.
- Deduplication by `(source_id, canonical_url)` plus content
  fingerprint; re-fetches update headlines in place rather than
  duplicating articles.

## Zero-budget constraints

- **GitHub repo is public.** A private repo gets 2,000 free Actions
  minutes/month; the pipeline needs ~11,500–12,600 min/month
  (2,880 collection runs × ~4 min, plus deploys), so it would stop
  around day 5. A public repo has unlimited free Linux Actions
  minutes (Phase 1 assessment, owner decision D1, 2026-11-29).
  Consequence: code, the article database, and images are publicly
  readable — so **no secrets, no tokens, no personal data may ever be
  committed**. CI enforces this with a secrets scan
  (`backend/app/security/secrets_scan.py`, allowlist in
  `secrets-allowlist.txt`).
- **Cloudflare Pages free tier: 500 builds/deploys per month.**
  Deploying on every 15-minute cycle would need ~2,880/month. Deploys
  are therefore batched every 2 hours (12/day scheduled = 360/month),
  and a deploy is skipped entirely when the generated site has not
  changed since the last deploy. A published article goes live within
  ~2 hours of readiness — that freshness cost is the deliberate
  trade-off (Phase 1 decision).
- **No paid services anywhere.** Feeds are public; extraction is local
  (trafilatura/readability); the only third-party fallback is the free,
  rate-limited Jina Reader, capped at 3 calls per run and never a
  dependency.

## The 15-minute collect cycle

`collect.yml` runs on `*/15 * * * *` (plus manual dispatch). One run:

1. Checks out the repo with full history (`fetch-depth: 0` — the
   commit-back rebases onto upstream).
2. Installs `backend/requirements.txt` (pip cache keyed on it).
3. Runs `python -m backend.app.run_cycle --db data/ane.db --max-feeds 50`.
   The cycle runs migrations, monitor, jobs, publish, and sitegen in
   order. **A failure in one step never stops the later steps** — it is
   recorded in the summary and in `system_logs`, and the exit code
   stays 0. Exit 1 means only that the cycle could not start at all
   (migrations failed, settings invalid, DB unopenable).
4. Commits `data/` and `storage/images` back with `[skip ci]` (so the
   commit does not trigger a CI run), with one rebase-and-retry on a
   push conflict.

Runs serialize through concurrency group `ane-collect`
(`cancel-in-progress: false`): two writers on the same SQLite file
would corrupt the commit-back, so overlap is forbidden, not merely
unlikely. Manual admin runs share the same group. A missed or delayed
cycle loses nothing — the monitor resumes from each source's
`last_checked_at`, and stuck jobs from a killed run are recovered by
the next run's lease recovery.

Per-run budgets (defaults in `backend/app/config.py`): at most 50
feeds, 8 new articles discovered, 8 extractions, 20 publishes, 500
HTTP requests total per cycle, 3 Jina calls, jobs step capped at
240 seconds. Workflow timeout is 15 minutes.

## The 2-hour batched deploy

`deploy.yml` runs on `0 */2 * * *` (plus manual dispatch):

1. Migrates the DB, regenerates the site
   (`python -m backend.app.sitegen.build --db data/ane.db --out dist`).
2. Hashes `dist/` (SHA-256 over every file) and compares it with
   `data/last_deploy_hash.txt`. Unchanged → no deploy is consumed.
3. Changed → `scripts/cf_pages_deploy.py --project usnews7 --site-dir dist
   --result data/last_deploy.json` (direct-upload API; creates the
   Pages project if missing; refuses an empty deploy or one without
   `/index.html`).
4. Commits the new hash and deploy record back (`[skip ci]`).

Deploys serialize through concurrency group `ane-deploy`.

## Quickstart (fresh clone)

Requires Python 3.12. See `docs/setup.md` for the full setup guide.

```bash
git clone https://github.com/lawmint2018-commits/autonomous-news-engine.git
cd autonomous-news-engine
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r backend/requirements.txt -r backend/requirements-test.txt

# Create the database: migrations + source registry (no network verification)
python -m backend.app.migrate migrate --db data/ane.db
python -m backend.app.seed_sources --db data/ane.db --no-verify

# One collection cycle (dry run first: fetch/parse only, writes nothing)
python -m backend.app.run_cycle --db data/ane.db --dry-run --max-feeds 5
# Then for real:
python -m backend.app.run_cycle --db data/ane.db --max-feeds 5

# Build the site locally
python -m backend.app.sitegen.build --db data/ane.db --out dist

# Run the tests
python -m pytest backend/tests -q
```

## Documentation

- `docs/setup.md` — prerequisites, local setup, DB creation, running a
  cycle and the tests, environment variables.
- `docs/deployment.md` — GitHub repo setup, the two required repo
  settings, the five workflows, Cloudflare Pages, the custom domain,
  the 500-deploys/month cap.
- `docs/maintenance.md` — daily/weekly checks, reading Actions logs,
  source health (including the 20 `unverified_vm` sources and the
  7 wrong-URL feeds), adding/removing a source, rotating the
  Cloudflare token, backups.
- `docs/recovery.md` — what to do when a collect run fails, the DB
  commit-back conflicts, a deploy fails or the site goes stale, the
  Pages project is deleted, the repo is lost, or the Cloudflare token
  is revoked.

## Status

Phases 1–12 complete (2026-11-29). Full test suite: **282/282 passed**
(273 Phase 1–12 tests + 9 fix tests), run with
`ANE_RUN_LIVE=1 pytest backend/tests/ -q -p no:cacheprovider`
(PHASE12-FIX-REPORT.md). Phase 13 (deployment: repo creation, first
live collect/deploy, custom-domain re-attach) is in progress; Phase 14
is this documentation.

Known open items (from PHASE12-REPORT.md §8, not hidden):

- **20 sources are `unverified_vm`** (35 verified / 20 unverified of 55):
  they failed verification from the developer VM only. The definitive
  re-check must come from a GitHub Actions runner — a VM 403/timeout
  proves nothing about a feed.
- **7 of those 404 cleanly** (USGS, HUD, EPA, FTC, FBI, European
  Parliament, Wikinews) — their feed URLs are probably wrong and should
  be corrected or replaced once the runner check confirms it.
- The admin-route verification and the live indexing check are still
  outstanding (Phase 13 work).
