# PHASE 10 — ADMIN DASHBOARD + MODE C SUMMARY WRITER
## Autonomous News Intelligence, Collection and Publishing Engine
**Brand:** USNews7 · **Domain:** usnews7.com (owner decision D2, 2026-11-29 — new build, not a restore)
**Workspace:** `~/workspace/autonomous-news-engine/`
**Date:** 2026-11-29 · **Status:** COMPLETE (tests T10.1–T10.15, 15 test items, all pass — see §7)

Phase 2 (models, config, migrations), Phase 5 (permission manager +
extractor), Phase 8 (sitegen + publishing engine) and Phase 9
(workflows) are the source of truth; Phase 10 builds on them
unchanged except for the documented additive extensions in §6. No
Zoho Catalyst anywhere. Zero budget, nothing paid. Every test below
was executed; none is reported as passed without running. No network
in any unit test.

---

## 1. What was built

| File | Lines | Contents |
|---|---|---|
| `backend/app/services/content_processor.py` | 508 | Mode C independent summary writer + CLI (§2) |
| `backend/app/sitegen/dashboard.py` | 799 | Admin dashboard generator + CLI (§3) |
| `backend/app/sitegen/build.py` | +18 lines | `--with-admin` flag + `with_admin` param (§6) |
| `backend/app/services/source_manager.py` | +110 lines | `toggle_source()` + `test_feed` CLI (§4) |
| `backend/app/services/publishing_engine.py` | +95 lines | `unpublish_article()` + CLI (§4) |
| `.github/workflows/manual.yml` | +45 lines | 3 new operations (§4) |
| `backend/tests/test_phase10.py` | 747 | 15 pytest items, IDs T10.1–T10.15 (§7) |

---

## 2. Part A — Mode C independent summary writer (spec §12)

`backend/app/services/content_processor.py` —
`write_independent_summary(article, session=None, settings=None)`.

### 2.1 The rules, and how each is enforced (not just documented)

The writer is template-based and runs entirely offline against the
database: **no external calls, no AI, no paid service.**

| Rule | Enforcement in code |
|---|---|
| Only verified stored facts | The only variable parts of the templates are stored facts: headline, feed description (used only as a sufficiency signal and for the overlap check — its words are never copied into the summary), publication date, source name, category, and `article_metadata` entities (author, tags, keywords, feed categories, `extra["entities"]`). |
| Never copy a source sentence verbatim | `has_verbatim_overlap(summary, description, n=9)`: if any 9-word sequence in the finished summary appears verbatim (case- and punctuation-insensitive) in the source description, the summary is refused — `summary_rejected`, reason recorded in `extraction_evidence` and `article_metadata.extra` (`summary_status="rejected"`, `summary_rejection_reason`), nothing stored, no version row. The check runs on the finished text, not on the templates, so a template that accidentally reproduces the description is still caught. |
| Never invent quotations, statistics, names, details | The templates contain no quotation marks and no numbers except the stored publication date. Every non-glue token must be a token of a stored fact: the complete permitted glue vocabulary is the frozen set `GLUE_WORDS` (35 words), and T10.2 asserts with an independent token check that a generated summary contains nothing else. |
| Thin facts → refuse, never pad | `_build_summary` assembles sentences only when their facts exist; if the result is under 40 words even after the two honest filler sentences (a date restatement, a description-presence statement — both used only when their fact exists), it returns None and the writer returns `insufficient_facts`. The article stays in review (`summary_status` stays `pending`, reason recorded); no invented context is added to reach the word count. |
| At least 40 words, 2+ sentences | `MIN_SUMMARY_WORDS = 40`; the assembled text is always ≥ 6 sentences when all facts are present, ≥ 2 in every success case. |
| No false attribution | The stored text itself starts with no false attribution: "On 29 November 2026, <Source> reported the following development: <headline>." and closes "The full account remains with <Source>, the original publisher of the story." The publisher labels it "Independent summary" on the page (Phase 8 sitegen). |

### 2.2 What success stores

* Summary text in `article_metadata.extra["independent_summary"]`
  (mirrored in `extraction_evidence["independent_summary"]`).
* `summary_status = "ready"` in **both** places — the exact
  locations the Phase 8 publisher reads (`summary_status()` checks
  evidence first, then metadata extra).
* One `article_versions` row (`extractor="independent_summary"`,
  `body_text` = the summary, `word_count` = words) noting the
  summary creation. Previous versions are never overwritten.
* Return `{"status": "ready", "words": n, "article_id": id}`.

