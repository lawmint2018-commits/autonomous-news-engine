# PHASE 7 — PERSISTENT JOB PROCESSING
## Autonomous News Intelligence, Collection and Publishing Engine
**Brand:** USNews7 · **Domain:** usnews7.com (owner decision D2, 2026-11-29 — new build, not a restore)
**Workspace:** `~/workspace/autonomous-news-engine/`
**Date:** 2026-11-29 · **Status:** COMPLETE (tests T7.1–T7.13, 14 test items, all pass — see §7)

Phase 2 (models, migrations), Phase 3 (monitor), Phase 4 (discovery),
Phase 5 (extractor) and Phase 6 (image store) are the source of truth;
Phase 7 builds on them unchanged except for the two documented test
updates and the migration-0003 schema change (§6). No Zoho Catalyst
anywhere. Zero budget, nothing paid. Every test below was executed;
none is reported as passed without running.

---

## 1. What was built

| File | Lines | Contents |
|---|---|---|
| `backend/app/services/queue_manager.py` | 500 | The queue: `enqueue`, `claim`, `complete`, `fail`, `backoff`, `cancel`, `list_failed`, `retry_job` (§2) |
| `backend/app/services/recovery_manager.py` | 164 | `recover_stuck` + `stuck_report` (§3) |
| `backend/app/workers/run_jobs.py` (+ `__init__.py`) | 453 | The worker loop + CLI (§4) |
| `backend/migrations/0003_queue_leases.sql` | 97 | Lease columns + extended status CHECK (§5) |
| `backend/tests/test_phase7.py` | 846 | 14 pytest items, IDs T7.1–T7.13 |
| `backend/app/models.py` | +2 cols, +2 statuses | `ProcessingJob.lease_expires_at`, `worker_id`; `JOB_STATUSES` gains `processing`, `retry_scheduled` (§5) |
| `backend/tests/test_phase2.py` | 2 edits | T2.4 version list, T2.8 dump normalisation (§6) |
| `backend/tests/test_phase4.py` | 1 edit | T4.17 version assertion (§6) |

---

## 2. Queue design (`queue_manager.py`)

### 2.1 Statuses — the Phase 2 enum, extended

The Phase 2 `processing_jobs.status` CHECK held the §15 values
`pending / queued / running / retrying / completed / failed /
cancelled / dead`. The Phase 7 brief names the live states
`processing` (claimed by a worker) and `retry_scheduled` (waiting
for `next_retry_at`). Rather than overloading the old names, Phase 7
adds both values to the CHECK (migration 0003, §5) and keeps the
Phase 2 values as retained synonyms — no existing row becomes
invalid, and Phase 7+ code writes only `pending`, `processing`,
`retry_scheduled`, `completed`, `failed`, `cancelled`.

Lifecycle:

```
pending ──claim──▶ processing ──complete──▶ completed
   ▲                  │  ╲
   │                  │   ╲─fail, retryable, attempts < max──▶ retry_scheduled
   │                  │                                (claimable once due)
   │                  ╰─fail, non-retryable or exhausted──▶ failed (review queue)
   ╰──retry_job (manual, attempts reset to 0)── failed
pending / retry_scheduled ──cancel──▶ cancelled
processing + expired lease ──recover_stuck──▶ retry_scheduled | failed (§3)
```

### 2.2 Enqueue — idempotent

`enqueue(session, article_id, source_id, job_type, priority=0,
max_attempts=3, run_after=None)`:

* **Idempotent per `(article_id, job_type)`** while a job for that
  pair is `pending` / `processing` / `retry_scheduled` — the existing
  job is returned, never a duplicate. The match reads
  `payload.article_id` (SQLite `json_extract`), so it also dedups
  against jobs enqueued by Phase 4 discovery, which carry the same
  payload shape. Terminal jobs do not block: a completed/failed/
  cancelled job for the pair allows a fresh enqueue (re-extraction).
  `article_id=None` (e.g. a `collect` job) skips dedup and always
  inserts.
