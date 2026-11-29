# Deployment — GitHub Actions + Cloudflare Pages

The whole production system is two things: this repo on GitHub, and a
Cloudflare Pages project. There is no server to provision, no database
service, and nothing to pay for.

## 1. GitHub repo setup

- **Repo:** `lawmint2018-commits/autonomous-news-engine` (owner decision
  D1, 2026-11-29 — the owner tapped **Public repo**).
- **Visibility must be Public.** A private repo gets 2,000 free Actions
  minutes/month; the pipeline needs ~11,500–12,600 min/month (2,880
  collection runs × ~4 min, plus deploys), so a private repo would stop
  around day 5. A public repo has unlimited free Linux Actions minutes
  (Phase 1 assessment §4). Consequence: everything committed is
  publicly readable — never commit a secret, a token, or personal data.
  CI enforces this with the secrets scan in `tests.yml`.
- **Default branch:** `main`. The deploy script records deployments
  against branch `main`, and the Pages project is created with
  `production_branch: main`.
- **GitHub account:** the repo lives under `lawmint2018-commits`
  (the owner's commits account). Do not create or operate it under a
  different account.

To point a local clone at the repo (if your clone has no remote yet):

```bash
git remote add origin https://github.com/lawmint2018-commits/autonomous-news-engine.git
git push -u origin main
```

## 2. The two required repo settings

Only two values are needed, and neither is code. Set them in the repo
on GitHub under **Settings → Secrets and variables → Actions**.
Never put either value in a file, a commit, a log, or a chat message.

### `CLOUDFLARE_API_TOKEN` — a repository **Secret**

- **What it is:** a Cloudflare API token with the **Pages:Edit** scope,
  created in the Cloudflare dashboard (My Profile → API Tokens →
  Create Token). It authorises the deploy workflow to create/update the
  Pages project and upload deployments.
- **Where it goes:** repo **Secrets** (not Variables) — secrets are
  masked in logs and are not readable via the API after creation.
- **How it is used:** only `deploy.yml` reads it, as
  `${{ secrets.CLOUDFLARE_API_TOKEN }}`, passed as the
  `CLOUDFLARE_API_TOKEN` environment variable to
  `scripts/cf_pages_deploy.py`. No other workflow uses any secret at
  all — collection needs no credential (feeds are public).
- **How the script treats it:** `scripts/cf_pages_deploy.py` reads it
  from the environment only, fails with a clear message and makes no
  network call when it is unset, and never prints it.

### `CF_ACCOUNT_ID` — a repository **Variable**

- **What it is:** the Cloudflare account ID that owns the Pages
  project (found in the Cloudflare dashboard URL / account overview).
  It is an identifier, not a credential, which is why it lives in
  Variables rather than Secrets.
- **Where it goes:** repo **Variables** (not Secrets).
- **How it is used:** only `deploy.yml`, as `${{ vars.CF_ACCOUNT_ID }}`,
  passed as the `CF_ACCOUNT_ID` environment variable to the same
  script. The script likewise fails clearly before any network call
  when it is unset.

If either is missing or wrong, the deploy step fails with a clear
message (`CLOUDFLARE_API_TOKEN is not set` / `CF_ACCOUNT_ID is not
set`, or a Cloudflare API error body) and nothing is deployed. The
site keeps serving the previous deployment — a failed deploy never
takes the site down.

## 3. The five workflows

All five live in `.github/workflows/`. All run on `ubuntu-latest`,
Python 3.12, with a 15-minute job timeout, and all install
`backend/requirements.txt` from a pip cache keyed on that file.

| Workflow | Trigger | Concurrency | Permissions | What it does |
|---|---|---|---|---|
| `collect.yml` | Every 15 min (`*/15 * * * *`), or manual dispatch | `ane-collect`, no cancel | `contents: write` | One full cycle (`run_cycle`), then commits `data/` + `storage/images` back with `[skip ci]` |
| `deploy.yml` | Every 2 hours (`0 */2 * * *`), or manual dispatch | `ane-deploy`, no cancel | `contents: write` | Regenerates the site, deploys to Pages only if `dist/` changed, commits the deploy hash + record |
| `tests.yml` | Every push and pull request | `ane-tests`, cancel-in-progress | `contents: read` | `pytest backend/tests -q`, then the secrets scan |
| `backup.yml` | Sundays 03:00 UTC, or manual dispatch | `ane-backup`, no cancel | `contents: read`, `actions: write` | SQLite snapshot backup + verify, uploaded as a 90-day artifact |
| `manual.yml` | Manual dispatch only | `ane-collect` (shared with collect), no cancel | `contents: write` | Admin operations (see below) |

### collect.yml — the 15-minute cycle

Runs `python -m backend.app.run_cycle --db data/ane.db --max-feeds 50`
(manual dispatch adds `--dry-run` and a `--max-feeds` override).
Then, only when something changed:

```bash
git add data storage/images
git commit -m "collect: cycle <UTC timestamp> [skip ci]"
git pull --rebase
git push || (git pull --rebase && git push)
```

- `[skip ci]` is load-bearing: without it, every 15-minute commit-back
  would trigger `tests.yml`.
- Full checkout (`fetch-depth: 0`) is load-bearing: the DB is versioned,
  so the run needs full history to rebase before pushing.
- One push retry on conflict; if the retry also fails the step fails
  loudly, but nothing is lost — collection is idempotent (dedup by
  `(source_id, canonical_url)` + fingerprint) and the next run
  re-derives the same articles from the feeds.
- GitHub may delay a scheduled run by minutes under load; "every 15
  minutes" means *scheduled* every 15 minutes, with occasional drift.

### deploy.yml — the batched deploy

1. `python -m backend.app.migrate migrate --db data/ane.db`
2. `python -m backend.app.sitegen.build --db data/ane.db --out dist`
3. SHA-256 hash of `dist/` compared with `data/last_deploy_hash.txt`.
   Unchanged → `no changes, skipping deploy`, no Pages deploy consumed.
4. Changed →
   `python3 scripts/cf_pages_deploy.py --project usnews7 --site-dir dist --result data/last_deploy.json`
   with `CLOUDFLARE_API_TOKEN` and `CF_ACCOUNT_ID` from the repo
   settings.
5. The new hash is written to `data/last_deploy_hash.txt` and committed
   with `data/last_deploy.json` (`deploy: usnews7 <timestamp> [skip ci]`).

The site generator is deterministic (same DB → byte-identical output),
so the hash comparison is a reliable "did anything change" signal.

### tests.yml — CI

`pip install -r backend/requirements.txt -r backend/requirements-test.txt`,
then `python -m pytest backend/tests -q`, then
`python -m backend.app.security.secrets_scan --root .`. Any failure
fails the build. Bot commit-backs carry `[skip ci]`, so the 15-minute
cycle does not burn a CI run; a human push always runs CI. Tests are
all local (tmp databases, stub feeds, mocked HTTP) — no network calls,
no secrets.

### backup.yml — weekly snapshot

`python -m backend.app.services.backup_manager backup --db data/ane.db --dir data/backups`,
then `verify --dir data/backups --latest`, then uploads
`data/backups/*.db` + `data/backups/backups.json` as an artifact named
`ane-backup-<run number>` with **90-day retention**. The snapshot is
made with the sqlite3 backup API (never a raw file copy of a live DB)
and is **not** committed to the repo — the primary backup is already
the versioned database in git history. See `docs/maintenance.md`.

### manual.yml — admin operations

Dispatched by hand from **Actions → Manual operations → Run workflow**.
One `operation` input (a choice), plus `limit`, `source_id`, and
`article_id` inputs as needed. It shares the `ane-collect` concurrency
group with `collect.yml`, so a manual run waits its turn instead of
racing a cycle — one writer on the versioned DB, always.

| Operation | Runs | `limit` means |
|---|---|---|
| `fetch_now` | `run_cycle --skip-jobs --skip-publish --skip-sitegen --max-feeds <limit>` | max feeds to check now |
| `retry_failed_jobs` | `run_jobs --retry-failed --max-jobs <limit>` | max jobs to process |
| `requeue_review` | `publish_ready --db data/ane.db --out dist --limit <limit>` | max articles to publish |
| `rebuild_site` | `sitegen.build --db data/ane.db --out dist` | ignored (changes only `dist/`, which is not committed — the next scheduled deploy picks it up) |
| `toggle_source` | `source_manager --toggle-source <source_id>` | ignored |
| `test_feed` | `source_manager --test-feed <source_id> --result data/last_feed_test.json` | ignored |
| `unpublish_article` | `publishing_engine --unpublish <article_id> --out dist` | ignored |

There is no live admin endpoint to secure: every operation is a
`workflow_dispatch` run authenticated by GitHub (owner-only). The
Phase 10 admin dashboard links to these runs.

## 4. Cloudflare Pages project `usnews7`

- **Project name:** `usnews7` (hardcoded in `deploy.yml` and the
  default `--project` of `scripts/cf_pages_deploy.py`).
- **Creation:** the deploy script creates the project itself when it
  does not exist yet (GET the project; on failure, POST it with
  `production_branch: main`). You do not need to create it by hand for
  a first deploy — but the repo settings in §2 must exist first, or
  the script fails before any network call.
- **Deploy method:** direct upload via the Cloudflare API
  (`scripts/cf_pages_deploy.py`, stdlib-only — it re-implements the
  direct-upload flow because the connector helper it mirrors lives on
  the developer VM, not in the repo). Flow: get project → get upload
  JWT → hash every file (`sha256(base64 + ext)[:32]`) → `check-missing`
  → upload only missing assets → `upsert-hashes` → create the
  deployment. It **refuses an empty deploy or one without
  `/index.html`** — an empty manifest once 404'd the whole old site
  (2026-11-27 lesson, carried over here).
- **Output:** on success it prints `LIVE_URL`, `SUBDOMAIN`
  (`https://usnews7.pages.dev`), and `DEPLOYMENT_ID`, and writes
  `{"url", "id", "project", "deployed_at"}` to `data/last_deploy.json`.
  Exit 0 on success, 1 on any failure (Cloudflare error body printed,
  truncated).

## 5. Re-attaching the usnews7.com custom domain

The Pages project is fresh; the custom domain re-attach is Phase 13
work and happens in the Cloudflare dashboard, not in code:

1. In Cloudflare: **Workers & Pages → usnews7 → Custom domains →
   Set up a custom domain → `usnews7.com`** (and `www.usnews7.com`
   if wanted).
2. Cloudflare issues the DNS records for the domain. If the domain's
   DNS is already on Cloudflare, the records are added automatically;
   if DNS lives elsewhere, add the records Cloudflare shows you at
   your DNS provider.
3. Wait for the domain to show **Active** in the Pages project, then
   verify in a fresh browser session (not a cached one) that
   `https://usnews7.com` serves the new site — check the newest
   article's date, not just that the homepage loads.
4. The site generator already uses `https://usnews7.com` as the
   canonical URL (`ANE_SITE_URL` default), so article URLs are
   `https://usnews7.com/article/<slug>/` and the sitemap points there
   from the first deploy.

Do not change `ANE_SITE_URL` or the `--site-url` default unless the
domain actually changes — the sitemap, robots.txt, and article
canonical URLs all derive from it.

## 6. The 500-deploys/month cap and why deploys are batched

Cloudflare Pages free tier allows **500 builds/deploys per month**
(verified in the Phase 1 assessment). The pipeline collects every 15
minutes:

- 96 cycles/day × 30 days = **2,880 cycles/month**. Deploying on every
  cycle would need ~2,880 deploys/month and blow the cap in days.
- Batched every 2 hours: 12 scheduled deploys/day = **360/month**,
  well under the cap even with a few manual dispatches — and a deploy
  is skipped entirely when `dist/` has not changed, so quiet periods
  cost nothing.
- The freshness cost is honest and deliberate: a published article
  goes live within ~2 hours of readiness, not within 15 minutes.
  Collection still runs every 15 minutes, so nothing is lost — it is
  queued in the repo and ships on the next 2-hour deploy.

Guardrails, in order of strength:

1. The `deploy.yml` schedule itself (`0 */2 * * *`).
2. The change-detection hash — no-op deploys are never consumed.
3. `ANE_MAX_DEPLOYS_PER_DAY` (default 16) — a settings-level guardrail
   under the monthly cap.

If the cap is ever hit, Cloudflare rejects further deploys until the
monthly window resets; collection keeps running and committing to the
repo, and the backlog deploys on the next successful run. Never
"fix" a cap hit by deploying more often — lengthen the batch interval
instead.