Other returns: `{"status": "insufficient_facts", "reason": ...}`,
`{"status": "summary_rejected", "reason": ...}` (verbatim
overlap), `{"status": "refused", "reason": "not_mode_c"}` for a
non-Mode-C article. A refusal never stores a summary, never writes
a version row, and never changes the article's processing status.
A second call on an already-ready article returns
`{"status": "ready", ..., "already": True}` and writes nothing
(T10.15).

### 2.3 CLI

```
python -m backend.app.services.content_processor --article-id <id> --db <path>
python -m backend.app.services.content_processor --pending [--limit N] --db <path>
```

`--pending` processes Mode C articles whose `summary_status` is
`pending` (oldest discovered first, default 10/run, `--limit`
overrides), one committed session per article so one refusal never
loses another's summary. Exit 0 = ready (or the pending run
completed); 1 = refused; 2 = article not found. A `rejected`
article is not retried by `--pending` — its facts need a human
look first (see §8, open point O2).

### 2.4 Proof the gate is now open

T10.4 writes a summary for a Mode C fixture and then calls the
Phase 8 publisher on the same article: it publishes. Before this
phase every Mode C publish attempt refused `summary_pending`
(Phase 8, T8.9); the publisher refuses nothing new here — the
summary writer is what unblocks it, exactly as the brief required.

---

## 3. Part B — Admin dashboard (spec §21)

`backend/app/sitegen/dashboard.py` — `build_admin(db_path, out_dir,
site_url, brand, settings, now=None)`, CLI `python -m
backend.app.sitegen.dashboard --db <path> --out <dist/>`. Same
stdlib-only template approach as Phase 8 (plain Python string
templates, every value HTML-escaped, light theme, `#e04d1a`
accent, no external resources).

### 3.1 Pages

| Output | Contents |
|---|---|
| `admin/index.html` | Overview stat grid + collection times + deployment status + actions + source manager table (§3.2, §3.3) |
| `admin/articles.html` | Article manager, grouped by status (§3.4) |
| `admin/article/<public_id>.html` | One inspect page per article (§3.5); key is `public_id`, else the integer id |
| `admin/monitoring.html` | Monitoring screen (§3.6) |

### 3.2 Overview figures (all computed from the DB in `collect_stats`)

* Sources: total / active / inactive / healthy / failed /
  never-checked. Healthy = the source's most recent check was
  `ok`; failed = most recent check `error` / `timeout` /
  `blocked`; a last check of `empty` counts as neither (the feed
  answered but carried no items) — stated on the page.
* Articles: total, by status, discovered today (UTC), published
  today (UTC), published total, awaiting processing
  (`discovered`/`queued`/`extracting`/`image_pending`),
  extracted awaiting publish (`extracted`/`ready`).
* Failed jobs; images stored (local file) / measured (total rows).
* Last collection time (`max(sources.last_success_at)`), last
  source check, **next scheduled collection** (next 15-minute
  cadence boundary after generation time).
* Latest deployment status: from `data/last_deploy.json` when
  present (URL + id + time), else the honest "Never deployed —
  no deployment record yet." An unreadable file is reported as
  unreadable, not as a fake deploy.

### 3.3 Source manager table

Every source with status (active/inactive), health (per §3.2),
last check, last success, recent errors (last error text + count
of error/timeout/blocked checks), monitoring interval, permission
mode (`mode_for()` — the same function the extractor uses), plus
per-source Toggle and Test-feed action links (§3.7).

### 3.4 Article manager

