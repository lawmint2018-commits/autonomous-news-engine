# Maintenance — daily / weekly checks and routine operations

## Daily checks (a few minutes)

### 1. Is collection running?

**Actions → Collect.** The workflow is scheduled every 15 minutes, so
there should be a run roughly every 15 minutes during the day (GitHub
may delay a scheduled run by minutes under load — drift is normal,
silence is not).

- A green run = the cycle ran. Step failures inside a cycle do **not**
  fail the run (the cycle records them and continues), so also check
  the run's output.
- A red run = the cycle could not start (exit 1) or the commit-back
  failed. See `docs/recovery.md`.

### 2. Did the last cycle actually find and publish anything?

Open the latest Collect run's log and look at the printed JSON summary
(also committed to the repo as `data/last_cycle.json`). The fields to
watch:

| Field | Healthy | Worrying |
|---|---|---|
| `sources_checked` | > 0, roughly up to 50 | 0, or stuck at the same number for many runs |
| `sources_failed` | small, varies | climbing run after run |
| `discovered` | > 0 most runs | 0 for many consecutive runs (see "drought" below) |
| `published` | > 0 when there is fresh material | 0 for a long stretch while `discovered` > 0 |
| `steps.<name>.status` | `ok` (or `skipped` for a deliberate skip) | `failed` — read `errors.<name>` |
| `health` | `scheduler.ok: true`, `publishing.ok: true` | either `false` — see `data/health.json` |

`data/health.json` is written by every cycle (scheduler freshness from
`data/last_cycle.json`, publishing totals, last deploy from
`data/last_deploy.json`). A cycle that reports `storage.ok: false`
means free disk on the runner fell below `ANE_DISK_FREE_WARN_MB`
(default 500 MB) — it is logged in `system_logs`, not fatal.

### 3. Is the site fresh?

Open `https://usnews7.com` in a fresh session and check the **newest
article's date**, not just that the homepage loads. The deploy workflow
runs every 2 hours, so a published article goes live within ~2 hours
of readiness. If the newest article is many hours old while collection
runs are green, the gap is in publish or deploy, not collection:

1. `data/last_cycle.json` → was anything `published` recently?
2. **Actions → Deploy** → did the last run say `no changes, skipping
   deploy` (nothing new to ship — fine) or did it deploy?
3. `data/last_deploy.json` → what is the last deployment's `url`,
   `id`, and `deployed_at`?

A "drought" (no new articles for hours) with green runs is usually a
supply problem — feeds going quiet, or fresh items stuck in review —
not a broken pipeline. Do not "fix" it by re-running the same cycle
louder; check `sources_failed` and the review queue first.

## Weekly checks

- **Actions → Backup** (Sundays 03:00 UTC): one green run, artifact
  `ane-backup-<run number>` present, containing the `.db` snapshot and
  `backups.json`. See "Backups" below.
- **Actions → Tests**: green on the latest push. A red CI run blocks
  nothing in production (collection and deploy do not depend on it),
  but do not let it sit — it is the only gate on code quality.
- **Deploy count**: roughly 12 scheduled deploys/day, fewer when the
  site is unchanged. If manual dispatches push the month far past
  ~360, stop dispatching deploys by hand (see the 500/month cap in
  `docs/deployment.md` §6).
- **Disk / repo size**: the versioned `data/ane.db` grows with every
  cycle commit. If the repo gets unwieldy, that is a design discussion
  (pruning old article rows), not something to fix by deleting history.

## Reading Actions logs

- **Actions tab → workflow → run → job → step.** Each workflow's
  steps are named after what they do (`Run one full collection cycle`,
  `Deploy to Cloudflare Pages (only when changed)`, …).
- **Collect run output** is the `run_cycle` JSON summary — the whole
  state of one cycle on one screen.
- **Deploy run output** includes the `dist` hash line
  (`dist hash: … changed=true/false`), the deploy script's
  `LIVE_URL` / `SUBDOMAIN` / `DEPLOYMENT_ID` lines when it deploys, or
  `no changes, skipping deploy`.
- **Failed steps print the error.** The deploy script prints the
  Cloudflare error body (truncated); the cycle prints step errors in
  `errors.<step>`.
- **Do not paste secrets from logs anywhere.** The token is masked by
  Actions; if you ever see a real token value in a log, rotate it
  immediately (see "Rotating the Cloudflare token") and treat the log
  as compromised.

## Source health: the 20 `unverified_vm` sources and the 7 wrong-URL feeds

The registry holds **55 sources: 35 verified, 20 `unverified_vm`**
(PHASE12-REPORT.md §5, two VM passes, 2026-11-29). This is the single
most misunderstood state in the system, so the rule is stated flatly:

