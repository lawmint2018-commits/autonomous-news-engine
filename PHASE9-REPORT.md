# PHASE 9 — SCHEDULING
## Autonomous News Intelligence, Collection and Publishing Engine
**Brand:** USNews7 · **Domain:** usnews7.com (owner decision D2, 2026-11-29 — new build, not a restore)
**Workspace:** `~/workspace/autonomous-news-engine/`
**Date:** 2026-11-29 · **Status:** COMPLETE (tests T9.1–T9.12, 15 test items, all pass — see §7)

Phase 2 (models, config, migrations), Phase 3 (monitor), Phase 7
(queue, worker) and Phase 8 (`publish_ready` + sitegen) are the
source of truth; Phase 9 wires them together unchanged except for
the one documented addition to `run_jobs` (§5). No Zoho Catalyst
anywhere. Zero budget, nothing paid. Every test below was executed;
none is reported as passed without running.

> **NOT YET LIVE.** The four workflows in `.github/workflows/` do
> nothing until the repo exists (`lawmint2018-commits/
> autonomous-news-engine`, creation still pending with the parent)
> and this code is pushed to it. That is a Phase 13 step. Nothing
> in this phase ran on GitHub Actions, and no deployment was made.
> The scheduling was proven locally only (tmp databases, stub
> feeds, mocked HTTP — §7).

---

## 1. What was built

| File | Lines | Contents |
|---|---|---|
| `backend/app/run_cycle.py` | 343 | One full collection cycle: migrations → monitor → jobs → publish → sitegen (§2) |
| `.github/workflows/collect.yml` | 122 | 15-minute collection workflow (§3) |
| `.github/workflows/deploy.yml` | 137 | Batched 2-hour deploy workflow (§4) |
| `.github/workflows/tests.yml` | 60 | CI on push / pull_request (§4) |
| `.github/workflows/manual.yml` | 129 | Manual operations for the admin (§4) |
| `scripts/cf_pages_deploy.py` | 296 | Self-contained Cloudflare Pages direct-upload deploy (§4) |
| `backend/requirements-test.txt` | 16 | Test-only deps: pytest + PyYAML (§6) |
| `backend/tests/test_phase9.py` | 527 | 15 pytest items, IDs T9.1–T9.12 |
| `backend/app/workers/run_jobs.py` | +38 lines | `--retry-failed` flag + `retry_failed()` (§5) |

---

## 2. The cycle entry point (`run_cycle.py`)

`python -m backend.app.run_cycle --db <path> [--dry-run]
[--skip-monitor] [--skip-jobs] [--skip-publish] [--skip-sitegen]
[--max-feeds N] [--max-jobs N] [--max-seconds S] [--limit N]`

Steps, in order, each calling the earlier phase's code (nothing
reimplemented):

1. **Migrations** — `migrate.migrate(db_path)`, idempotent. This is
   the only fatal step: without a usable schema nothing else can
   run. A migration failure exits 1 (T9.12).
2. **Monitor** — Phase 3 `feed_monitor.run_cycle`, bounded by
   `settings.max_feeds_per_run` (`--max-feeds` overrides; the
   workflow passes the dispatch input, default 50).
3. **Jobs** — Phase 7 `run_jobs.run_worker`, bounded by
   `settings.max_extractions_per_run` (`--max-jobs`, default 8)
   and 240 s (`--max-seconds`).
4. **Publish** — Phase 8 `publish_ready.publish_ready`, bounded by
   `settings.max_publish_per_run` (`--limit`, default 20).
5. **Sitegen** — Phase 8 `sitegen.build.build_site` into `dist/`.

The summary is printed as JSON on stdout and written to
`<db-parent>/last_cycle.json` (`data/last_cycle.json` for the
production `data/ane.db`):

```json
{"started_at": ..., "finished_at": ..., "sources_checked": ...,
 "sources_ok": ..., "sources_failed": ..., "discovered": ...,
 "extracted": ..., "published": ..., "refused": ...,
 "jobs_failed": ..., "duration_s": ...,
 "migrations_applied": [...], "steps": {...}, "errors": {...},
 "dry_run": false}
```

### 2.1 Isolation rule

