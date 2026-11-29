# PHASE 2 — ARCHITECTURE AND DATABASE
## Autonomous News Intelligence, Collection and Publishing Engine
**Working slug:** `autonomous-news-engine` · **Workspace:** `~/workspace/autonomous-news-engine/`
**Date:** 2026-11-29 · **Status:** COMPLETE (tests T2.1–T2.9, all pass — see §6)

Phase 1 is the source of truth for architecture decisions (public-repo
Actions minutes, SQLite-in-repo, salvaged extraction worker, 15-min
cadence). This phase builds the foundation Phase 1 chose: typed config,
the SQLite engine/session layer, the full data model, and the migration
system. Nothing from the deleted USNews7 system was restored or reused
except the salvaged extraction worker already in `backend/worker/`.
No Zoho Catalyst anywhere. Zero budget, nothing paid.

---

## 1. Architecture

```
                    GitHub Actions (cron */15, public repo)
                    ┌─────────────────────────────────────────────┐
                    │  collect run (later phase)                  │
                    │    feeds ──► dedup ──► extract ──► images  │
                    │       │            │           │           │
                    │       └────────────┴───────────┴──► SQLite │
                    │  deploy run (batched, ≤16/day)              │
                    │    SQLite ──► static generator ──► dist/   │
                    └─────────────────────────────────────────────┘
                                   │                 │
                    ┌──────────────┘                 └──────────────┐
                    ▼                                               ▼
        data/ane.db  (SQLite, WAL)                    Cloudflare Pages
        committed to the repo;                       <project>.pages.dev
        the repo IS the datastore + backup           (direct upload)
                    │
                    ▼
        backend/app/  (this phase)
          config.py    env-only typed settings
          database.py  engine + sessions (WAL, FK ON)
          models.py    19 tables (18 domain + ledger)
          migrate.py   versioned .sql migrations
```

Principles carried over from Phase 1 and enforced here:

* **No live server.** The database is a file in the repo; the site is
  static; admin operations run through Actions workflow_dispatch.
* **The database enforces the rules, not just Python.** Status enums
  and uniqueness are `CHECK` / `UNIQUE` constraints in SQLite, so a
  bad write is rejected even from raw SQL (tests T2.5, T2.6 prove it).
* **Every function works.** No TODO stubs in the delivered modules.
* **No network in tests.** All tests run against tmp SQLite files.

## 2. What was built

| File | Lines | Contents |
|---|---|---|
| `backend/app/config.py` | 249 | Frozen `Settings` dataclass, loaded from `ANE_*` env vars only; defaults for every value; `validate()` rejects bad values. Covers DB/storage paths, 15-min cadence, per-run budgets (50 feeds, 8 new articles, 8 extractions, **3 Jina calls**), HD bar 1130px, word gate 200, timeouts (feed 20s / page 25s / image 15s), Jina pacing 20s / backoff 90s, retries, SQLite busy timeout, all four user-agents. No secrets in code. |
| `backend/app/database.py` | 127 | `get_engine()` (creates parent dirs, WAL + FK ON + `synchronous=NORMAL` + busy timeout on every connection, `check_same_thread=False`), `get_session()` context manager (commit on clean exit, rollback on error), `create_all()` dev/test helper. Works on a missing DB file and under concurrent readers. |
| `backend/app/models.py` | 615 | SQLAlchemy 2.0 models for all 19 tables (see §3). |
| `backend/app/migrate.py` | 237 | Migration runner + CLI (`status` / `migrate`, `--db`, `--target`). See §4. |
| `backend/migrations/0001_initial_schema.sql` | 323 | Initial schema, **generated from `models.py`** (not hand-written), so the two cannot drift. Test T2.8 proves they match. |
| `backend/tests/test_phase2.py` | 325 | 9 pytest tests, IDs T2.1–T2.9. |
| `backend/tests/conftest.py` | 5 | Makes the project root importable. |
| `backend/requirements.txt` | 3 | `SQLAlchemy==2.1.9` (the only runtime dependency added this phase). |
| `backend/app/__init__.py`, `backend/__init__.py` | 0 | Package markers. |

## 3. Data model (spec §17)

19 tables: the 18 domain tables plus `schema_migrations` (the ledger).
The task text said "18 tables"; the §17 list it enumerates actually
contains 18 domain tables, and the ledger is a 19th table the runner
owns. Test T2.3 asserts exactly that set.

