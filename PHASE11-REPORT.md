# PHASE 11 — SECURITY, PERFORMANCE, BACKUPS, HEALTH
## Autonomous News Intelligence, Collection and Publishing Engine
**Brand:** USNews7 · **Domain:** usnews7.com (owner decision D2, 2026-11-29 — new build, not a restore)
**Workspace:** `~/workspace/autonomous-news-engine/`
**Date:** 2026-11-29 · **Status:** COMPLETE (tests T11.1–T11.16, 36 test items, all pass — see §10)

Phase 2 (models, config, migrations), Phase 3 (fetcher + SSRF guard),
Phase 6 (image validation), Phase 7 (queue), Phase 8 (sitegen +
publishing engine) and Phase 9 (workflows) are the source of truth;
Phase 11 builds on them with the additive extensions in §8. No Zoho
Catalyst anywhere. Zero budget, nothing paid. Every test below was
executed; none is reported as passed without running. No network in
any unit test (mocked fetch/HTTP only).

---

## 1. What was built

| File | Lines | Contents |
|---|---|---|
| `backend/app/security/__init__.py` | 15 | Re-exports (§2) |
| `backend/app/security/sanitize.py` | 189 | HTML sanitizer, stdlib `html.parser` only (§2.1) |
| `backend/app/security/paths.py` | 50 | Path-traversal guard `safe_join` (§2.2) |
| `backend/app/security/validation.py` | 90 | `validate_source_url`, `validate_id` (§2.4) |
| `backend/app/security/secrets_scan.py` | 151 | Repo secrets scanner + CLI (§2.3) |
| `secrets-allowlist.txt` | 12 | Allowlist for the scanner (empty — comments only) |
| `backend/app/services/perf.py` | 133 | `storage_status`, `cleanup_temp` (§4) |
| `backend/app/services/monitoring.py` | 339 | `health_check` (§7) |
| `backend/app/services/backup_manager.py` | 445 | `create/verify/rotate/restore_backup` + CLI (§6) |
| `backend/app/services/feed_fetcher.py` | +budget/pacing | `RequestBudget`, per-domain interval (§3) |
| `backend/app/services/feed_monitor.py` | +budget reset | Budget reset per cycle; summary gains (§3, §4) |
| `backend/app/services/queue_manager.py` | +renewal | `renew_lease` (§5) |
| `backend/app/workers/run_jobs.py` | +heartbeat | Daemon heartbeat thread per job (§5) |
| `backend/app/run_cycle.py` | +Phase 11 block | Storage + temp cleanup + health.json (§4, §7) |
| `backend/app/sitegen/build.py` | +sanitizer wiring | `rich_paragraphs_html` for excerpts/summaries (§2.1) |
| `backend/app/sitegen/dashboard.py` | +health section | `System health` on the overview (§7) |
| `backend/app/config.py` | +6 settings | Phase 11 settings with `ANE_` env vars (§3, §4, §5, §6) |
| `.github/workflows/backup.yml` | 59 | Weekly snapshot workflow (§6) |
| `.github/workflows/tests.yml` | +1 step | Secrets-scan step in CI (§2.3) |
| `backend/tests/test_phase11.py` | 1271 | 36 pytest items, IDs T11.1–T11.16 (§10) |

---

## 2. Security model

### 2.1 HTML sanitization — what is protected and how

`backend/app/security/sanitize.py` — `sanitize_html(value)` — is
stdlib-only (`html.parser`, no new dependency; `bleach` was
considered and not used because the allowlist is small and the
parser gives exact control over what is dropped vs kept).

| Rule | Enforcement in code |
|---|---|
| Only 11 tags survive | Allowlist `p, br, strong, em, a, ul, ol, li, blockquote, h2, h3`. Everything else is stripped; its text is kept, except the dangerous set below. |
| Dangerous tags removed **with contents** | `script, iframe, form, style, object, embed, link, meta, title, noscript, template` — tag and everything inside it is dropped, so `<script>alert(1)</script>` leaves nothing behind. |
| No executable links | `a` keeps an `href` only when it is `http`/`https` after unescaping entities and stripping control characters — `javascript:`, `data:`, mixed-case `JaVaScRiPt:` and entity-encoded `&#106;avascript:` are all refused and the attribute is dropped. |
| No event handlers, no styling | All attributes are dropped except a safe `href` on `a`. No `on*`, no `style`, no `class`, no `id`. |
| No comments | HTML comments are dropped. |
| Well-formed output | Unclosed tags are closed by the parser; malformed input never raises — on any internal error the function falls back to fully-escaped text. |