> **A VM failure is recorded, never a verdict.** A feed that 403s,
> times out, or fails DNS from one network — in particular from the
> developer VM, whose egress proxy 403s on many feeds — is **not**
> evidence the feed is dead. No source is ever marked `failed` from a
> VM check. The definitive re-check comes from a GitHub Actions
> runner only.

### The 20 `unverified_vm` sources (pass 2, 2026-11-29)

| Source | Pass-2 result |
|---|---|
| Reuters World | HTTP 401 |
| AP Top News | transport error (incomplete chunked read) |
| CNN Top Stories | transport error (server disconnected) |
| France 24 | transport 403 |
| Euronews | transport 403 |
| Politico | HTTP 403 (VM egress) |
| USA Today | HTTP 200 but no items (bot-wall HTML, not a feed) |
| US State Dept | HTTP 403 (VM egress) |
| NIH News Releases | HTTP 403 (VM egress) |
| USGS News | **HTTP 404** |
| US Dept of Labor | HTTP 403 (VM egress) |
| US Treasury | timeout after 3 attempts |
| HHS News | HTTP 403 (VM egress) |
| USDA News | HTTP 403 (VM egress) |
| HUD Press Releases | **HTTP 404** |
| EPA News Releases | **HTTP 404** |
| FTC News | **HTTP 404** |
| FBI News | **HTTP 404** |
| European Parliament News | **HTTP 404** |
| Wikinews | **HTTP 404** |

Error mix: 7× 404, 6× 403, 2× transport 403, 1× 401, 2× transport
disconnect, 1× timeout, 1× HTTP 200 non-XML. Pass 2 verified **0** of
the 20 — all 20 are still `unverified_vm`.

### The 7 wrong-URL feeds

The actionable subset is the seven clean 404s — **USGS, HUD, EPA,
FTC, FBI, European Parliament, Wikinews**. A clean 404 from a feed URL
usually means the URL itself is wrong (moved, retired, or mistyped),
not that the network blocked it. These should be corrected or replaced
**once the Actions-runner check confirms the 404** — do not correct
them on VM evidence alone. The runner check is the authority.

### How to re-check (runner only)

The runner-side check is a Phase 13 operation. The mechanism, once the
repo is live:

1. Dispatch **Manual operations → `test_feed`** with the source's id
   (`sources.id`) for each of the 20. `test_feed` fetches + parses one
   feed once, inserts nothing, and writes the result to
   `data/last_feed_test.json`.
2. For a source that now verifies, update its row's
   `publication_rules.verification` to the fresh result (the
   `verify_unverified.py` pass-2 script shows the pattern: it writes
   the fresh verification record onto the row and never marks a
   still-failing source `failed`).
3. For a 404 confirmed from the runner, correct the `feed_url` (see
   "Adding / removing a source" — `update_source` validates the new
   URL) or replace the source.
4. Never run the re-check from the developer VM and treat its result
   as a verdict. The VM-only re-check script
   (`backend/app/verify_unverified.py`, `--db data/ane.db`,
   `--out <path>`) exists for recording VM results; its own docstring
   says the definitive re-check is still the runner's.

### Checking one feed by hand (locally or in Actions)

```bash
# From the manual workflow: operation=test_feed, source_id=<id>
# Locally (same code path, but remember: a local failure proves nothing):
python -m backend.app.services.source_manager --db data/ane.db \
  --test-feed <source_id> --result data/last_feed_test.json
```

## Adding / removing a source

There is **no admin UI endpoint** for source management. Sources are
changed in code and by the manual workflow:

### Adding a source

1. Add a dict to the `SOURCES` list in `backend/app/seed_sources.py`
   with honest permission flags:
   - US federal government / public-domain sources → full text allowed
     (Mode A).
   - Creative Commons sources → Mode A only where the licence allows
     verbatim republication with attribution (record the basis and any
     -ND "verbatim only, no edits" condition in `permission_notes`).
   - Commercial publishers → Mode B only (`permission_full_text=False`,
     `permission_images=False`, `permission_link_out=True`).
   - `permission_images` is True only where the licence/terms clearly
     allow re-use of the source's own images.
2. Re-run the seed (it matches by slug, updates existing rows, never
   duplicates):
   ```bash
   python -m backend.app.seed_sources --db data/ane.db
   ```
   Or, for a single source without touching the registry file, use
   `add_source` from a Python session — it rejects duplicate slugs and
   duplicate feed URLs, and validates the URL (http(s) only, host
   present, SSRF-checked; DNS check on by default):
   ```python
   from backend.app.services.source_manager import add_source
   # add_source(session, name=..., feed_url=..., site_url=...,
   #            category=..., permission_full_text=...,
   #            permission_images=..., permission_basis=...,
   #            permission_notes=...)
   ```