| Table | Purpose / key fields |
|---|---|
| `sources` | §7 registry: feed URL + alternates, site URL, country, language, category, feed format, interval, timeout, retry/rate limits, active flag, last-checked/success/discovered, last error, permission flags, extraction + publication rules (JSON) |
| `source_permissions` | One row per (source, permission kind): allowed, basis (public_domain/cc/license/terms/unknown), notes, checked_at. Unique (source_id, permission_kind) |
| `source_checks` | One health-check observation per fetch: status (ok/error/timeout/blocked/empty), HTTP status, items found/new, duration, error |
| `articles` | Canonical/normalized/original URLs, fingerprint (unique, SHA-256 dedup key), content hash, discovery/publication/modification timestamps, processing status enum, content mode A/B/C, word counts (stored + raw), extraction evidence + extractor, permission flags, summary, body. Unique (source_id, canonical_url) |
| `article_versions` | Body history. Unique (article_id, version_number) |
| `article_metadata` | 1:1 SEO/descriptive metadata: author, language, seo title/description, keywords, reading time, extra JSON |
| `images` | URL (unique), **measured** width/height, file size, content type, credits, permission status, local path |
| `article_images` | Article↔image link with role (hero/inline/thumbnail). Unique (article_id, image_id, role) |
| `categories` | Slug (unique), self-referencing parent |
| `tags` | Slug (unique) |
| `article_tags` | Composite PK (article_id, tag_id) |
| `stories` | Story clusters: slug (unique), title, summary, category |
| `story_articles` | Composite PK (story_id, article_id), position, is_primary |
| `processing_jobs` | §15 queue: type, priority (low/normal/high/urgent), **status enum** (pending/queued/running/retrying/completed/failed/cancelled/dead), attempts/max attempts, payload, created/started/completed/next-retry timestamps, last error, result |
| `processing_attempts` | One row per job attempt. Unique (job_id, attempt_number) |
| `publication_logs` | Publish/unpublish/update events: action, destination, detail |
| `system_logs` | Structured app log: level (DEBUG..CRITICAL), component, message, context JSON |
| `admin_users` | Username (unique), **password hash only** (never plaintext), role, active, last login |
| `schema_migrations` | Ledger: version (PK), description, applied_at |

Indexes on the columns the pipeline queries: `articles`
(processing_status, published_at, source_id, slug, created_at,
fingerprint, content_hash), `processing_jobs` (status, job_type,
created_at, next_retry_at), `source_checks` (source_id, checked_at),
`publication_logs` (article_id, created_at), `system_logs` (level,
created_at; component; created_at), `images` (permission_status),
`stories` (created_at). Verified by T2.7 against `sqlite_master`.

Delete behaviour: child rows meaningless without a parent CASCADE
(versions, tag links, attempts, checks); a source with articles
RESTRICTs deletion; image source links SET NULL.

## 4. Migration system — the Alembic decision

**Chosen: a ~150-line purpose-built runner over numbered `.sql`
files, not Alembic.** Reasons, recorded here so a later phase can
revisit them with the facts in hand:

1. One database, one file, one project. Alembic's value is
   multi-database / multi-environment schema management; we have a
   single SQLite file migrated by GitHub Actions.
2. No extra dependency or scaffold (`env.py`, `script.py.mako`,
   autogenerate) for a job that is "apply numbered files in order".
3. The runner is readable in one sitting by a future agent, and its
   behaviour is fully covered by tests (T2.3, T2.4, T2.8).
4. The initial schema is *generated from the models*, so model and
   migration cannot drift; T2.8 fails the build if they ever do.