**Wiring into sitegen (decision, recorded).** Phase 8 renders
article *bodies* with `paragraphs_html` (tag-stripped + escaped —
stricter than the sanitizer), and Phase 8 test T8.20 pins that a
hostile Mode A body renders as escaped text (`&lt;script&gt;`).
Sanitizing bodies would drop the script text and break T8.20, so
bodies keep `paragraphs_html`. The sanitizer is wired in where it
is strictly stronger than plain escaping: feed-origin excerpts and
independent summaries, via the new `rich_paragraphs_html()` in
`sitegen/build.py` (sanitize → split into paragraphs; a block that
is already a single allowlisted block element is emitted as-is,
other text is wrapped in `<p>`; no double-escaping — an earlier
attempt to sanitize at `_load_published` was reverted because it
double-escaped `&` to `&amp;amp;` downstream of `esc()`). T11.2
proves a Mode B excerpt carrying `<script>` + `<strong>` renders
with no script and the `<strong>` intact, `&` escaped exactly once.
(The page's one remaining `<script>` is the legitimate JSON-LD
block; the test asserts exactly one `<script` occurrence, the
`application/ld+json` type, and no `<script>alert`.)

### 2.2 Path traversal — `safe_join(base, name)`

`backend/app/security/paths.py` — refuses absolute paths, any `..`
that escapes `base` (checked on the fully resolved path, so a
symlink inside `base` pointing outside is refused), and NUL bytes;
`..` that stays inside `base` is allowed. Raises
`UnsafePathError`. Wired into `image_store.store_image` (filenames)
and `get_image_path`, and into `sitegen/build.py::_resolve_image_path`
(a traversal there renders the article without an image instead of
failing the whole build).

### 2.3 Secrets scan — `secrets_scan.py`