Articles grouped by their real status values (`discovered`,
`queued`, `extracting`, `extracted`, `image_pending`, `ready`,
`published`, `failed`, `rejected`, `duplicate`), each row linking
to the article page when published and to its admin inspect page,
showing source, mode, words, and image state (`stored` /
`measured only` / `no image`, from real `article_images` +
`images` rows). The brief also names `processing`, `updated` and
`flagged`: this schema has no `processing` article status (that
value belongs to jobs) — the processing pipeline states are the
`queued` / `extracting` / `image_pending` sections — and no
dedicated `updated` / `flagged` status value (same class of note
as Phase 8's `reviewed` status). Those two sections are rendered
as honest empty sections explaining that, rather than omitted or
filled with invented rows.

### 3.5 Article inspect page

Extracted text (stored body, or an honest "no body stored" for
Mode B/C), the Mode C independent summary when one exists,
excerpt/feed description, image metadata (URL, role, measured
size, permission, local file), permission records (all
`source_permissions` rows for the source), job attempts (every
`processing_jobs` row whose payload names the article, with its
`processing_attempts` history), version history, and the
publication log. Unpublish action link only on published
articles (§3.7).

### 3.6 Monitoring screen

* Aggregates over **every** `source_checks` row: total, by
  status, items found, new articles, total and average fetch
  duration; jobs by status.
* The check table itself, newest first (all rows up to 500, with
  the cap stated when it binds), and the `system_logs` table,
  newest first (up to 100). The aggregates always cover every
  row; only the rendered lists are capped.

### 3.7 Action buttons — the honest design (decision, recorded)

**There is no live server, so no button can execute an action
from the browser.** Every action on every dashboard page is an
`<a>` link to the REAL GitHub Actions `manual.yml` workflow
dispatch page:

`https://github.com/lawmint2018-commits/autonomous-news-engine/actions/workflows/manual.yml`

authenticated by GitHub (owner-only). Each link is labelled
exactly as what it does, e.g. "Retry failed jobs — opens Actions
dispatch", with a note naming the dispatch operation (and the
`source_id` / `article_id` to enter there, for the per-row
actions — a static page cannot prefill dispatch inputs, and the
link does not pretend otherwise). **Buttons that would do nothing
are NOT rendered**: there is no `<button>`, no `onclick`, no
`<form>` anywhere on any dashboard page (asserted by T10.8 on
every generated page, and verified again on the real-DB
dashboard in §5). The four overview actions are Fetch now,
Retry failed jobs, Publish ready articles, Rebuild site; the
source rows add Toggle source and Test feed; a published
article's inspect page adds Unpublish article.

### 3.8 Determinism note

Unlike the Phase 8 public pages (byte-identical for the same DB),
the admin pages carry a generation timestamp and a next-collection
time computed from the wall clock, so two builds minutes apart
differ in exactly those two values. That is the dashboard's job —
reporting "when is the next run" — and it is stated here rather
than hidden behind a fake determinism claim.

---

## 4. manual.yml extensions (additive only)

New `workflow_dispatch` inputs `source_id` and `article_id`
(both optional numbers — GitHub cannot make an input required
only for one operation choice, so a dispatch of
`toggle_source` / `test_feed` / `unpublish_article` without its
id fails loudly in the CLI with exit 2 instead of silently doing
nothing; see §8 O3) and three new operations:

| Operation | Runs (real code path, no duplication) |
|---|---|
| `toggle_source` | `source_manager --toggle-source <source_id>` — flips the source's active flag (`toggle_source()`, new in `source_manager.py`); articles, checks and permissions untouched |
| `test_feed` | `source_manager --test-feed <source_id> --result data/last_feed_test.json` — fetches + parses that source's feed once via the existing `test_feed()` (no inserts) and writes the result JSON, which the commit-back step commits (it is under `data/`) |
| `unpublish_article` | `publishing_engine --unpublish <article_id> --out dist` — `unpublish_article()` (new): status back to `extracted`, `published_url` removed, a `publication_logs` row (`action="unpublished"`, slug kept so a re-publish reuses the URL), then the site is regenerated so the article page leaves `dist/` at once (it leaves the live site on the next deploy). Nothing is deleted: body, images, versions and the original publication date are preserved |

Phase 9's four operations, concurrency group (`ane-collect`,
`cancel-in-progress: false`), timeout, checkout, permissions and
commit-back are untouched. The Phase 9 workflow-validation tests
were re-run after the edit (§7): all pass.

---

## 5. End-to-end proof (copy of the real database)

Method (same as Phases 5–9): the live `data/ane.db` was **never
opened for writing** — copied to `/tmp/ane-phase10/copy.db`, the
dashboard + site built from the copy, `--pending` run against the
copy. Live sha256 `43cc7c2f…d9ad3c7` identical before and after
(the same value Phases 5–9 recorded).

```
python -m backend.app.sitegen.build --db /tmp/ane-phase10/copy.db \
    --out /tmp/ane-phase10/dist --with-admin
  → exit 0: 0 articles, 1 page, 1 sitemap entry, 0 feed items,
    0 images copied, 11 admin pages
python -m backend.app.services.content_processor --pending \
    --db /tmp/ane-phase10/copy.db
  → exit 0: processed 0, ready 0 (the real DB has no Mode C article)
```