Rules (also in `migrate.py`'s docstring): files are
`NNNN_description.sql` in `backend/migrations/`, applied in filename
order, each inside a single transaction with its ledger row written in
the same transaction (all-or-nothing); never edit an applied
migration, add a new one; the runner is idempotent; `status` reports
current version + pending files without applying anything;
`schema_migrations` is owned by the runner (`CREATE TABLE IF NOT
EXISTS`) and is not part of any migration file. CLI:

```
python -m backend.app.migrate status [--db PATH]
python -m backend.app.migrate migrate [--db PATH] [--target VERSION]
```

Revisit if the project ever grows a second database or a live server.

## 5. Module map for the later phases

Phase 2 delivers the shaded rows; the rest are planned modules that
build on these exact interfaces (do not rename them without a
migration + a test update).

```
backend/
  app/
    config.py        ✅ Phase 2 — Settings (frozen dataclass)
    database.py      ✅ Phase 2 — engine, get_session()
    models.py        ✅ Phase 2 — 19 tables
    migrate.py       ✅ Phase 2 — migration runner + CLI
    sources.py       ⏳ registry load/validate + seed data (uses Source)
    collector.py     ⏳ feed fetch, dedup by fingerprint, job enqueue
    extractor.py     ⏳ thin adapter over salvaged backend/worker/
                     (trafilatura → readability → Jina, ≤3/run)
    images.py        ⏳ download, Pillow measure/resize, HD bar 1130
    jobs.py          ⏳ queue worker: claim/run/retry/dead-letter
                     (ProcessingJob + ProcessingAttempt, §15 lifecycle)
    publisher.py     ⏳ gate checks (200 words, HD image, permissions)
                     + publish + PublicationLog
    sitegen.py       ⏳ static generator → dist/ + /api/*.json
    admin.py         ⏳ generated dashboard from live DB figures
    health.py        ⏳ watchdog: freshness, drought alerts, status page
  worker/            ✅ salvaged (Phase 1) — extraction ladder, proven
  migrations/
    0001_initial_schema.sql  ✅ Phase 2
    0002_*.sql               ⏳ one file per future schema change
  tests/
    test_phase2.py   ✅ Phase 2 (T2.1–T2.9)
    test_phaseN.py   ⏳ one file per later phase, same ID convention
```

Cross-phase contracts a later phase must respect: settings come only
from `ANE_*` env vars; the DB is opened only through
`database.get_engine()` / `get_session()` (never raw `sqlite3` in app
code, except the migration runner); schema changes are new numbered
migrations, never edits to `0001`; job status values are the §15 enum
in `models.JOB_STATUSES` — changing them needs a migration that
rewrites the CHECK constraint.

## 6. Phase 2 tests (all executed, none assumed)

Run in a clean venv (`/tmp/ane-phase2-venv`, Python 3.12.3) with
**only pytest 9.2.0 + SQLAlchemy 2.1.9 installed** (plus their
transitive deps). No network calls in any test; all databases are tmp
files. First run (15:12:14 PKT) failed 4 tests on test-code bugs only
(missing `session.rollback()` after an expected `IntegrityError`,
and a wrong `PRAGMA index_info` column index); the production modules
were not at fault. Fixed the tests, re-ran clean.

| Test ID | Description | Time (actual) | Outcome | Result |
|---|---|---|---|---|
| T2.1 | Config loads with defaults and env overrides; bad values rejected | <0.01 s | Defaults 15 min / 50 feeds / 8 extractions / 3 Jina / 1130px / 200 words; overrides applied; `ValueError` on bad input | PASS |
| T2.2 | Engine creates a fresh DB with WAL + foreign keys enforced | 0.08 s | Parent dirs created; `journal_mode=wal`, `foreign_keys=1`; FK violation raises `IntegrityError` | PASS |
| T2.3 | All tables exist after migration | 0.01 s | 18 domain tables + `schema_migrations` = 19; model set identical | PASS |
| T2.4 | Migration runner is idempotent | 0.01 s | Run twice: `['0001']` then `[]`; 1 ledger row; status shows no pending | PASS |
| T2.5 | Unique constraint rejects duplicate (source_id, canonical_url) | 0.02 s | Duplicate rejected; same URL under another source allowed; 2 rows total | PASS |
| T2.6 | Job status accepts only the §15 enum values | 0.02 s | All 8 statuses insert; `bogus-status` rejected by CHECK constraint | PASS |
| T2.7 | Required indexes exist | <0.01 s | All 13 expected indexes present in `sqlite_master` on the right table/columns | PASS |
| T2.8 | Migration schema matches the models (no drift) | 0.02 s | `sqlite_master` dump from migrated DB identical to `create_all()` dump | PASS |
| T2.9 | Concurrent readers work against a WAL database | 0.02 s | Two engines read/write the same DB; second reader sees both committed rows | PASS |

**Total: 9 passed in 0.63 s** (final run 2026-11-29 15:12:41 PKT).

## 7. Open points / decisions for the parent

1. **No spec file was found in the workspace.** The task cites spec
   §7/§15/§17, but no spec document exists under
   `~/workspace/autonomous-news-engine/` or the goal workspace. The
   enum values (job statuses, article statuses, content modes,
   permission/check/log levels) were chosen from the task text and are
   documented in `models.py`. If the real spec §15 enum differs, it
   is a one-line change in `models.py` plus a new migration rewriting
   the CHECK constraint — flag it now rather than after later phases
   build on these values.
2. **Table count wording:** the task says "18 tables" but enumerates
   18 domain tables; with the `schema_migrations` ledger the database
   holds 19. Nothing is missing; the report states the count both ways.
3. **Owner decisions D1–D3 from Phase 1 (public vs private repo,
   brand name, Cloudflare token as a repo secret) are still open**
   and still block Phase 13 (deploy) only — nothing in Phase 2
   depends on them (`project_name` defaults to the proposed
   "OpenWire" and is one env var away from changing).
4. **Nothing is blocked for the next phase.** The collector phase can
   start against this schema as-is.

**Phase 2 verdict: COMPLETE.** No phase-2 test failed on the final run.