* **Priority** accepts an int (`<0` low, `0` normal, `1` high, `≥2`
  urgent) or an enum string; anything else raises `ValueError`.
  `max_attempts < 1` raises `ValueError`.
* **`run_after` in the future schedules the job**: it is created as
  `retry_scheduled` with `next_retry_at=run_after`, so the claim
  rule (due retries only) keeps it out of workers' hands until then.

### 2.3 Claim — atomic, leased

`claim(session, worker_id, limit=5, types=None, now=None)`:

* **Claimable:** `pending` jobs, plus `retry_scheduled` jobs whose
  `next_retry_at` has been reached. Ordered by priority weight
  (urgent 3, high 2, normal 1, low 0 — a `CASE` expression, so the
  order is the real priority order, not alphabetical) then
  `created_at` ASC, `id` ASC.
* **Claim marks** `processing`, `started_at=now`, `worker_id`, a
  lease of **10 minutes** (`lease_expires_at = now + 600 s`), clears
  `next_retry_at`, and **increments `attempts` by one: claiming
  consumes an attempt**. `complete` / `fail` then write the
  `processing_attempts` row for that attempt number.
* **Atomicity:** SQLite has no `SELECT … FOR UPDATE`, so the select
  + update run inside one `BEGIN IMMEDIATE` transaction on a
  dedicated raw connection, which takes the database write lock up
  front. Two workers racing serialize on the lock; the second sees
  the jobs already `processing` and claims nothing. The claim
  transaction commits before the function returns; the caller's
  session is expired and the claimed rows reloaded. Test T7.3b
  proves the race with two threads on separate engines/sessions.
* **Guard (found by testing, §6):** claiming on a session that
  holds flushed-but-uncommitted writes would deadlock the claim
  against the caller's own session for the whole busy timeout
  (30 s). `claim` therefore raises `ValueError` immediately when
  the caller's session has unflushed changes (`session.new /
  dirty / deleted`) or an open write transaction (detected via the
  DBAPI connection's `in_transaction` — True after a flushed write,
  False after a mere SELECT, so read-only use is fine). The worker
  always claims on fresh sessions.

### 2.4 Complete / fail — nothing is silently discarded

* `complete(session, job, result)` — `completed` + `completed_at` +
  result JSON, lease released (`lease_expires_at=None`,
  `worker_id` kept as the audit record), and a `completed`
  `processing_attempts` row for the claimed attempt number.
* `fail(session, job, error, retryable=True)` — always writes the
  `failed` attempt row with the error first. Then: retryable AND
  `attempts < max_attempts` → `retry_scheduled` with
  `next_retry_at = now + backoff(attempts)`; otherwise → `failed`
  (terminal, `completed_at` set). A `failed` job lands in the
  failed-job review queue (`list_failed`, oldest first, with its
  error in `last_error` and full history in `processing_attempts`);
  it is never discarded. The lease is released in both cases.

### 2.5 Backoff — exponential with jitter

`backoff(attempt, rng=None, seed=None)` — pure function:

```
base = min(3600, 60 * 2**(attempt-1))   # attempt <= 0 counts as 1
return base * uniform(0.75, 1.25)       # +/-25% jitter
```

Attempt 1 → ~60 s (45–75), attempt 2 → ~120 s (90–150), attempt 3
→ ~240 s (180–300), attempt 7+ → base capped at 3600 s, jittered
to 2700–4500 s. The cap applies to the base and the jitter is
applied after it — that is the brief's formula read literally
(`min(3600, …)` seconds ±25%). Pass `rng` (a `random.Random`) or
`seed` for deterministic tests. Jitter exists so a burst of
failures does not retry in lockstep.

### 2.6 Cancel / failed queue / manual retry

* `cancel(session, job_id)` — `pending` / `retry_scheduled` →
  `cancelled` (lease cleared). Anything else raises `ValueError`:
  a `processing` job must finish or be recovered first —
  cancelling it under a live worker would lose the work. Unknown
  id returns `None`.
* `list_failed(session)` — all `failed` jobs, oldest first.
* `retry_job(session, job_id)` — a `failed` job only (anything else
  raises `ValueError`): resets `attempts` to 0, status `pending`,
  clears error/result/timestamps/lease/worker. Unknown id → `None`.

---

## 3. Recovery rules (`recovery_manager.py`)

`recover_stuck(session, now=None)` — the §24 rule:

* Finds `processing` jobs with `lease_expires_at < now` (crashed
  workers, killed runs, Actions timeouts), oldest first.
* For each: writes a `processing_attempts` row (status `failed`,
  error `lease_expired: worker … held job … past lease …`) for the
  attempt that was claimed. **`attempts` is NOT changed** — the
  attempt was already counted when it was claimed, so a job that
  keeps crashing still reaches `max_attempts` and lands in the
  failed queue instead of looping forever.
* `attempts < max_attempts` → `retry_scheduled` with
  `next_retry_at = now + backoff(attempts)` (lease released);
  otherwise → `failed` (terminal, `completed_at` set).
* Returns `{"recovered": n, "failed": m, "job_ids": [...]}`.
  Flushes; the caller commits.

`stuck_report(session, now=None)` — `{"by_status": {…},
"stuck_processing": n, "processing_without_lease": n,
"oldest_stuck_job": {id, job_type, worker_id, lease_expires_at,
started_at, attempts, max_attempts} | None}`. A `processing` job
with a NULL lease (legacy rows, claimed before migration 0003)
cannot be judged by its lease, so it is counted separately instead
of being silently ignored; `recover_stuck` acts only on expired
leases, per the spec rule.

**Recovery runs at the START of every worker run** (`run_jobs`
calls `recover_stuck` before claiming anything), so a crashed run
never blocks the queue: the next run picks the work back up after
its backoff.

---

## 4. Worker loop (`backend/app/workers/run_jobs.py`)

CLI:

```
python -m backend.app.workers.run_jobs --db <path>
    [--max-jobs N] [--max-seconds S] [--types extract ...]
    [--worker-id NAME]