3. Verify it: `test_feed` for the new source id (manual workflow), and
   confirm the verification record on the row before trusting it.

### Disabling a source (preferred over deleting)

```bash
# Manual workflow: operation=toggle_source, source_id=<id>
# Locally:
python -m backend.app.services.source_manager --db data/ane.db \
  --toggle-source <source_id>
```

`--toggle-source` flips the `is_active` flag. A disabled source is
skipped by `due_sources` and never fetched. Disable first, observe,
then decide.

### Removing a source

`delete_source` **refuses** (ValueError) when published articles
reference the source — deleting a source must never delete articles.
A source with no articles deletes cleanly (its checks and permission
rows cascade). In practice: disable it instead, and only delete a
source that never published anything. There is no CLI for delete; it
is a deliberate code-level operation.

### Correcting a feed URL

Use `update_source` (whitelisted fields only — an unknown field raises
`ValueError`, so a typo cannot silently do nothing). Allowed fields
include `feed_url`, `site_url`, `category`, `is_active`, and the
permission flags. A new `feed_url` is validated the same way as a new
source's. After correcting one of the 7 wrong-URL feeds, re-run
`test_feed` for that source from the runner and confirm it verifies
before re-enabling it.

## Rotating the Cloudflare token

1. In the Cloudflare dashboard, create a **new** API token with the
   **Pages:Edit** scope (My Profile → API Tokens → Create Token).
2. In the repo, **Settings → Secrets and variables → Actions →
   Secrets → `CLOUDFLARE_API_TOKEN` → Update** with the new value.
   (It is a Secret, not a Variable — see `docs/deployment.md` §2.)
3. Dispatch **Actions → Deploy → Run workflow** and confirm it goes
   green and prints a `LIVE_URL`. A deploy is the only real proof the
   new token works.
4. Only then revoke/delete the old token in the Cloudflare dashboard.
   Never revoke first — a deploy in flight would fail midway, and a
   revoked token is the one failure that stops deploys entirely until
   a new secret is set.
5. If a token was ever exposed (pasted, logged, committed): rotate
   immediately as above, then check **Actions → Deploy** history for
   any deploy you did not trigger. The secrets scan in CI would have
   failed the build if a token had been committed — treat a scan
   failure as a rotation trigger, not a nuisance.

`CF_ACCOUNT_ID` needs no rotation (it is an identifier, not a
credential). If the Pages project ever moves to a different Cloudflare
account, update the repo Variable to the new account's ID and
re-deploy.

## Backups

Two layers, in order of importance:

1. **Primary: the versioned database in git history.** Every
   collection run commits `data/ane.db`, so every 15-minute state of
   the database is recoverable with `git log` / `git checkout`. This
   layer has always existed and is the one a restore normally uses.
2. **Second layer: weekly snapshots.** `backup.yml` (Sundays 03:00 UTC,
   or manual dispatch) creates a snapshot with the sqlite3 backup API
   — never a raw file copy of a live DB, which can be torn mid-write
   in WAL mode — verifies it, and uploads it as an artifact named
   `ane-backup-<run number>` with **90-day retention**. Snapshots are
   **not** committed to the repo.

Local equivalents of the workflow steps:

```bash
# Create + verify a snapshot (writes data/backups/ane-<YYYYMMDD-HHMMSS>.db):
python -m backend.app.services.backup_manager backup --db data/ane.db --dir data/backups
python -m backend.app.services.backup_manager verify --dir data/backups --latest

# Verify one specific snapshot:
python -m backend.app.services.backup_manager verify --backup data/backups/ane-20261129-120000.db

# Prune old snapshots (keeps 7 daily + 4 weekly by default, never deletes to zero):
python -m backend.app.services.backup_manager rotate --dir data/backups
python -m backend.app.services.backup_manager rotate --dir data/backups --keep-daily 7 --keep-weekly 4 --dry-run

# Restore a snapshot into a database path (see docs/recovery.md before doing this on the live DB):
python -m backend.app.services.backup_manager restore --backup data/backups/ane-20261129-120000.db --db data/ane.db
```

Every snapshot is recorded in `data/backups/backups.json` (filename,
creation time, size, SHA-256, table count, integrity result). The
backup module is stdlib-only, so the workflow installs no
dependencies. To fetch a snapshot artifact: **Actions → Backup →
run → Artifacts → `ane-backup-<run number>`** (available for 90 days
from the run).
