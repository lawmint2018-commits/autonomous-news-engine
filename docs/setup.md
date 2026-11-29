# Setup — local development

This guide covers a fresh clone on a local machine. Everything here is
free and local; no account, token, or paid service is needed to run the
pipeline locally. The only credential in the whole system (the
Cloudflare API token) is used by the deploy workflow in GitHub Actions,
never locally.

## Prerequisites

- **Python 3.12** (the workflows use `actions/setup-python@v5` with
  `python-version: "3.12"`; the local venv used during development was
  Python 3.12.3). Python 3.11 or earlier is not tested — do not assume
  it works.
- **pip** (ships with Python 3.12).
- **git** (to clone, and to inspect the versioned database history).
- **sqlite3** command-line tool (optional but handy for inspecting
  `data/ane.db`; the code itself uses Python's stdlib `sqlite3`).
- No other system packages. All Python dependencies are pinned in
  `backend/requirements.txt` (runtime) and
  `backend/requirements-test.txt` (test-only: pytest + PyYAML).

## Clone and install

```bash
git clone https://github.com/lawmint2018-commits/autonomous-news-engine.git
cd autonomous-news-engine
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt -r backend/requirements-test.txt
```

Always run the commands in this guide from the repo root with the venv
activated. The code resolves relative paths against the project root
(the directory containing `backend/`), so running from anywhere else
will put the database and `dist/` in the wrong place.

Runtime dependencies (`backend/requirements.txt`, all pinned):

- SQLAlchemy 2.1.9, feedparser 6.0.11, httpx 0.28.1, requests 2.34.2
- trafilatura 2.4.0, readability-lxml 0.9, beautifulsoup4 4.15.0,
  lxml 6.2.0, Pillow 13.0.0

Test-only dependencies (`backend/requirements-test.txt`): pytest 9.2.0,
PyYAML 6.0.1. PyYAML is test-only because the Phase 9 tests validate
the workflow YAML files with `yaml.safe_load`; the runtime never
imports it.

## Creating the SQLite database

The database is `data/ane.db`. It is an ordinary SQLite file, created
by migrations — there is no server and no separate database to install.
Do **not** copy or move a live `data/ane.db` by hand while a cycle is
running; use the backup commands in `docs/maintenance.md` instead.

### Step 1 — migrations

```bash
python -m backend.app.migrate status --db data/ane.db
python -m backend.app.migrate migrate --db data/ane.db
```

- `status` reports the current version, applied and pending migrations
  without changing anything. Safe to run anywhere.
- `migrate` applies pending migrations in filename order, each inside
  its own transaction, and records it in the `schema_migrations` ledger
  in the same transaction. It is idempotent: re-running applies nothing
  and exits 0. Never edit an applied migration; add a new numbered file
  under `backend/migrations/` (`NNNN_description.sql`).

Current migrations:

| File | Contents |
|---|---|
| `0001_initial_schema.sql` | Core tables (sources, articles, jobs, …) |
| `0002_phase4_discovery.sql` | Discovery tables |
| `0003_queue_leases.sql` | Job queue leases |
| `0004_publish_fields.sql` | Publishing fields |

`migrate` also accepts `--target <version>` to stop at a given version.
If no `--db` is given, the path comes from `ANE_DB_PATH` or defaults to
`data/ane.db`.

### Step 2 — seed the source registry

```bash
# Without network verification (recommended for a first local setup):
python -m backend.app.seed_sources --db data/ane.db --no-verify

# With live verification of every feed URL (needs network; slow):
python -m backend.app.seed_sources --db data/ane.db
```

`seed_sources` inserts the 55 sources defined in
`backend/app/seed_sources.py` (matched by slug — re-running updates
existing rows and never creates duplicates). With verification (the
default) it fetches every feed URL and writes the per-feed result to
`data/seed_verification.json` and onto each source row
(`publication_rules.verification`).

**Verification rule — read this before trusting a result:** a feed
that fails from *your* machine is recorded as `unverified_vm` with the
exact error, never as `failed`. A 403, timeout, or DNS failure from one
network is not evidence the feed is dead (the developer VM's egress
proxy 403s on many feeds that are fine elsewhere). Only a real fetch
that returned parseable XML with items marks a source `verified`.
`--report-only` prints the stored verification table without fetching
or seeding:

```bash
python -m backend.app.seed_sources --report-only --db data/ane.db
```

## Running one collection cycle locally

Dry run first — fetch and parse only, writes nothing to the DB (the
jobs and publish steps are skipped in dry-run mode because they are
writes by definition; sitegen still runs, it only reads the DB):

```bash
python -m backend.app.run_cycle --db data/ane.db --dry-run --max-feeds 5
```

Then for real:

```bash
python -m backend.app.run_cycle --db data/ane.db --max-feeds 5
```

What it does, in order (see `backend/app/run_cycle.py`):

1. Migrations (fatal if this fails — exit 1).
2. Monitor — fetch due feeds, discover articles, enqueue `extract` jobs.
3. Jobs — recover stuck jobs, claim and run `extract` jobs (default
   240 s budget).
4. Publish — publish `extracted` articles (default limit 20).
5. Sitegen — regenerate `dist/` from the published articles.
6. Storage/health — writes `data/health.json`, cleans temp files.

The summary is printed as JSON on stdout and written to
`data/last_cycle.json` (next to whichever DB you passed). A failure in
one step never stops the later steps; the exit code stays 0 and the
failure is recorded in the summary (`steps[<name>].status == "failed"`)
and in `system_logs`. Exit 1 means only that the cycle could not start
at all.

Useful flags (all optional; defaults come from settings):

```
--db PATH            SQLite DB (default: ANE_DB_PATH / data/ane.db)
--dry-run            fetch/parse only; jobs and publish skipped
--skip-monitor --skip-jobs --skip-publish --skip-sitegen
--max-feeds N        override max feeds per run (default 50)
--max-jobs N         override max extractions per run (default 8)
--max-seconds S      wall-clock budget for the jobs step (default 240)
--limit N            override max publishes per run (default 20)
```

Individual steps can also be run on their own (these are the same
commands the `manual.yml` workflow uses):

```bash
# Monitor only (no jobs, publish, or sitegen):
python -m backend.app.run_cycle --db data/ane.db --skip-jobs --skip-publish --skip-sitegen --max-feeds 20

# Process the job queue (requeue failed jobs first with --retry-failed):
python -m backend.app.workers.run_jobs --db data/ane.db --retry-failed --max-jobs 20

# Publish extracted articles and regenerate the site:
python -m backend.app.workers.publish_ready --db data/ane.db --out dist --limit 20

# Regenerate the site only:
python -m backend.app.sitegen.build --db data/ane.db --out dist
```

## Running the test suite

```bash
python -m pytest backend/tests -q
```

That is the same command `tests.yml` runs in CI (with both
requirements files installed). All tests use scratch databases under
pytest's `tmp_path` — they never write to the live `data/ane.db`,
except for one Phase 12 test that opens it read-only in dry-run mode.

Live tests (real public feeds/pages) only run when `ANE_RUN_LIVE=1`
is set; otherwise they skip:

```bash
ANE_RUN_LIVE=1 python -m pytest backend/tests -q -p no:cacheprovider
```

The full suite as last verified (Phase 12 fix, 2026-11-29):
**282 passed, 0 failed** (273 Phase 1–12 + 9 fix tests), in ~6.5 minutes
with live tests enabled. Expect the default (non-live) run to be much
faster.

CI also runs a secrets scan after pytest:

```bash
python -m backend.app.security.secrets_scan --root .
```

It fails the build if any file matches a secret pattern. Documented
fake-token test fixtures are allowlisted in `secrets-allowlist.txt` —
if you add a test fixture containing something that looks like a token,
add it to the allowlist (and make sure it is genuinely fake).

## Environment variables

Every setting comes from an environment variable with the `ANE_`
prefix and a default (`backend/app/config.py`). There are no required
variables for local use — a bare `load_settings()` always works. The
only credential in the system (the Cloudflare API token) is **not**
read here at all; it is a GitHub Secret used only by the deploy
workflow.

| Variable | Default | Meaning |
|---|---|---|
| `ANE_DB_PATH` | `data/ane.db` | SQLite database file |
| `ANE_DATA_DIR` | `data` | Directory holding the DB and JSON exports |
| `ANE_IMAGES_DIR` | `storage/images` | Downloaded article images |
| `ANE_DIST_DIR` | `dist` | Site-generator output |
| `ANE_BACKUPS_DIR` | `data/backups` | Snapshot backups |
| `ANE_SITE_URL` | `https://usnews7.com` | Canonical public site URL (no trailing slash) |
| `ANE_PROJECT_NAME` | `USNews7` | Brand name (also the default Pages project name) |
| `ANE_ENVIRONMENT` | `development` | `development` / `production` (log verbosity only) |
| `ANE_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` |
| `ANE_COLLECTION_INTERVAL_MINUTES` | `15` | Cron cadence; also the default per-source re-check interval |
| `ANE_MAX_FEEDS_PER_RUN` | `50` | Feeds fetched per cycle |
| `ANE_MAX_NEW_ARTICLES_PER_RUN` | `8` | New articles discovered per cycle |
| `ANE_MAX_EXTRACTIONS_PER_RUN` | `8` | Full-text extractions per cycle |
| `ANE_MAX_PUBLISH_PER_RUN` | `20` | Articles published per publish run |
| `ANE_MAX_JINA_CALLS_PER_RUN` | `3` | Hard cap on Jina Reader fallback calls per run — never raise without cause |
| `ANE_MAX_REQUESTS_PER_CYCLE` | `500` | Global per-run HTTP request budget |
| `ANE_MIN_SECONDS_BETWEEN_REQUESTS_PER_DOMAIN` | `2.0` | Pacing between fetches to the same domain |
| `ANE_FETCH_CONCURRENCY` | `8` | Cap the future async fetcher must respect (the monitor fetches sequentially today) |
| `ANE_MAX_DEPLOYS_PER_DAY` | `16` | Guardrail under the 500/month Pages cap |
| `ANE_HD_MIN_WIDTH` | `1130` | Minimum true image width (px) for a republished image |
| `ANE_MIN_WORD_COUNT` | `200` | Minimum cleaned words for a full-text article |
| `ANE_MAX_IMAGE_WIDTH_PX` | `1200` | Downloaded images resized down to at most this width |
| `ANE_IMAGE_JPEG_QUALITY` | `80` | JPEG quality for resized images |
| `ANE_FEED_TIMEOUT_S` | `20.0` | Feed fetch timeout |
| `ANE_PAGE_TIMEOUT_S` | `25.0` | Article page fetch timeout |
| `ANE_IMAGE_TIMEOUT_S` | `15.0` | Image download timeout |
| `ANE_JINA_PACING_S` | `20.0` | Minimum seconds between Jina Reader calls |
| `ANE_JINA_BACKOFF_S` | `90.0` | Backoff after a Jina 429 |
| `ANE_MAX_RETRIES` | `3` | Retries for a transient fetch failure |
| `ANE_RETRY_BACKOFF_S` | `5.0` | Base seconds between retries |
| `ANE_SQLITE_BUSY_TIMEOUT_MS` | `30000` | How long a writer waits for a DB lock |
| `ANE_DISK_FREE_WARN_MB` | `500` | Warn in `system_logs` below this free disk |
| `ANE_LEASE_HEARTBEAT_SECONDS` | `60` | Lease-renewal interval for the job worker |
| `ANE_WORKER_USER_AGENT` | `USNews7-Extractor/1.0 (usnews7.com)` | Agent for article-page fetches |
| `ANE_FEED_USER_AGENT` | `USNews7-feed-reader/1.0 (+https://usnews7.com)` | Agent for feed fetches |
| `ANE_BROWSER_USER_AGENT` | Chrome 120 on Linux | Full browser agent, only where a site blocks the worker agent |
| `ANE_JINA_USER_AGENT` | `curl/8.5.0` | Agent for Jina Reader calls |
| `ANE_RUN_LIVE` | unset | `1` = run live tests against real feeds/pages |

Invalid values fail loudly at startup (`load_settings()` raises
`ValueError`): a non-integer for an int setting, an out-of-range value,
a `SITE_URL` without `://` or with a trailing slash. Relative paths
are resolved against the project root.