Dashboard figures from the copy (generated 2026-11-29 11:48:33
UTC; every figure computed from the copy's records):

| Figure | Value |
|---|---|
| Sources total / active / inactive | 55 / 55 / 0 |
| Sources healthy / failed / never checked | 33 / 17 / 5 |
| Articles total (all `discovered`) | 8 |
| Articles discovered today (UTC) / published today | 8 / 0 |
| Articles awaiting processing / awaiting publish | 8 / 0 |
| Articles published (total) | 0 |
| Jobs total (all `pending`) / failed | 8 / 0 |
| Feed requests total (ok 36 / error 13 / blocked 5 / timeout 1) | 55 |
| Items found / new articles | 1,270 / 16 |
| Total fetch time | 148,661 ms |
| Images stored / measured | 0 / 0 |
| Last collection time | 2026-11-29 10:45:21 UTC |
| Next scheduled collection | 2026-11-29 12:00 UTC |
| Latest deployment status | Never deployed |
| Admin pages generated | 11 (index, articles, monitoring + 8 article inspect pages) |

The copy dashboard contains no `<button>`, no `onclick`, no
`<form>` (verified by grep over all 11 pages). The honest state
of the real DB is unchanged from Phase 8: 8 discovered Mode B
articles, 0 extracted, 0 published — so the site still shows its
empty state and the dashboard shows it plainly instead of
inventing content.

---

## 6. Changes to earlier phases (deliberate, recorded)

1. **`sitegen/build.py`**: `build_site(..., with_admin=False)` and
   CLI `--with-admin` — with the flag the dashboard regenerates
   with every site build (the dashboard import is lazy inside
   `build_site`, because `dashboard.py` imports `build.py`).
   `build_site`'s stats dict gains one key, `admin_pages`
   (0 without the flag). No Phase 8 test pins the stats dict's
   exact keys — the full Phase 8 suite is green (§7).
2. **`publishing_engine.py`**: additive `unpublish_article()` +
   CLI (`--unpublish`). No existing function changed.
3. **`source_manager.py`**: additive `toggle_source()` + CLI
   (`--toggle-source` / `--test-feed`). No existing function
   changed.
4. No migration, no model change, no enum change, no config
   change. No Phase 2–9 test was edited.

---

## 7. Phase 10 tests (all executed, none assumed)

Clean venv (`/tmp/ane-phase9-venv`, Python 3.12.3) with pytest
9.2.0 plus the Phase 2–10 requirements. No network in any test:
the feed-test CLI is exercised in-process with a stubbed
`test_feed` (a subprocess call would have hit the network and
was deliberately not used — see the comment in T10.12); every
database is a tmp file. Final full run:
**211 passed in 28.69 s** (9 Phase 2 + 38 Phase 3 + 44 Phase 4 +
23 Phase 5 + 25 Phase 6 + 14 Phase 7 + 28 Phase 8 + 15 Phase 9 +
15 Phase 10). Per-test times below are the measured `call`
durations from the final Phase 10 run (15 passed in 10.94 s).

| Test ID | Description | Time (actual) | Outcome | Result |
|---|---|---|---|---|
| T10.1 | Summary writer: no 9-word verbatim overlap with source description (independently recomputed 9-grams), ≥ 40 words, status ready in both places | 0.19 s | Ready, 63 words, 0 shared 9-grams | PASS |
| T10.2 | No invented facts: every summary token is a stored-fact token or a `GLUE_WORDS` word; no quotations | 0.07 s | 0 invented tokens (found 3 missing glue words during the run — `coverage`, `report`, `account` — added to the set, test re-run green) | PASS |
| T10.3 | Thin facts → refused `insufficient_facts`, stays in review, no summary, no version row | 0.06 s | Refused with reason; status still `extracted` | PASS |
| T10.4 | Success stores summary + `ready` + 1 version row; Phase 8 publisher then publishes the Mode C article | 0.09 s | Published; version 1, extractor `independent_summary` | PASS |
| T10.5 | Description repeating the headline verbatim → `summary_rejected`, reason recorded, nothing stored | 0.06 s | Rejected, `summary_status="rejected"` in both places, 0 versions | PASS |
| T10.6 | CLI `--article-id` (exit 0, ready) and `--pending --limit 1` (exactly 1 processed; already-ready and Mode B rows untouched) | 2.37 s | Both as specified | PASS |
| T10.7 | Dashboard figures equal direct DB queries (sources, articles by status, discovered today, failed jobs, checks, images, last collection, next-collection boundary) + real values on the page | 0.41 s | All counts match independently computed queries | PASS |
| T10.8 | Every action button links to the real manual.yml dispatch URL; no `<button>`, `onclick` or `<form>` on any page | 0.23 s | Dispatch URL on index (≥ 4 links) + published article page; zero fake controls | PASS |
| T10.9 | Empty DB → builds, honest empty states, no crash, no fake numbers | 0.08 s | "No sources registered yet", "Never deployed", "No feed requests recorded yet", all counts 0 | PASS |
| T10.10 | Monitoring screen shows checks + logs + job counts | 0.19 s | Sources, HTTP 500, cycle log line, "failed: 1" all present | PASS |
| T10.11 | Article inspect page: extracted text, image metadata, permission records, job attempts, version history, publication log, unpublish link | 0.21 s | All sections present; 3 detail pages | PASS |
| T10.12 | manual.yml new operations parse + dispatch to real code paths; toggle CLI flips twice via subprocess; test_feed CLI writes `last_feed_test.json` (stubbed, in-process) | 2.60 s | Options + inputs present; toggle False→True; test JSON written, ok, 1 item | PASS |
| T10.13 | `unpublish_article`: published → `extracted`, URL removed, 1 log row; non-published → refused `wrong_status`; CLI refusal path (exit 1) | 1.44 s | Both as specified | PASS |
| T10.14 | Sitegen `--with-admin`: no admin dir without the flag, 11+ admin pages with it (function + subprocess CLI) | 1.74 s | `admin_pages` 0 → ≥ 3 | PASS |
| T10.15 | Summary writer idempotent: second call returns `already: True`, still 1 version row | 0.08 s | 1 version row, same word count | PASS |
| T2.1–T2.9 | Phase 2 regression | — | All 9 pass unchanged | PASS |
| T3.1–T3.18 | Phase 3 regression | — | All 38 pass unchanged | PASS |
| T4.1–T4.18 | Phase 4 regression | — | All 44 pass unchanged | PASS |
| T5.1–T5.17 | Phase 5 regression | — | All 23 pass unchanged | PASS |
| T6.1–T6.23 | Phase 6 regression | — | All 25 pass unchanged | PASS |
| T7.1–T7.13 | Phase 7 regression | — | All 14 pass unchanged | PASS |
| T8.1–T8.28 | Phase 8 regression | — | All 28 pass unchanged | PASS |
| T9.1–T9.12 | Phase 9 regression (incl. workflow validation after the manual.yml edit) | — | All 15 pass unchanged | PASS |

**Total: 211 passed in 28.69 s** (final run 2026-11-29 ~17:00 PKT;
Phase 10 alone: 15 passed in 10.94 s).

Two test bugs found and fixed during the run (production code was
not at fault): T10.6 first expected 1 pending article to remain
after processing 2 of 2 (the count was 0 — the test's arithmetic,
not the CLI's); T10.9 expected a capitalised empty-state string
the dashboard renders lower-case. One production-code fix from
T10.2: three template words (`coverage`, `report`, `account`)
were missing from `GLUE_WORDS` — added, and the token check now
passes with the complete set.

---

## 8. Open points / decisions for the parent

1. **No Mode C source exists in the seed registry yet** (Phase 5
   open point: all 55 sources are A or B; Mode C is reachable only
   via an explicit `publication_rules.content_mode == "C"`
   override). The writer is proven on fixtures and on the
   publisher gate, but no live Mode C article has been written
   yet — `--pending` on the real DB copy processed 0 articles.
   Seeding a real Mode C source is a registry decision, not a
   code change.
2. **A `summary_rejected` article is never retried by `--pending`.**
   Its facts (typically a feed description that repeats the
   headline) need a human look — re-running the same templates
   would refuse it again. If the owner wants automatic retry
   after a feed change, say the word; the status value is there
   to select on.
3. **Unpublish returns the article to `extracted`, per the brief**
   — which means the next `publish_ready` run will re-publish it
   (the review queue's publishable rows). If "unpublish and hold"
   is wanted instead, the article needs a holding status
   (`ready` is publishable too; `rejected` is the existing
   non-publishable value) — an owner call, not taken here.
4. **Dispatch inputs cannot be required per operation.** GitHub
   `workflow_dispatch` inputs are global to the workflow, so
   `source_id` / `article_id` are optional; dispatching a new
   operation without its id fails in the CLI (exit 2, "no source
   with that id") and the run goes red rather than silently
   succeeding. That is the honest failure mode available.
5. **Admin pages are not byte-deterministic** (§3.8): generation
   time + next-collection time are wall-clock values. The public
   site's determinism guarantee (Phase 8) is unaffected — the
   admin pages are not part of it.
6. **Nothing is blocked for the next phase.** The summary writer
   unblocks Mode C publishing, the dashboard reports the real
   state of the system, and the three manual operations give the
   owner the per-source / per-article controls the dashboard
   links to.

**Phase 10 verdict: COMPLETE.** No phase-10 test failed on the final run.