A failure in one step never stops the later steps. Each step runs
in its own `try/except`; a failure is recorded in the summary
(`steps[<name>].status == "failed"` with the error), written as a
`system_logs` row (component `run_cycle`, level `ERROR`), and the
cycle continues. The exit code stays 0 — the failure is data,
visible in `last_cycle.json` and in the logs, not a crashed run.
Exit 1 happens only when the cycle itself could not start
(migrations failed, settings invalid, database unopenable).
T9.8 proves the rule with a monitor that raises: the jobs step
still completes its job and the publish step still publishes.

### 2.2 Dry-run semantics

`--dry-run` fetches and parses feeds but writes nothing to the
database (the monitor's own dry-run mode). The jobs and publish
steps are writes by definition, so in dry-run mode they are
skipped (recorded as `skipped: "dry_run"`), not faked. Sitegen
still runs — it only reads the database and writes `dist/`.

### 2.3 Skip flags

Each `--skip-*` flag skips exactly one step, for testing and for
the manual operations (which call `run_cycle` with skips — §4).
T9.7 proves all four together (all counts 0, every step
`skipped`, exit 0) and `--skip-monitor` alone (monitor skipped,
sitegen still runs).

---

## 3. Why serialize (collect.yml)

The collection workflow runs on `*/15 * * * *` with:

```yaml
concurrency:
  group: ane-collect
  cancel-in-progress: false
```

**Runs serialize; they never overlap.** A slow run delays the next
one — it does not duplicate it. The reason is the datastore: the
SQLite database is versioned in the repo, and every run commits it
back. Two runs writing the same file and pushing two commits would
race on `git push`, and the loser would have to rebase a database
that the winner had already rewritten — a recipe for a lost cycle
or a corrupt push. With `cancel-in-progress: false`, GitHub queues
the next run behind the running one instead of cancelling either.
The cost is bounded drift: under load a run may start a few
minutes late. That is acceptable — collection is idempotent and
resumes from `last_checked_at` (§6), so a late run collects the
same articles, just later.

The same group is shared by `manual.yml` on purpose: a manual
operation writes the same versioned DB, so it waits its turn
instead of racing a cycle. The deploy workflow has its own group
(`ane-deploy`) because it writes different files (hash + deploy
record) and must never be blocked by a slow collection run — but
two deploys also never overlap, for the same reason.

Other collect.yml settings and why:

* `fetch-depth: 0` — the DB is versioned; the commit-back does
  `git pull --rebase` first, which needs full history. A shallow
  checkout cannot rebase onto new upstream commits.
* pip cache on `~/.cache/pip`, key from `backend/requirements.txt`
  — the venv install is the slowest fixed cost of every run; the
  cache keeps 2,880 runs/month affordable in wall time.
* `timeout-minutes: 15` — a run must fit the ~4-minute budget of
  the Phase 1 minutes math; 15 is the hard stop so a hung feed
  fetch cannot burn a whole day of runner time. If the timeout
  kills a run mid-cycle, the next run recovers its leased jobs
  (Phase 7) — see §6.
* `permissions: contents: write` only — the job needs to push its
  commit back; nothing else is granted.
* **No secrets** in this workflow at all (T9.4): collection needs
  no credential — feeds are public; the Cloudflare token lives
  only in deploy.yml.
* Commit message `[skip ci]` — the commit-back must not trigger
  tests.yml, or every 15-minute cycle would burn a CI run.
* Push conflict handling — `git push || (git pull --rebase &&
  git push)`: one retry after a rebase. If the retry also fails
  the step fails loudly; the DB changes are not lost (they stay in
  the runner log) and the next run re-derives them from the feeds
  — collection is idempotent (dedup by `(source_id,
  canonical_url)` + fingerprint), so a failed push costs a cycle's
  worth of latency, never articles.

---

## 4. Why batch deploys (deploy.yml)

Collection runs every 15 minutes, but the site is **not** deployed
every 15 minutes. Cloudflare Pages free tier allows 500
builds/deploys per month; deploying on every cycle would need
~2,880/month and blow the cap in days. So deploys are batched:
`0 */2 * * *` (every 2 hours = **12 runs/day by schedule =
360/month, well under the 500/month cap** even with a few manual
dispatches), and only when the generated site actually changed.

Change detection uses the Phase 8 determinism guarantee (same DB
→ byte-identical output): the workflow hashes `dist/` (sorted file
list + contents, SHA-256) and compares it with
`data/last_deploy_hash.txt` from the last successful deploy.
Unchanged → exit 0 with "no changes, skipping deploy" and no Pages
deploy is consumed. Changed → deploy, then write the new hash and
the deployment record and commit both back.

The freshness cost of batching is stated honestly (Phase 1): a
published article goes live within ~2 hours of readiness, not 15
minutes.

### 4.1 The deploy script (`scripts/cf_pages_deploy.py`)

The repo cannot import the connector helper `pages_deploy.py` — it
lives on the developer VM, not in the repo. The script re-implements
the same direct-upload flow, self-contained (stdlib `urllib`
only), with credentials from the environment only:

* `CLOUDFLARE_API_TOKEN` — from the repo **secret** of that name
  (`${{ secrets.CLOUDFLARE_API_TOKEN }}` in the workflow). Never
  hardcoded, never printed.
* `CF_ACCOUNT_ID` — from the repo **variable** of that name
  (`${{ vars.CF_ACCOUNT_ID }}`). The connector script fetched the
  account list and took the first account; this script takes the id
  as input instead, so it makes one fewer API call and cannot pick
  the wrong account when several exist.

Both are checked **first**: when either is unset the script exits 1
with a message naming the variable, before any network call
(T9.9 proves no `urlopen` happens). Flow, mirroring
`pages_deploy.py`: GET the Pages project → **CREATE it when
missing** (`production_branch: main`; fresh `usnews7` project, the
custom-domain re-attach comes in Phase 13) → GET an upload JWT →
hash every file (same `sha256(base64 + ext)[:32]` scheme) →
**refuse an empty deploy or one without `/index.html`** (the
2026-11-27 lesson: an empty manifest once 404'd the whole old
site) → `check-missing` → upload only missing hashes →
`upsert-hashes` → POST the deployment (manifest + branch). Prints
the live URL and deployment id; with `--result
data/last_deploy.json` writes `{"url", "id", "project",
"deployed_at"}` for the workflow to commit.

### 4.2 tests.yml and manual.yml

* **tests.yml** — `on: [push, pull_request]`, full pytest suite in a
  clean venv with the same deps as the local test runs (runtime
  requirements + test-only requirements). Any test failure fails
  the build (pytest's exit code is the gate). `concurrency:
  ane-tests, cancel-in-progress: true` — unlike collection, a
  stale CI run has no state worth keeping, so a newer push cancels
  it. `permissions: contents: read`. No secrets (all tests are
  local; no network calls).
* **manual.yml** — `workflow_dispatch` with `operation` (choices
  `fetch_now`, `retry_failed_jobs`, `requeue_review`,
  `rebuild_site`) and `limit` (default 20). The Phase 10 admin
  dashboard links here: each operation is a real dispatch run,
  authenticated by GitHub (owner-only), not a public admin
  endpoint — there is no live server to secure. Dispatch mapping:
  `fetch_now` → `run_cycle --skip-jobs --skip-publish --skip-sitegen
  --max-feeds <limit>`; `retry_failed_jobs` → `run_jobs
  --retry-failed --max-jobs <limit>`; `requeue_review` →
  `publish_ready --limit <limit>` (publishes `extracted` articles,
  the review queue's publishable rows, and regenerates the site);
  `rebuild_site` → `sitegen.build --out dist` (`limit` ignored).
  Each operation commits DB changes back like collect.yml
  (`[skip ci]`, rebase, one push retry). `rebuild_site` alone
  changes only `dist/`, which is not committed — the next scheduled
  deploy picks it up.

---

## 5. Change to an earlier phase (deliberate, recorded)

**`run_jobs --retry-failed`** (new flag + `retry_failed(engine)`
helper, +38 lines in `backend/app/workers/run_jobs.py`). The Phase 7
`retry_job()` already existed per job; what was missing was a CLI
entry point that requeues *every* failed job at once — the manual
operation needs it. `--retry-failed` requeues all failed jobs to
`pending` (fresh attempt budget, via `retry_job`, with a
`system_logs` row) **and then runs the worker loop as normal**, so
the retried jobs are processed in the same run instead of merely
being requeued. T9.11 proves both halves: without the flag a failed
job stays failed; with it, the job is `pending` with attempts 0.
No other Phase 7 behaviour changed; the full Phase 2–8 regression
is green (§7).

---

## 6. Missed-cycle recovery

If a run is skipped, delayed, or killed mid-cycle, **nothing is
lost** — recovery is by resumption, not by replay:

* **Monitor resumes from `last_checked_at`** (Phase 3,
  `due_sources`): a source whose re-check interval has elapsed
  since its last check is due, and the monitor picks up every item
  newer than the last check. A missed cycle means *later*
  articles, not *missing* articles. Conditional requests (ETag /
  Last-Modified, stored on the source row) mean a re-check after a
  gap is cheap when nothing changed.
* **Stuck jobs are recovered by the next run** (Phase 7,
  `recover_stuck`, which runs before any claim in every worker
  run): a job whose 10-minute lease expired — crashed worker,
  killed run, Actions timeout — is requeued (`retry_scheduled`)
  or failed, with its attempt already counted, so it cannot loop
  forever.
* **A failed push is harmless** (§3): the next run re-derives the
  same articles from the feeds (idempotent discovery + dedup).
* **The deploy hash file makes deploys resumable too**: if a deploy
  run dies after uploading but before committing the hash, the next
  run sees the same `dist/` hash as changed and deploys again —
  the upload is content-addressed, so the second deploy uploads
  nothing new and just re-records the deployment.

---

## 7. Actions-minutes reality check

Expected usage (Phase 1 minutes math, re-checked for the four
workflows as built):

| Workflow | Runs/month | Minutes/run | Minutes/month |
|---|---|---|---|
| collect (`*/15`) | 2,880 | ~4 | ~11,520 |
| deploy (every 2 h) | ~360 | ~3 | ~1,080 |
| tests (human pushes only — bot commits carry `[skip ci]`) | a few | ~2 | negligible |
| manual (on demand) | a few | ~3 | negligible |
| **Total** | | | **~12,600** |

The repo is **public** (owner decision D1, 2026-11-29), and GitHub
Actions on a public repo has **unlimited free minutes** (Linux
runners) — ~12,600 min/month fits with no cap to hit. On a private
repo the allowance is 2,000 min/month: the pipeline would stop
around day 5. That is why the public-repo decision is load-bearing,
not cosmetic. Cloudflare Pages is the binding cap instead: 500
deploys/month vs the batched ~360/month — headroom of ~140
manual dispatches/month.

---

## 8. Phase 9 tests (all executed, none assumed)

Clean venv (`/tmp/ane-phase9-venv`, Python 3.12.3) with pytest
9.2.0 plus the Phase 2–9 requirements (runtime + test-only).
No network in any test: feed fetches use a stub fetcher, article
extraction is monkeypatched, the deploy script is tested with a
mocked `urlopen` (and with no token at all), every database is a
tmp file. Final full run: **196 passed in 18.40 s** (9 Phase 2 +
38 Phase 3 + 44 Phase 4 + 23 Phase 5 + 25 Phase 6 + 14 Phase 7 +
28 Phase 8 + 15 Phase 9). Per-test times below are the measured
`call` durations from the final Phase 9 run (15 passed in 2.47 s);
T9.10 and T9.12 took < 0.01 s each.

| Test ID | Description | Time (actual) | Outcome | Result |
|---|---|---|---|---|
| T9.1 | All 4 workflow YAMLs parse (`yaml.safe_load`), each a mapping with `name` + `on` | 0.01–0.02 s each | All parse | PASS |
| T9.2 | Required keys: collect/deploy have schedule, `timeout-minutes`, `concurrency`, `permissions`; manual has `workflow_dispatch` + the same; tests has push/PR + `timeout-minutes`, `concurrency`, `permissions` | 0.05 s | All present | PASS |
| T9.3 | Cron expressions exactly `*/15 * * * *` (collect) and `0 */2 * * *` (deploy) | 0.03 s | Exact match | PASS |
| T9.4 | collect.yml references no secret anywhere | 0.01 s | No `secrets.` | PASS |
| T9.5 | deploy.yml mentions `CLOUDFLARE_API_TOKEN` only inside `${{ secrets.CLOUDFLARE_API_TOKEN }}`; `CF_ACCOUNT_ID` only via `${{ vars.CF_ACCOUNT_ID }}` | 0.01 s | Only via secrets/vars | PASS |
| T9.6 | `run_cycle` on a tmp DB with stub feeds: all steps ok, `last_cycle.json` written — 1 source checked/ok, 1 discovered, 1 extracted, 1 published, 0 refused/failed; `dist/index.html` + article page exist | 0.34 s | Real counts as specified | PASS |
| T9.7 | `--skip-*` flags: all four together → all counts 0, every step `skipped`, exit 0, no `dist/`; `--skip-monitor` alone → monitor skipped, sitegen still runs | 0.10 s | Both as specified | PASS |
| T9.8 | Failing monitor (stub raises) does not stop the jobs step: pre-existing job completes (extracted 1), publish runs (published 1), exit 0, failure in summary `errors` + `system_logs` ERROR row | 0.17 s | Isolation proven | PASS |
| T9.9 | `cf_pages_deploy.py` with no token: exit 1, message names `CLOUDFLARE_API_TOKEN`, **no network call** (mocked `urlopen` never invoked); same via real CLI subprocess | 0.17 s | Clear failure, zero calls | PASS |
| T9.10 | No workflow file contains a literal token (no `ghp_`/`github_pat_`, no `Bearer <value>`, secrets only inside `${{ }}`); deploy script reads the token from env only | <0.01 s | Clean | PASS |
| T9.11 | `run_jobs --retry-failed`: failed job requeued to `pending`, attempts 0, error cleared; without the flag it stays failed | 0.17 s | Both as specified | PASS |
| T9.12 | Cycle cannot start (migrations raise) → exit 1, no `last_cycle.json` | <0.01 s | Exit 1, no summary | PASS |
| T2.1–T2.9 | Phase 2 regression | — | All 9 pass unchanged | PASS |
| T3.1–T3.18 | Phase 3 regression | — | All 38 pass unchanged | PASS |
| T4.1–T4.18 | Phase 4 regression | — | All 44 pass unchanged | PASS |
| T5.1–T5.17 | Phase 5 regression | — | All 23 pass unchanged | PASS |
| T6.1–T6.23 | Phase 6 regression | — | All 25 pass unchanged | PASS |
| T7.1–T7.13 | Phase 7 regression | — | All 14 pass unchanged | PASS |
| T8.1–T8.28 | Phase 8 regression | — | All 28 pass unchanged | PASS |

**Total: 196 passed in 18.40 s** (final run 2026-11-29 ~16:58 PKT;
Phase 9 alone: 15 passed in 2.47 s).

One test bug found and fixed during the run (production code was
not at fault): T9.5's first version asserted every line mentioning
`CLOUDFLARE_API_TOKEN`, including the header comment that names
the secret — the test now skips comment lines and checks code
lines only. One test-design fix as well: the fake extractor in
T9.6/T9.8 initially returned the `extracted` result without
updating the article row, so the publish step found nothing — the
fake now marks the article `extracted` like the real extractor
does.

---

## 9. End-to-end proof (real CLI, copy of the production DB)

`python -m backend.app.run_cycle --db /tmp/ane-phase9-copy.db
--dry-run --max-feeds 2 --skip-jobs --skip-publish --skip-sitegen`
→ exit 0 in 3.9 s: 2 sources checked, 2 ok, 0 failed, 8 would-be
articles discovered (the per-run cap), jobs/publish recorded as
skipped `dry_run`, summary written to `/tmp/last_cycle.json`. The
live `data/ane.db` was never opened for writing — sha256
`43cc7c2f…d9ad3c7` identical before and after, the same value
Phases 5–8 recorded. (The two feeds fetched live from this VM;
the dry-run wrote nothing.)

---

## 10. Open points / decisions for the parent

1. **Nothing is blocked for the next phase.** Scheduling is built,
   tested, and proven locally; the pipeline now has a single entry
   point and four workflows ready to go live.
2. **Going live is a Phase 13 step, not this phase's.** It needs:
   the repo created under `lawmint2018-commits` (pending with the
   parent), this code pushed, the `CLOUDFLARE_API_TOKEN` repo
   secret and the `CF_ACCOUNT_ID` repo variable set, and a fresh
   Pages project `usnews7` (created automatically by the first
   deploy) with the domain re-attached. Until then the workflows
   are files in the workspace, not running automation.
3. **PyYAML is a test-only dependency** (`backend/
   requirements-test.txt`): the workflow tests parse YAML with
   `yaml.safe_load` instead of a hand-rolled subset parser, which
   would silently misread real YAML and end up testing the parser
   instead of the workflows. The runtime never imports it, so it
   stays out of `backend/requirements.txt`.
4. **Deploy freshness is ~2 hours by design** (§4), not 15
   minutes — the Pages 500/month cap forces the batching. If the
   owner later wants faster deploys, the lever is the deploy cron
   (e.g. hourly = ~720/month, over the free cap — not free), not
   the collection cadence.

**Phase 9 verdict: COMPLETE.** No phase-9 test failed on the final run.