```

Defaults: `--max-jobs 5`, `--max-seconds 240` (inside the ~4-minute
Actions budget), `--worker-id run_jobs-<pid>`. Runs migrations on
the given DB first (idempotent), resets the Phase 5 Jina budget.

Run order, every run:

1. **Recovery first** — `recover_stuck`, before any claim.
2. **Claim / dispatch loop** — claim in batches of at most 5 (up
   to `--max-jobs` total, restricted by `--types` when given),
   dispatch each claimed job, record the outcome with `complete` /
   `fail`. Each job runs in its own session, so one job's failure
   (or unexpected exception — recorded as a retryable `worker
   error:` failure in a fresh session) never stops the run and
   never loses another job's result.

Dispatch table:

| `job_type` | Behaviour |
|---|---|
| `extract` | Phase 5 `extract_article(article, source, session, settings)`. On `extracted`: for Mode A articles with a picked image, the Phase 6 image store — `fetch_feed` → `validate_image` (one-shot fetcher, bytes reused, no second download) → `process_image` → `store_image`. An image-store failure does **not** fail the job (extraction already succeeded); it is recorded in the job result as `image_stored=False` + `image_error`. On `extraction_failed`: retryable only for transient errors (`timeout`, `fetch_failed`, HTTP 5xx); blocks, 4xx, `too_short` / `no_body` go straight to the failed queue. Missing article/source in the payload → fail non-retryable. |
| anything else | Fail non-retryable with `unknown job_type: '<type>'`. |

**Time budget:** `--max-seconds` is checked before every claim
and before every job starts. When it is spent the worker stops
claiming, releases already-claimed but unstarted jobs back to
`pending` (their claim attempt is undone — `attempts`
decremented, lease cleared — because no attempt row was written
and no work was done), and exits 0. A job already started always
runs to completion.

**Exit codes:** 0 = the worker ran clean — even when individual
jobs failed (those are recorded in the queue, not crashes). 1 =
the worker itself crashed (database unusable, recovery failed, …).

**Logging:** every claim / complete / fail / recovery / release is
a structured JSON line on stdout (`ts`, `level`, `component:
run_jobs`, `event`, `job_id`, …) **and** a `system_logs` row
(component `run_jobs`).

**Concurrency:** safe to run alongside the monitor (separate
process, same DB — WAL mode) and safe to kill mid-run: claimed
jobs hold a 10-minute lease and the next run recovers them.

---

## 5. Schema change — migration 0003

`backend/migrations/0003_queue_leases.sql` does two things to
`processing_jobs`, both additive for stored rows:

* Adds `lease_expires_at DATETIME NULL` and `worker_id
  VARCHAR(100) NULL` (model fields added in the same positions).
* Extends the status CHECK with `processing` and
  `retry_scheduled`, keeping all Phase 2 values.

SQLite cannot ALTER a CHECK constraint, so the table is rebuilt —
and the rebuild order matters, proven the hard way (§6):

* A plain `ALTER TABLE … RENAME` rewrites the
  `processing_attempts.job_id` foreign key to point at the
  renamed-aside table (the `PRAGMA legacy_alter_table=ON` switch
  does **not** prevent this when foreign keys are enforced), and
  dropping the aside table then strands the FK — T2.8 caught this.
* A plain `DROP TABLE` of the old parent would cascade-delete the
  `processing_attempts` audit rows — verified by experiment.
* The shipped order: rename `processing_jobs` aside → create the
  new table → copy every row → **rebuild `processing_attempts`
  with its FK naming `processing_jobs` again, copying every
  attempt row** → drop the old attempts table → rename the new one
  in → only then drop the aside table → recreate the indexes.
  The CREATE TABLE / CREATE INDEX text is byte-identical (modulo
  whitespace) to what `models.py` generates via `create_all()`,
  so T2.8 still passes.

Verified on a copy of the production DB (`data/ane.db`, 8 jobs):
migration applies cleanly, all 8 jobs survive, and 2 seeded
attempt rows (including a `running` one) survive with the FK
still naming `processing_jobs` and `PRAGMA foreign_key_check`
clean. The production file was never opened for writing — sha256
`43cc7c2f…d9ad3c7` identical before and after.

---

## 6. Changes to earlier phases (deliberate, recorded)

1. **`models.py`**: `JOB_STATUSES` gains `processing` /
   `retry_scheduled` (§2.1); `ProcessingJob` gains
   `lease_expires_at` / `worker_id` (§5). No other model changed.
2. **T2.4** (Phase 2): the first-run migration list is now
   `["0001", "0002", "0003"]`, 3 ledger rows, current `0003` —
   the same update pattern Phase 4 used when 0002 landed. The
   test still proves exactly what it proved before (idempotency,
   ledger integrity).
3. **T2.8** (Phase 2): the migrated-vs-model dump comparison now
   also strips double quotes. SQLite stores a renamed table's
   name quoted (`CREATE TABLE "processing_attempts" …`) while
   `create_all()` emits it unquoted — a formatting artifact of
   the 0003 rebuild, same class as the whitespace difference
   Phase 4 already normalised. No double-quoted string literal
   exists in this schema's DDL, so stripping quotes cannot hide a
   real difference.
4. **T4.17** (Phase 4): the current-version assertion is now
   `0003` (the 0002 columns are what the test proves).
5. **Claim guard** (§2.3): `claim` raises `ValueError` on a
   session with uncommitted changes or an open write transaction,
   instead of hanging for the 30 s busy timeout. Found by the
   T7.5/T7.6 failures: the first versions of those tests claimed
   in the same session that had just flushed inserts, and the
   claim blocked on the session's own write lock. The tests were
   fixed to claim on fresh sessions (the worker's real usage),
   and the guard was added so the mistake fails fast with a clear
   message instead of a 30-second hang.
6. **Backoff cap reading** (§2.5): the cap applies to the base,
   jitter after it — the T7.1 bounds were corrected from
   2700–3600 s to 2700–4500 s for capped attempts (the code was
   right, the test bound contradicted the stated formula).

---

## 7. Phase 7 tests (all executed, none assumed)

Clean venv (`/tmp/ane-phase5-venv`, Python 3.12.3) with pytest
9.2.0 plus the Phase 2–7 requirements. No network in any test:
article-page fetches are monkeypatched
(`article_extractor.extract_url`), image fetches are monkeypatched
(`run_jobs.fetch_feed` returning Pillow-generated JPEG bytes);
every database is a tmp file. Final full run:
**153 passed in 12.52 s** (9 Phase 2 + 38 Phase 3 + 44 Phase 4 +
23 Phase 5 + 25 Phase 6 + 14 Phase 7). Per-test times below are
the measured `call` durations from the final Phase 7 run
(14 passed in 4.68 s); T7.1 took < 0.01 s.

| Test ID | Description | Time (actual) | Outcome | Result |
|---|---|---|---|---|
| T7.1 | Backoff math: attempt 1 → 45–75 s, 2 → 90–150 s, 3 → 180–300 s, 7+/10/100 → 2700–4500 s (capped base + jitter); deterministic under a fixed seed; jitter varies | <0.01 s | All bounds hold over 20 seeds; same seed → same value | PASS |
| T7.2 | Enqueue idempotency: same article+type twice → 1 job (same id); different type → 2nd job; discovery-shaped row deduped; terminal job does not block a fresh enqueue; future `run_after` → `retry_scheduled`; priority int 2 → `urgent`; bad priority / `max_attempts=0` → `ValueError` | 0.20 s | All as specified | PASS |
| T7.3 | Claim ordering + due retries: priority (urgent, normal, normal, low) then created_at; future retry skipped, due retry claimed; claim sets `processing` + `started_at` + `worker_id` + ~10 min lease, attempts 1; second claim empty | 0.17 s | Order + lease + attempts as specified | PASS |
| T7.3b | Claim race: two threads, separate engines/sessions, one pending job → claimed exactly once | 0.07 s | `claimed == [job_id]` across both workers; `attempts == 1` | PASS |
| T7.4 | Lease recovery: expired-lease job requeued (`retry_scheduled`, attempts preserved = 1, `next_retry_at` in future); exhausted job (3/3) → `failed`; `lease_expired` attempt row written; `stuck_report` counts 2 stuck / oldest named before, 0 after | 0.09 s | Recovery + report as specified; healthy leased job untouched | PASS |
| T7.5 | Max attempts → failed + `list_failed`: 3 claim+fail cycles → `failed`, in `list_failed` with `last_error "boom 2"`, 3 attempt rows numbered 1–3; non-retryable failure → `failed` on attempt 1; `list_failed` oldest first | 0.11 s | All as specified | PASS |
| T7.6 | Manual retry: failed job → `pending`, attempts 0, error/result/lease/worker cleared; retrying a non-failed job → `ValueError`; unknown id → `None` | 0.07 s | All as specified | PASS |
| T7.7 | Unknown job type (worker): `bogus` job → `failed` non-retryable with `unknown job_type` error, 1 attempt row; worker exits 0; `system_logs` has `run_jobs` rows | 0.08 s | Exit 0, job failed, not rescheduled | PASS |
| T7.8 | Max-seconds respected: 0.5 s budget, 0.6 s extraction, 3 jobs → 1 completed, 2 released to `pending` with attempts 0 and no lease; worker exits 0 | 0.73 s | Exactly 1 completed, 2 pending | PASS |
| T7.9 | Recovery-before-claim: stuck job (expired lease) recovered to `retry_scheduled` (NOT processed — its article body stays `None`), pending job completed (body stored, 300 words) in the same run | 0.11 s | Recovery ran before claiming | PASS |
| T7.10 | Integration monitor → worker: stub feeds discover 3 articles (2 Mode A + 1 Mode B) + 3 extract jobs; `run_jobs` completes all 3 — Mode A bodies stored (300 words, version rows) + image files on disk (1 stored image row shared by both Mode A articles, 2 JPEG files), Mode B excerpt only (≤ 200 chars, body `None`); 0 jobs left pending/processing/retry_scheduled; 3 `completed` attempt rows | 0.40 s | 3/3 completed, 0 stuck | PASS |
| T7.11 | Migration 0003: `lease_expires_at` + `worker_id` columns exist; status CHECK accepts `processing` / `retry_scheduled`; `bogus-status` still rejected; current version `0003`, no pending | 0.05 s | All as specified | PASS |
| T7.12 | CLI via subprocess: `python -m backend.app.workers.run_jobs --db <tmp> --max-jobs 1` exits 0, unknown-type job failed | 1.46 s | Exit 0, job failed | PASS |
| T7.13 | Cancel rules: pending / retry_scheduled → `cancelled`; processing / completed → `ValueError`; unknown id → `None` | 0.06 s | All as specified | PASS |
| T2.1–T2.9 | Phase 2 regression | 0.01–0.03 s each | All 9 pass unchanged (T2.4/T2.8 updated per §6) | PASS |
| T3.1–T3.18 | Phase 3 regression | 0.01–0.47 s each | All 38 pass unchanged | PASS |
| T4.1–T4.18 | Phase 4 regression | <0.01–0.09 s each | All 44 pass unchanged (T4.17 updated per §6) | PASS |
| T5.1–T5.17 | Phase 5 regression | <0.05–1.16 s each | All 23 pass unchanged | PASS |
| T6.1–T6.23 | Phase 6 regression | <0.01–0.36 s each | All 25 pass unchanged | PASS |

**Total: 153 passed in 12.52 s** (final run 2026-11-29 ~16:15 PKT).

---

## 8. End-to-end proof (monitor → worker)

Test T7.10 is the proof, run against a tmp DB with mocked HTTP
only: the Phase 3 monitor cycle (stub RSS feeds) discovers 3
articles and enqueues 3 `extract` jobs; the real worker entry
point (`run_jobs.main`, `--types extract`) then completes all 3.
Mode A articles end with stored bodies (300 words), version rows,
and their hero image validated/processed/stored on disk; the Mode
B article ends with its feed excerpt only and no stored body; no
job is left pending, processing, or retry_scheduled. The
production `data/ane.db` was never opened for writing (sha256
unchanged, §5).

---

## 9. Open points / decisions for the parent

1. **Nothing is blocked for the next phase.** The queue, recovery
   and worker are built, tested, and proven end to end; the
   publisher gate (Phase 8) can build on `enqueue` / `claim` /
   `list_failed` and on the `extract` job type.
2. **No lease renewal exists in this phase.** A job whose
   extraction legitimately runs longer than the 10-minute lease
   (a very slow article fetch + Jina pacing can approach it)
   would be recovered and re-run while the first worker is still
   working on it. If a later phase sees long extractions, add a
   heartbeat that extends `lease_expires_at` — the column and
   the recovery rule already support it.
3. **The worker claims in batches of 5 but processes jobs one at
   a time** (one session per job). Throughput is fine at the
   current budgets (≤ 8 extractions/run); parallel dispatch is a
   later-phase optimisation, not a correctness gap.
4. **Legacy statuses `running` / `retrying` are retained but
   never written** by Phase 7+ code. They exist only so old rows
   stay valid. A future cleanup migration could rewrite any such
   rows to `processing` / `retry_scheduled` and drop the old
   values — not done here, because no such rows exist in the live
   DB (all 8 live jobs are `pending`).
5. **No spec file was found in the workspace** (as in Phase 2):
   the task cites spec §15/§24, but no spec document exists
   under `~/workspace/autonomous-news-engine/`. The §15 enum
   extension and the §24 recovery rule implemented here follow
   the task text and the Phase 2 report's own note that changing
   the enum needs a migration rewriting the CHECK constraint —
   which is what 0003 does.

**Phase 7 verdict: COMPLETE.** No phase-7 test failed on the final run.