`python -m backend.app.security.secrets_scan [--root] [--allowlist]`.
Exit 0 clean / 1 findings / 2 bad usage. Patterns: `sk-`+16 alnum,
`sk-proj-`, `ghp_`+20, `github_pat_`+20, `AKIA`+16,
`api_key`/`secret_key`/`access_token` assignment,
`CLOUDFLARE_API_TOKEN` assignment to a token-shaped value,
`-----BEGIN ... PRIVATE KEY-----`, `Bearer `+20. Findings print
`path:line: pattern-name` only — never the matching text, so a
finding can never leak the secret it found. Skips `.git`,
`__pycache__`, `.pytest_cache`, `node_modules`, binary/undecodable
files, and `data/ane.db` (+ `-wal`/`-shm`). Allowlist defaults to
repo-root `secrets-allowlist.txt` (currently empty — comments only;
the mechanism is tested with tmp allowlists). **The repo scan is
clean, exit 0.** One narrowing was needed during development: the
first Cloudflare pattern flagged the docstring placeholder
`CLOUDFLARE_API_TOKEN=<redacted>` in `scripts/cf_pages_deploy.py:21`
— not a secret — so the pattern now requires a token-shaped value
(20+ token characters). The scan runs in CI as a step in
`tests.yml` (Phase 9's YAML tests stay green). Test fixtures that
need fake tokens build them by concatenation, never as one literal,
so the test file itself stays clean (T11.4 asserts this by scanning
the repo tree from the test).

### 2.4 Input validation

* `validate_source_url(url)` — `http(s)` only, host present,
  SSRF-checked through the Phase 3 `feed_fetcher.check_url_safe`
  (DNS failure counts as refusal). Used by
  `source_manager.add_source` and `update_source` (feed-URL
  changes). Note: `add_source` now resolves DNS for every call;
  literal-IP hosts avoid DNS entirely.
* `validate_id(value)` — int ≥ 1 (bools rejected), digit string →
  int, otherwise the allowlist charset
  `^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$` (covers 32-hex public ids and
  slugs); rejects `/`, `.`, whitespace, quotes, empty, None,
  floats. Used by the CLIs that take `--article-id` /
  `--source-id` (`content_processor`, `publishing_engine`,
  `article_extractor`, `source_manager` `--toggle-source` /
  `--test-feed`): an invalid id exits 2 with
  `{"status": "invalid_id", ...}` before any work is done.

### 2.5 What is NOT protected, and why

* **No server-side authentication or authorization.** There is no
  server: the engine is a batch pipeline (GitHub Actions →
  static site + admin dashboard as static files). There is no
  login, no session, no user input channel to authenticate. If a
  server is ever added, auth is a new phase, not a gap in this one.
* **No protection against a malicious feed author beyond
  sanitization + SSRF.** A feed can still publish false content —
  that is an editorial problem (source allowlisting is Phase 5's
  permission model), not a code-injection problem; the sanitizer
  guarantees the false content cannot execute code in a reader's
  browser.
* **No secret management beyond the scan.** There are no secrets in
  this repo by design (zero budget, no paid services, no API keys);
  the scanner is a tripwire, not a vault. The Cloudflare deploy
  token, if one is ever needed, lives in GitHub Actions secrets,
  never in the repo.
* **No rate limiting against readers.** The site is static; there
  is nothing to rate-limit on the read path. The limits in §3 bound
  the engine's own outbound fetching, not inbound traffic.

---

## 3. Rate limiting (spec §23)

Existing per-source limits (Phase 3/4, verified, not rewritten):
per-source `rate_limit_per_minute`, `max_retries`, `timeout_s`,
collection interval, and the SSRF guard.

New in this phase (config `backend/app/config.py`, all `ANE_`-prefixed):

| Setting | Default | Meaning |
|---|---|---|
| `max_requests_per_cycle` | 500 | Global per-run request budget |
| `min_seconds_between_requests_per_domain` | 2.0 | Minimum interval between requests to the same domain |
| `fetch_concurrency` | 8 | Cap for the future async fetcher (see below) |

* **Global budget.** `RequestBudget` (thread-safe) in
  `feed_fetcher.py`; the process-wide budget is reset at the start
  of every monitor cycle (`feed_monitor.run_cycle`). `fetch()`
  checks the budget **first**, before network/DNS/pacing: past
  budget, the call returns a `FetchResult` whose `error` contains
  `budget_exceeded` and no HTTP request is made. One logical
  `fetch()` call consumes one unit; retries inside a call do not
  consume extra units. T11.5 proves the 501st fetch (limit 500) is
  refused with exactly 500 transport calls.
* **Per-domain interval.** `_pace_domain()` in the fetcher waits
  until the interval has elapsed since the last request to that
  domain; the first request per domain never waits; interval 0
  disables it; retries inside one call do not re-pace. T11.6
  proves it with a mocked clock/sleeper (≥ 2 s between two rapid
  fetches to the same domain, no wait for a different domain).
  **Documented limitation:** one-shot `fetch_feed` calls create a
  fresh fetcher each time, so they cannot pace across calls; the
  budget is process-wide by default, so one-shot calls do count
  against the run's budget.
* **Concurrency (decision, recorded).** The Phase 3 monitor fetches
  sources **sequentially** — one request in flight at a time. That
  already satisfies the bound (max in-flight 1 ≤ 8), so the fetcher
  was **not** rewritten to async in this phase; `fetch_concurrency`
  is the cap the future async fetcher must respect, and the monitor
  summary now reports `fetch_mode: "sequential"` and
  `fetch_concurrency`. T11.7 proves max in-flight == 1 across 3
  sources with a stub fetcher that tracks concurrency.

---

## 4. Performance (spec §25)

* **Bounded fetch concurrency** — see §3 (sequential today, cap
  recorded for the async path).
* **Disk/storage check.** `perf.storage_status(db_path, images_dir,
  settings)` returns DB size, images-dir size/count, disk free/total
  and `ok` (free ≥ warning threshold, default 500 MB); missing
  files/dirs report 0, never raise. Called every cycle by
  `run_cycle` and recorded in the summary as `summary["storage"]`;
  when free disk is below the threshold a WARNING row is written to
  `system_logs` and added to `summary["warnings"]` (otherwise an
  INFO row). T11.8 covers sizes, counts and threshold logic.
* **Temp-file cleanup.** `perf.cleanup_temp(storage_dir,
  max_age_seconds=86400)` removes only `*.tmp`/`*.part` files older
  than 24 h under `storage/` (default `<project>/storage`); fresh
  temp files and other files are left alone; a missing dir removes
  nothing. Called at the end of `run_cycle` (wired in as
  `cleanup_temp(settings.images_dir.parent)`); the result is
  recorded as `summary["temp_cleaned"]`. T11.8 proves stale files
  are removed and fresh ones kept.

---

## 5. Lease heartbeat (Phase 7 open point 1)

* `queue_manager.renew_lease(session, job_id, worker_id,
  extra_seconds=LEASE_SECONDS)` sets `lease_expires_at = now +
  extra_seconds`. Returns None and changes nothing when the job is
  missing, not `processing`, or held by a different worker; raises
  `ValueError` on `extra_seconds < 1`. T11.9 covers all four cases.
* `workers/run_jobs.py` starts a daemon heartbeat thread per
  in-progress job: every `settings.lease_heartbeat_seconds`
  (default 60 s) it renews the lease by a full `LEASE_SECONDS`
  (10 min) in its own fresh session. Renewal failures are logged as
  warnings and never kill the run; the thread is stopped and joined
  (timeout 5 s) in `finally` after dispatch. A renewal racing job
  completion is a no-op because `renew_lease` only renews
  `processing` jobs held by that worker.
* **Proof (T11.10, literal 65 s):** a mocked extractor sleeps 65 s;
  the lease observed at the end of the extraction is later than the
  lease at its start by more than 30 s, and the job completes.
  This test takes ~65 s by design.

---

## 6. Backups (spec §26)

### 6.1 The honest backup story

* **Primary backup = the versioned database in git history.**
  Every collect run commits `data/ane.db`, so every 15-minute
  collection is a restorable point in the repo's history.
* **Snapshots = the second layer.** Weekly snapshots produced by
  the `backup.yml` workflow (below). They are **not** committed to
  the repo, to avoid doubling repo size; they are workflow
  artifacts with 90-day retention.

### 6.2 `backup_manager.py`

* `create_backup(db_path, backups_dir, now=None, kind="backup")` —
  online consistent snapshot via the `sqlite3` backup API against a
  read-only connection (**never a raw copy of a live DB** — a raw
  copy of a WAL database can capture a torn state). Writes to a
  `.tmp` file first, then renames into place. Filename
  `ane-<YYYYMMDD-HHMMSS>.db` (suffix `-2`, `-3` only on a
  same-second collision). Verifies after creation (integrity +
  table count); on failure the bad file is removed and a
  `RuntimeError` is raised — nothing is recorded. Records an entry
  in `backups.json` next to the files (`filename, kind, created_at,
  size_bytes, sha256, tables, integrity`).
* `verify_backup(path, expected_table_count=None)` — `PRAGMA
  integrity_check` must return `ok` AND the file must reopen with
  the expected table count when one is given. Never raises; an
  unreadable file returns `{"ok": False, "error": ...}`.
* `rotate_backups(backups_dir, keep_daily=7, keep_weekly=4,
  dry_run=False)` — keeps the newest 7 daily + the newest 4 Sunday
  snapshots (union). **Refuses to delete if it would leave zero
  valid backups:** the keepers are verified first, and when there
  are no keepers or any keeper fails verification the rotation
  returns `refused: True` and deletes nothing. Dry-run reports
  `would_delete` without deleting.
* `restore_backup(backup_path, db_path, backups_dir=None)` —
  verifies the backup first (expected table count from the manifest
  when present) and refuses the restore on failure, changing
  nothing; takes a pre-restore snapshot of the current DB
  (`kind="pre-restore"`, recorded in the manifest) so the restore
  is reversible; copies the backup over and removes stale `-wal` /
  `-shm` sidecars (they belong to the old database and must never
  survive a restore); verifies the restored DB.
* CLI: `python -m backend.app.services.backup_manager
  backup|verify|rotate|restore --db … --dir … [--backup …]
  [--latest] [--expected-tables N] [--keep-daily N] [--keep-weekly N]
  [--dry-run]` — exit 0 success / 1 operation failed / 2 usage
  error. Stdlib-only + `backend.app.config`, so the backup workflow
  installs no dependencies.

### 6.3 Weekly workflow — `.github/workflows/backup.yml`

Name `Backup`; `on` schedule `0 3 * * 0` (Sundays 03:00 UTC) +
`workflow_dispatch`; concurrency `ane-backup`,
`cancel-in-progress: false`; permissions `contents: read`,
`actions: write`; creates + verifies a snapshot, verifies the
latest, uploads it with `actions/upload-artifact@v4`,
`retention-days: 90`, `if-no-files-found: error`. No git push /
commit, no secrets referenced. T11.16 parses the workflow and
asserts all of the above.

### 6.4 Two bugs the tests caught (fixed, not worked around)

1. **Backup API direction.** The first implementation called
   `dst.backup(src)`, which copies *from* the connection the method
   is called on *to* its argument — i.e. it tried to write into the
   read-only source and failed with "attempt to write a readonly
   database". Fixed to `src.backup(dst)`.
2. **Replacing a WAL database under a live connection.** The
   restore tests first failed with `disk I/O error`: the test
   fixture held a SQLAlchemy engine whose pooled connection kept
   the old WAL file open while the DB file was replaced underneath
   it (engines/sessions form reference cycles, so they survive
   refcounting until the cyclic GC runs — `gc.collect()` made the
   failure disappear, which proved the cause). The fixture now
   disposes its engine explicitly before returning; the lesson is
   recorded in the fixture's docstring. The production restore path
   (separate CLI process, no other connection) was never affected —
   the CLI restore exited 0 throughout.

---

## 7. Health (spec §27)

`backend/app/services/monitoring.py` — `health_check(db_path,
settings=None, now=None, last_cycle_at=None)` returns
`{status, checked_at, errors, checks: {database: {ok, tables,
size_bytes, integrity}, scheduler: {last_cycle_at, age_min, ok},
queue: {pending, processing, failed, stuck, ok}, sources: {total,
active, healthy, failed, never_checked}, images: {count, dir_size_mb,
ok}, publishing: {published_total, last_deploy_at, ok}, disk:
{free_mb, ok}}}` with real values from the DB and filesystem, read
through a read-only sqlite3 connection (`mode=ro`).

### 7.1 Status rules

| Status | Rule |
|---|---|
| `disabled` | Scheduler never ran: no `last_cycle.json` AND no successful collection AND no source checks at all. A fresh, never-run install is disabled, not failed. |
| `failed` | DB unreadable (integrity ≠ `ok` or 0 tables), OR stuck jobs (`processing` + expired lease), OR no successful collection in 24 h (`COLLECTION_STALE_MINUTES = 1440`). |
| `degraded` | Any source's most recent check failed, OR failed jobs exist, OR disk free < 500 MB. |
| `healthy` | None of the above. |

Precedence: corrupt DB > never-run > stuck/stale > degraded >
healthy. An existing but unreadable/corrupt DB is `failed`, not
`disabled`. Scheduler `ok` = last cycle within 30 min
(`SCHEDULER_OK_MINUTES`). Publishing `ok` = a deploy record exists
OR `published_total == 0` (zero published with zero deploys is a
fresh install, not a failure). A valid empty feed response is NOT
a failure: a source whose most recent check is `empty` counts as
neither healthy nor failed (same rule as the Phase 10 dashboard).
`errors` lists any section that failed to compute
(`[{section, error}, ...]`, empty when clean) — a failed section
never silently blanks the others (see §7.3).

### 7.2 Wiring

* `run_cycle.run_full_cycle` runs a best-effort Phase 11 block
  after the sitegen step (never fails the cycle; failures are
  recorded as `summary["health_error"]`): `storage_status` →
  `summary["storage"]`, `cleanup_temp` → `summary["temp_cleaned"]`,
  `health_check(db_path, last_cycle_at=<this cycle's finish time>)`
  → `summary["health"]`, written to `<db-parent>/health.json`
  (`summary["health_path"]`). The cycle's own finish time is passed
  because `last_cycle.json` is written after `run_full_cycle`
  returns.
* The admin dashboard (`sitegen/dashboard.py:build_admin`) computes
  `stats["health"]` and `_render_overview` renders a `System health`
  section (overall status, per-section figures, the rules stated on
  the page; "Health not computed" fallback when absent). No new
  pages; no buttons/forms added.

### 7.3 The live-database bug the smoke check caught (fixed)

The first smoke run against a copy of the real `data/ane.db`
reported `sources.total == 0` and status `disabled`, while a
direct count showed 55 sources. Root cause: the live database sits
at **migration 0001 only** — it has no `lease_expires_at` /
`worker_id` columns (added by migration 0003) — so the stuck-jobs
query raised `OperationalError: no such column: lease_expires_at`,
and the single blanket `try/except sqlite3.Error: pass` around
**all** sections swallowed it, leaving sources, collection
recency, images and publishing at their zero defaults. Two fixes,
both in `monitoring.py`:

1. The lease query is now guarded by a `PRAGMA table_info` column
   check: on a pre-0003 schema `stuck` is 0 (no leases exist, so no
   job can be stuck by an expired lease).
2. Each section now has its own `try/except`, recording failures in
   the new top-level `errors` list — one section's failure can never
   blank the sections after it again.

Regression test T11.13g builds a legacy-schema DB (drops the two
lease columns) and asserts health still reports correctly. After
the fix the real-DB copy reports `degraded` with the true figures
(§9). **Open point (§11): the live DB still needs `migrate` run to
reach 0004 before the queue/lease code (Phase 7 ORM) can run
against it** — the health check now tolerates the lag, but the
worker does not.

---

## 8. Changes to earlier phases (deliberate, recorded)

* `config.py` — six new settings with validation (see §3/§4/§5/§6).
  Invalid values raise `ValueError` (`ANE_FETCH_CONCURRENCY=0`,
  negative intervals/budgets, `ANE_LEASE_HEARTBEAT_SECONDS=0`).
* `feed_fetcher.py` — budget + per-domain pacing (§3). `fetch()`
  signature unchanged; `FeedFetcher.__init__` gains `budget=`,
  `clock=`, `sleeper=` (injectable for tests); `fetch_feed` gains a
  `budget=` passthrough.
* `feed_monitor.py` — `run_cycle` resets the process budget at
  cycle start; summary gains `fetch_mode`, `fetch_concurrency`,
  `request_budget`.
* `queue_manager.py` — `renew_lease` added; `LEASE_SECONDS` comment
  updated (renewal now exists).
* `run_jobs.py` — heartbeat thread added; module docstring updated.
* `source_manager.py` — `add_source` / `update_source` validate
  feed URLs; CLI validates `--toggle-source` / `--test-feed` ids.
* `image_store.py` — file writes and `get_image_path` go through
  `safe_join`.
* `content_processor.py`, `publishing_engine.py`,
  `article_extractor.py` — CLIs validate `--article-id` /
  `--unpublish` ids (exit 2 on invalid).
* `sitegen/build.py` — `_resolve_image_path` uses `safe_join`;
  `rich_paragraphs_html()` added and used for Mode B excerpts and
  Mode C summaries; bodies unchanged (see §2.1).
* `run_cycle.py` — Phase 11 block (§4, §7.2).
* `sitegen/dashboard.py` — `health` section on the overview (§7.2).
* `tests.yml` — secrets-scan step added.
* `monitoring.py` — per-section error isolation + lease-column
  guard + `errors` key (§7.3). The return shape is extended by one
  top-level key only; all previously documented keys are unchanged.

No Phase 2–10 test was modified. All 211 regression tests pass
unchanged.

---

## 9. End-to-end proof (copy of the real database)

Live DB copied to `/tmp/ane-smoke/ane.db` (never opened for
writing). Live sha256 before and after — identical:
`43cc7c2fcfe2b0adfd74cf6f8804fce6e6d4783372f18ea549c454703d9ad3c7`.

Real figures from the copy (before the §7.3 fix the same copy
wrongly reported `disabled` with 0 sources; after the fix):

| Check | Value |
|---|---|
| Health status | `degraded` |
| Database | ok, 19 tables, 327,680 bytes, integrity `ok` |
| Scheduler | `last_cycle_at: null` (no `last_cycle.json` next to the scratch copy), last successful collection 2026-11-29 10:45 UTC |
| Queue | 8 pending, 0 processing, 0 failed, 0 stuck |
| Sources | 55 total, 55 active, 33 healthy, **17 failed**, 5 never_checked |
| Images | 0 in DB |
| Publishing | 0 published articles |
| Disk | 211 MB free on the VM's 512 MB `/tmp` tmpfs — below the 500 MB threshold (environment, not the engine) |
| `errors` | `[]` |
| Backup of the copy | `ane-20261129-121140.db`, 19 tables, verified ok |
| `run_full_cycle` on the copy (monitor/jobs/publish skipped) | sitegen `ok`, health `degraded`, `health.json` written, temp cleanup ran (0 stale files) |
| Admin dashboard on the copy | `System health` section renders, status `degraded`, 55 sources, 8 articles |

The `degraded` verdict is driven by the 17 failed sources and the
low free disk on the VM's tmpfs. The 8 pending jobs and 8
`discovered` articles are the real queue state of the committed DB.

---

## 10. Test table

Full suite: **247 passed in 104.34 s** (211 regression + 36 Phase 11,
0 failures). Phase 11 file alone: 36 passed in 71.92 s (includes the
literal 65 s heartbeat test); the other 35 finish in ~7 s.

| ID | Description | Actual time | Outcome |
|---|---|---|---|
| T11.1 | Sanitizer: script/iframe/form/style + contents dropped, comments dropped | fast | pass |
| T11.1b | Sanitizer: event handlers/style/class/id stripped | fast | pass |
| T11.1c | Sanitizer: `javascript:`/`data:`/mixed-case/entity-encoded hrefs dropped, `https` kept | fast | pass |
| T11.1d | Sanitizer: allowlist kept, div/span/img/b/i stripped but text kept | fast | pass |
| T11.1e | Sanitizer: nested malicious markup | fast | pass |
| T11.1f | Sanitizer: edge cases (None/empty, unclosed tags closed, plain-text escaping) | fast | pass |
| T11.2 | Sitegen: Mode B excerpt with `<script>` + `<strong>` renders no script, keeps `<strong>`, `&` escaped once | fast | pass |
| T11.2b | `rich_paragraphs_html`: plain-text and single-block cases | fast | pass |
| T11.3 | `safe_join`: legit + in-base `..` pass; absolute, escaping `..`, NUL, outside symlink refused | fast | pass |
| T11.4 | Secrets scan: fixture with 5 fake token patterns fails; findings never contain secret text; clean tree passes; repo scan clean | fast | pass |
| T11.4b | Secrets scan: tmp allowlist suppresses a fixture | fast | pass |
| T11.4c | Secrets scan CLI: exit 0 clean / 1 dirty, secret not echoed in stderr | fast | pass |
| T11.5 | Request budget: 501st fetch (limit 500) refused with `budget_exceeded`, exactly 500 transport calls; small-budget sanity | fast | pass |
| T11.5b | Process budget reset at monitor cycle start | fast | pass |
| T11.6 | Per-domain interval: mocked clock, two rapid same-domain fetches spaced ≥ 2 s, different domain no wait | fast | pass |
| T11.6b | Config defaults (500 / 2.0 / 8 / 500 / 60) + env overrides + invalid values rejected | fast | pass |
| T11.7 | Concurrency bound: monitor fetches sequentially, max in-flight == 1, `fetch_mode == "sequential"`, concurrency 8 | fast | pass |
| T11.8 | `storage_status` sizes/counts/thresholds; `cleanup_temp` removes only stale `*.tmp`/`*.part` | fast | pass |
| T11.9 | `renew_lease`: extends lease; wrong worker / non-processing / unknown id → None; `extra_seconds < 1` → `ValueError` | fast | pass |
| T11.10 | Heartbeat: 65 s simulated extraction keeps lease alive (lease advances > 30 s), job completes | 66.52 s | pass |
| T11.11 | Backup round-trip: backup → delete live articles → restore → data intact; corrupt snapshot fails verify, restore refused, DB unchanged | fast | pass |
| T11.11b | Backup CLI end-to-end: backup/verify/rotate/restore exit 0; restore from corrupt snapshot exit 1 | fast | pass |
| T11.12 | Rotation: 20 daily snapshots (10–29 Nov) → 9 kept (7 daily + 3 Sundays in range), 11 deleted | fast | pass |
| T11.12b | Rotation never deletes to zero (corrupt keepers → `refused: True`, nothing deleted); dry-run reports without deleting | fast | pass |
| T11.13 | Health: healthy fixture, all sections real values | fast | pass |
| T11.13b | Health: degraded via failed job and via failed latest source check | fast | pass |
| T11.13c | Health: failed via stuck job and via last success 25 h ago | fast | pass |
| T11.13d | Health: disabled on fresh DB / missing DB; failed (not disabled) on corrupt DB file | fast | pass |
| T11.13e | Health: empty-feed source counts as neither healthy nor failed; status stays healthy | fast | pass |
| T11.13f | Health: degraded via impossible disk threshold (disk leg) | fast | pass |
| T11.13g | Health: tolerates pre-0003 schema (no lease columns) — sources counted, status healthy (regression for §7.3) | fast | pass |
| T11.14 | Validation: `validate_source_url` valid/refused cases; `add_source` refuses ftp/localhost, accepts literal IP | fast | pass |
| T11.14b | `validate_id` cases; CLIs exit 2 on invalid id | fast | pass |
| T11.15 | `run_cycle` wiring: `health.json` written, `summary["health"]`/`["storage"]`/`["temp_cleaned"]` present, stale `.tmp` removed | fast | pass |
| T11.15b | Dashboard renders `System health` section with the real status | fast | pass |
| T11.16 | Workflows: `backup.yml` parses, weekly cron + dispatch, 90-day artifact retention, no secrets, no commits; `tests.yml` has the secrets-scan step | fast | pass |
| Regression | Phases 2–10: 211 tests | ~32 s of the 104.34 s run | pass |

"Fast" = each item completes in well under 1 s individually (the
34 fast Phase 11 items together take 6.85 s). No test was reported
as passed without being executed; the full suite was run after the
final code change (247 passed in 104.34 s), and the Phase 11 file
was also run standalone (36 passed in 71.92 s).

---

## 11. Open points / decisions needed

1. **Live DB is at migration 0001; the code is at 0004.**
   `data/ane.db` has no `lease_expires_at`/`worker_id` (0003) and
   no 0004 publish fields. The health check now tolerates this
   (§7.3), but the Phase 7 queue ORM requires the 0003 columns —
   `run_jobs` / the job step of `run_cycle` will fail against the
   live DB until `migrate` is run on it. Decision: run the
   migrator against the live DB (and commit the result) before the
   next job-processing run, or accept that job processing stays
   broken on the live DB.
2. **17 of 55 sources failed their most recent check** on the live
   DB (smoke check, §9). The health system now surfaces this as
   `degraded`; the underlying feed failures are a Phase 3/4 matter,
   not fixed here.
3. **Disk-free threshold vs the VM.** The default 500 MB warning
   fires on this VM's 512 MB `/tmp` tmpfs (211 MB free at smoke
   time). The threshold is correct for production; on this VM the
   health status will read `degraded` on disk alone whenever a
   check runs against a DB under `/tmp`. If the VM's tmpfs is the
   permanent home, consider lowering `ANE_DISK_FREE_WARN_MB` there
   — or moving scratch DBs off `/tmp`.
4. **Fetch concurrency is sequential today.** `fetch_concurrency`
   (8) is recorded for the future async fetcher; if collection
   latency becomes a problem, that is the next change, not this
   phase's.
5. **Per-domain pacing does not span one-shot `fetch_feed` calls**
   (fresh fetcher per call). The budget does span them
   (process-wide). If one-shot callers multiply, pacing should move
   to a shared, process-wide per-domain clock.
