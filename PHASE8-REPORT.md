# PHASE 8 — AUTOMATIC PUBLISHING
## Autonomous News Intelligence, Collection and Publishing Engine
**Brand:** USNews7 · **Domain:** usnews7.com (owner decision D2, 2026-11-29 — new build, not a restore)
**Workspace:** `~/workspace/autonomous-news-engine/`
**Date:** 2026-11-29 · **Status:** COMPLETE (tests T8.1–T8.28, 28 test items, all pass — see §7)

Phase 2 (models, config, migrations), Phase 5 (extractor, permission
modes), Phase 6 (image store, HD bar) and Phase 7 (queue, worker) are
the source of truth; Phase 8 builds on them unchanged except for the
documented migration-0004 schema addition and the three test version
pins (§6). No Zoho Catalyst anywhere. Zero budget, nothing paid.
Every test below was executed; none is reported as passed without
running. No new dependencies were added (`backend/requirements.txt`
unchanged).

---

## 1. What was built

| File | Lines | Contents |
|---|---|---|
| `backend/app/services/slugify.py` | 97 | `slugify()` + `unique_slug()` (§2) |
| `backend/app/services/publishing_engine.py` | 443 | `publish_article()` — the 16-step workflow (§3) |
| `backend/app/sitegen/__init__.py` | 48 | Package doc + lazy re-exports (§4) |
| `backend/app/sitegen/build.py` | 674 | Static-site generator + CLI (§4) |
| `backend/app/workers/publish_ready.py` | 143 | Publish worker + CLI (§5) |
| `backend/migrations/0004_publish_fields.sql` | 29 | `published_url` + `original_published_at` (§6) |
| `backend/app/models.py` | +14 lines | The two new `Article` columns (§6) |
| `backend/app/config.py` | +25 lines | `site_url`, `max_publish_per_run` (§6) |
| `backend/tests/test_phase8.py` | 855 | 28 pytest items, IDs T8.1–T8.28 |
| `backend/tests/test_phase2.py` | 1 edit | T2.4 version list (§6) |
| `backend/tests/test_phase4.py` | 1 edit | T4.17 version assertion (§6) |
| `backend/tests/test_phase7.py` | 1 edit | T7.11 version assertion (§6) |

---

## 2. Slugs (`slugify.py`)

Pure functions, no I/O, no network.

* `slugify(text, public_id=None)`: lowercase, ASCII-fold via NFKD
  (`café` → `cafe`, `naïve` → `naive`), every run of
  non-alphanumeric characters becomes one `-`, repeats collapsed,
  leading/trailing `-` trimmed. At most 80 characters, cut at a word
  boundary (the last `-` at or before position 80; a slug with no
  word boundary in the first 80 characters is hard-cut at 80).
  Never empty: an unusable title falls back to
  `article-<public_id[:8]>`, or `article` when no public ID is
  available.
* `unique_slug(session, base_slug, exclude_id=None)`: returns the
  base when free, else `base-2`, `base-3`, … until free in the
  `articles` table. `exclude_id` (the article being published) is
  ignored, so re-slugifying an article that already holds its own
  slug does not force a spurious `-2`. The suffix is fitted inside
  the 80-character budget (the base is shortened to make room).
* **A slug, once stored on a published article, NEVER changes.**
  The publisher only (re)generates a slug for an unpublished
  article; publishing an already-published article returns its
  stored URL without touching the slug (idempotency check reads
  `published_url` first, §3).

Note: discovery (Phase 4) already assigns a provisional slug (up to
120 chars, no accent folding). The publish slug is canonical: it is
regenerated with the Phase 8 rules at publish time and frozen
thereafter.

---

## 3. Publishing engine (`publishing_engine.py`)

`publish_article(article, source, session=None,
site_root="https://usnews7.com", settings=None, now=None)` — the only
sanctioned path from `extracted` to `published`. Flushes; the caller
commits. Returns `{"status": "published", "url", "slug", "mode",
"featured_image", "has_image"}` or `{"status": "refused", "reason",
...}` or `{"status": "failed", "error", ...}`. No duplicate job is
enqueued: publishing writes no `processing_jobs` row.

### 3.1 Validation (in order)

1. Article exists (`None` → `failed`, not a crash).
2. **Idempotency first:** status `published` with `published_url`
   set → return the same URL, no second page record, no second log
   row, slug untouched (`already_published: true`). A published row
   with no recorded URL (legacy) has its URL reconstructed from the
   frozen slug, not re-published.
3. Status must be `extracted` or `ready` (see the "reviewed" note
   below), else refused `wrong_status`.
4. Content mode must be A/B/C, else `invalid_mode`.
5. Headline non-empty, else `missing_headline`.
6. Attribution present (source name + original URL —
   `original_url`, else `canonical_url`), else
   `missing_attribution` / `missing_source`.
7. **Dedup re-check:** an already-published article with the same
   `normalized_url` or the same stored `content_hash` → refused
   `duplicate_of_published` with `existing_article_id` and
   `existing_url`. (The `fingerprint` column is UNIQUE, so a second
   row can never share it; the live checks are normalised URL /
   content hash. Near-duplicates are NOT refused — different
   articles about the same event stay published under their own
   publisher, per the Phase 4 rule.)

### 3.2 Mode gates

| Mode | Gate |
|---|---|
| A | Body ≥ 200 words (counted from the stored body, `settings.min_word_count`), else refused `too_short` (with `words` / `min_words`). **Image:** a stored image meeting the HD bar (measured width ≥ `settings.hd_min_width`, 1130 px, `local_path` set) is used as the feature; otherwise the article publishes **without** a featured image (Phase 6 decision — a sub-HD photo is never published as the feature, and a measure-only row is not a stored image). |
| B | Body must be `None` — a Mode B article with a stored body is refused `mode_b_body_present` (publishing it would violate the mode). Excerpt required, else `missing_excerpt`. |
| C | `summary_status == "ready"` (read from `extraction_evidence`, else `article_metadata.extra`), else refused `summary_pending` — the article stays in review (status untouched) and **no summary is invented here**. If the status is `ready` but no summary text exists (`article_metadata.extra["independent_summary"]` / `extraction_evidence["independent_summary"]`), refused `summary_missing`. |

### 3.3 Slug, SEO, publish record

* Slug: `slugify(title, public_id)` → `unique_slug(...)`, stored on
  the article.
* **Publication date preservation:** `articles.published_at` held
  the source-stated date (Phase 4). Before overwriting it with the
  go-live time, the old value is copied to the new
  `original_published_at` column (migration 0004), so the site can
  still show the original publication date (spec §19).
* Publish record: status `published`, `published_at=now` (naive
  UTC), `published_url = {site_url}/article/{slug}/`, plus one
  `publication_logs` row (`action="published"`,
  `destination=published_url`, detail naming mode/slug, and "no
  featured image" for Mode A without one).
* SEO metadata (stored on the 1:1 `article_metadata` row, created
  when missing): title ≤ 60 chars (brand suffix ` | USNews7`
  appended when it fits, otherwise word-boundary truncation with
  ellipsis); description ≤ 160 chars from the excerpt (Mode B/C) or
  the body lead (Mode A). Canonical URL = site URL + slug. Author
  and dates are never invented — JSON-LD (generated at site-build
  time, §4) uses only the stored author, the original/publish dates,
  and `modified_at` when present.

### 3.4 Verified write + failure path

After the flush, the engine **re-reads** the article row and counts
the log row for that article + URL; a mismatch raises, and the
failure path rolls the session back. "Verified page write" here
means the verified publish record + log row: the HTML page itself
is written by the site generator, which `publish_ready` runs
immediately after publishing (§5) — the publisher never reports
success on an unverified record.

Any exception mid-publish: the session is rolled back (article stays
unpublished, body/images preserved — nothing is ever deleted), the
failure is recorded as a `system_logs` row (level `ERROR`,
component `publisher`, article id + error in context), and
`{"status": "failed", "error": ...}` is returned.

### 3.5 The "reviewed" status — a deliberate non-change

The Phase 8 brief names `reviewed` as an acceptable pre-publish
status, but the `articles` CHECK constraint (Phase 2 enum) has no
`reviewed` value, and adding one would require a full table rebuild
— `articles` has six child tables with foreign keys, unlike the
single-FK rebuild migration 0003 did for `processing_jobs`. The
reviewed/approved state in this schema is **`ready`**, which the
publisher accepts alongside `extracted`. If the owner wants a
literal `reviewed` status value, that is a separate migration
decision for the parent — no code in this phase writes or accepts
any other value.

---

## 4. Static-site generator (`sitegen/`)

`python -m backend.app.sitegen.build --db <path> --out <dist/>
[--site-url https://usnews7.com] [--brand USNews7]
[--images-dir <path>]` — exit 0 on a clean build, prints build
stats as JSON. The database is migrated first (idempotent, same
pattern as the workers) and **only `published` articles are read**;
nothing is ever written to the database.

**No Jinja2, by design:** templates are plain Python string
templates (stdlib only). The generator adds no dependency, has no
template-engine attack surface, and its output is fully
deterministic (see below). `backend/requirements.txt` is unchanged.

### 4.1 Site structure

| Output | Contents |
|---|---|
| `styles.css` | Single stylesheet, light theme (`#e04d1a` accent, the USNews7 colour), no external resources |
| `index.html` | Homepage, newest first. Featured = newest Mode A full article **with** an image (shown once, large); the rest as a list. Honest empty state ("No articles published yet.") when nothing is published — no fabricated articles. |
| `article/<slug>/index.html` | Per-article page (§19): headline, subtitle (dek) where available, featured image + caption + credit, publisher attribution + original link, author where stored, original publication date, updated date where relevant, content, category, tags, related coverage from the same story group, original source link. Mode B pages clearly show the excerpt + "Read the full story at <publisher>" link and no body. Mode C pages are labelled "Independent summary" and state the summary is not the publisher's text. NewsArticle JSON-LD (headline, description, image, `datePublished`, `dateModified` when present, author when stored, publisher) with `<`/`>`/`&` unicode-escaped so the JSON can never break out of its `<script>` block. |
| `category/<slug>/index.html` | One page per category, with its articles newest first. Categories come from the source registry's `category` field: the `categories` table has no article links in this schema, so the source category is the honest grouping (a source-less category cannot exist). |
| `sitemap.xml` | Homepage + categories + all published article URLs, `lastmod` = publication date. |
| `feed.xml` | RSS 2.0, 50 newest published articles. |
| `robots.txt` | Allow all + sitemap reference. |
| `api/status.json` | Real counts from the DB: `total_sources`, `active_sources`, `published_articles`, `last_collection_time` (max `sources.last_success_at`, ISO-8601 `Z`, or `null` when no fetch has ever succeeded — never fabricated). |
| `images/<hash>.jpg` | Copies of the stored hero-image files actually used. A stored path whose file is missing on disk renders the article without an image rather than failing the whole build. |

### 4.2 Safety + determinism

* Every piece of article content is tag-stripped and HTML-escaped
  before rendering; feed or extracted HTML is never rendered raw.
  Bodies render as escaped `<p>` blocks. (T8.20 proves a
  `<script>` + `onerror` body renders escaped.)
* No JavaScript framework, no external fonts, no CDN — the site is
  fully self-contained.
* **Deterministic:** sort orders are fixed (publish time desc, id
  desc; categories by slug; tags by slug; related coverage by slug)
  and **no "now" timestamp appears anywhere in the output** — not
  even a build stamp. The brief permits a build stamp in a comment,
  but a stamp would break the byte-identical guarantee, so this
  phase omits it entirely; T8.23 proves two builds from the same DB
  are byte-identical file for file.

---

## 5. Publish worker (`workers/publish_ready.py`)

`python -m backend.app.workers.publish_ready --db <path>
[--out <dist/>] [--limit N] [--site-url https://usnews7.com]`

1. Finds `extracted` articles, oldest discovered first, bounded by
   `--limit` (default `settings.max_publish_per_run`, 20).
2. Publishes each one **in its own session** (same pattern as
   `run_jobs`): one article's refusal or failure never stops the run
   and a failure rollback can never undo another article's publish.
   Refusals and failures are recorded as structured JSON lines on
   stdout and as `system_logs` rows (component `publish_ready`), not
   crashes.
3. Regenerates the site into `dist/` with the site generator.

Exit 0 on a clean run — even when individual articles were refused
or failed (those are recorded, not crashes). Exit 1 only when the
worker itself crashes (database unusable, site regeneration
failed, …).

---

## 6. Changes to earlier phases (deliberate, recorded)

1. **Migration 0004** (`0004_publish_fields.sql`): `ALTER TABLE
   articles ADD COLUMN published_url VARCHAR(2048)` and `ADD COLUMN
   original_published_at DATETIME` — both nullable, existing rows
   unaffected. The matching columns were added to `Article` in
   `models.py` (after `public_id`, so `create_all()` column order
   matches the migration's append order); T2.8 still passes.
2. **`config.py`**: `site_url` (default `https://usnews7.com`, env
   `ANE_SITE_URL`, validated absolute with no trailing slash) and
   `max_publish_per_run` (default 20, env `ANE_MAX_PUBLISH_PER_RUN`,
   validated ≥ 0).
3. **T2.4** (Phase 2): first-run migration list is now
   `["0001", "0002", "0003", "0004"]`, 4 ledger rows, current
   `0004` — the same update pattern Phase 4/7 used when a migration
   landed. The test still proves exactly what it proved before
   (idempotency, ledger integrity).
4. **T4.17** (Phase 4) and **T7.11** (Phase 7): the
   current-version assertion is now `0004` (the 0002 / 0003
   columns are what those tests prove).
5. Nothing else in Phases 2–7 was changed: no model, enum, or
   worker behaviour was touched.

---

## 7. Phase 8 tests (all executed, none assumed)

Clean venv (`/tmp/ane-phase5-venv`, Python 3.12.3) with pytest
9.2.0 plus the Phase 2–8 requirements. No network in any test:
every database is a tmp file; image files are Pillow-generated
fixtures; T8.25 reads a copy of the real DB only. Final full run:
**181 passed in 17.55 s** (9 Phase 2 + 38 Phase 3 + 44 Phase 4 +
23 Phase 5 + 25 Phase 6 + 14 Phase 7 + 28 Phase 8). Per-test times
below are the measured `call` durations from the final Phase 8 run
(28 passed in 6.04 s); T8.1–T8.3 took < 0.01 s each.

| Test ID | Description | Time (actual) | Outcome | Result |
|---|---|---|---|---|
| T8.1 | Slugify basics: accents folded, punctuation/dashes collapsed, lowercase | <0.01 s | `café` → `cafe`, `naïve façade über` → `naive-facade-uber` | PASS |
| T8.2 | Long headline cut at word boundary, ≤ 80 chars, no trailing `-`; no-boundary slug hard-cut at 80 | <0.01 s | 77-char slug, `a`×120 → `a`×80 | PASS |
| T8.3 | Never empty: punctuation-only title → `article-<public_id[:8]>`; no ID → `article` | <0.01 s | Fallbacks as specified | PASS |
| T8.4 | `unique_slug`: duplicates → `-2`, `-3`; `exclude_id` keeps own slug; suffix fits in 80 chars | 0.17 s | All as specified | PASS |
| T8.5 | Mode A happy path: published, URL/slug stored, 1 log row, SEO ≤ 60/160, source date preserved in `original_published_at` | 0.11 s | All as specified | PASS |
| T8.6 | Mode A 150 words → refused `too_short`, stays `extracted`, no log row | 0.07 s | Refusal exact dict, state unchanged | PASS |
| T8.7 | Mode A with 800 px image / no image → published WITHOUT a featured image | 0.12 s | `has_image False` both cases | PASS |
| T8.8 | Mode B with body → refused `mode_b_body_present`; clean Mode B → published | 0.09 s | Both as specified | PASS |
| T8.9 | Mode C `pending` → refused `summary_pending`, stays `extracted`; `ready` → published | 0.11 s | Both as specified | PASS |
| T8.10 | Idempotency: publish twice → same URL/slug, 1 log row, `already_published` | 0.17 s | 1 log row, same URL | PASS |
| T8.11 | Duplicate of a published article (same URL, other source) → refused `duplicate_of_published` with existing URL | 0.11 s | Refusal carries existing URL + id | PASS |
| T8.12 | Failure (monkeypatched slug crash) → `failed`, stays `extracted`, body preserved, 0 log rows, ERROR `system_logs` row | 0.08 s | All as specified | PASS |
| T8.13 | Validation refusals: `wrong_status`, `missing_headline`, `missing_excerpt`; `None` article → `failed`, no crash | 0.09 s | All as specified | PASS |
| T8.14 | Homepage: newest first, featured = newest Mode A with image, shown once | 0.21 s | Featured present, no duplicate listing | PASS |
| T8.15 | Article page: attribution + original link + author + original date + credit; JSON-LD parses, NewsArticle, no invented author | 0.19 s | All as specified | PASS |
| T8.16 | Mode B page: excerpt + "Read the full story at <publisher>" link; stored body is `None` | 0.22 s | Excerpt + link present | PASS |
| T8.17 | Sitemap valid XML with all published URLs; feed valid RSS, newest first; robots references sitemap; status.json counts match DB | 0.20 s | All as specified | PASS |
| T8.18 | Feed capped at 50 (55 published); sitemap complete (57 entries) | 0.48 s | 50 feed items, 57 sitemap URLs | PASS |
| T8.19 | Empty DB: honest empty homepage, no crash; sitemap homepage-only; feed 0 items; status 0s | 0.06 s | "No articles published yet." | PASS |
| T8.20 | XSS: `<script>` + `onerror` body renders escaped (`&lt;script&gt;`), no raw script | 0.12 s | Escaped, normal text kept | PASS |
| T8.21 | Mode C page labelled "Independent summary", summary shown, "not the publisher" | 0.14 s | Label + text present | PASS |
| T8.22 | Category page lists its articles; related coverage from the same story group | 0.29 s | Both present | PASS |
| T8.23 | Determinism: two builds from the same DB are byte-identical, file for file | 0.25 s | Identical bytes | PASS |
| T8.24 | Sitegen CLI via subprocess: exit 0, `index.html` / `sitemap.xml` / `styles.css` exist | 1.36 s | Exit 0, files present | PASS |
| T8.25 | Integration: full site from a COPY of the real `data/ane.db` (live file untouched, sha unchanged) | 0.04 s | All files exist + parse; counts match copy | PASS |
| T8.26 | `publish_ready` worker: good article published + site regenerated, short one refused + recorded, exit 0 | 0.14 s | Published 1, refused 1, exit 0 | PASS |
| T8.27 | `publish_ready --limit 1` publishes exactly 1 of 3 | 0.13 s | `published_articles == 1` | PASS |
| T8.28 | Config defaults (`site_url`, `max_publish_per_run` 20) + env overrides; migration 0004 columns + version | 0.02 s | All as specified | PASS |
| T2.1–T2.9 | Phase 2 regression | 0.01–0.03 s each | All 9 pass (T2.4 updated per §6) | PASS |
| T3.1–T3.18 | Phase 3 regression | 0.01–0.47 s each | All 38 pass unchanged | PASS |
| T4.1–T4.18 | Phase 4 regression | <0.01–0.09 s each | All 44 pass unchanged (T4.17 updated per §6) | PASS |
| T5.1–T5.17 | Phase 5 regression | <0.05–1.44 s each | All 23 pass unchanged | PASS |
| T6.1–T6.23 | Phase 6 regression | <0.01–0.36 s each | All 25 pass unchanged | PASS |
| T7.1–T7.13 | Phase 7 regression | <0.01–1.46 s each | All 14 pass (T7.11 updated per §6) | PASS |

**Total: 181 passed in 17.55 s** (final run 2026-11-29 ~16:30 PKT;
Phase 8 alone: 28 passed in 6.04 s).

Two test bugs found and fixed during the run (production code was
not at fault): T8.2's expected 80-char cut was 71 chars, the real
word-boundary cut is 77; T8.11 first tried two rows with the same
`(source_id, canonical_url)`, which the Phase 2 UNIQUE constraint
correctly rejects — the duplicate now comes from a second source
carrying the same URL, which is the case the dedup re-check exists
for. Two fixture bugs as well: the `_publish_two` Mode A body was
11 words (below the 200-word gate) and the test helper dropped the
`category` argument.

---

## 8. End-to-end proof (real database copy)

Built twice from a copy of the production `data/ane.db`
(`/tmp/ane-phase8-copy.db`, WAL sidecars copied too; the live file
was never opened for writing — sha256
`43cc7c2f…d9ad3c7` identical before and after, the same value Phases
5–7 recorded):

* `python -m backend.app.sitegen.build --db /tmp/ane-phase8-copy.db
  --out /tmp/ane-phase8-dist` → exit 0. Stats: **0 articles, 1
  page (homepage), 1 sitemap entry, 0 feed items, 0 images**.
  `api/status.json`: 55 total sources, 55 active, 0 published,
  `last_collection_time` `2026-11-29T10:45:21Z`. This is the honest
  state of the real DB: all 8 articles are still `discovered`
  Mode B, 0 are `extracted`, so nothing is publishable yet and the
  site correctly shows the empty state.
* `python -m backend.app.workers.publish_ready --db
  /tmp/ane-phase8-copy.db --out /tmp/ane-phase8-dist2 --limit 20`
  → exit 0, 0 published / 0 refused / 0 failed (no `extracted`
  articles to publish), site regenerated with the same empty stats.

The generated site from the copy has 6 files (`index.html`,
`sitemap.xml`, `feed.xml`, `robots.txt`, `api/status.json`,
`styles.css`); sitemap and feed both parse as valid XML.

---

## 9. Open points / decisions for the parent

1. **Nothing is blocked for the next phase.** Publishing and the
   site generator are built, tested, and proven against a copy of
   the real database; the pipeline now runs end to end up to the
   publish step. What the live site still needs is *content*: the
   real DB has 0 `extracted` articles, so the first live publish
   waits on the collection/extraction runs (Phases 3–7), not on
   Phase 8.
2. **Mode C has no summary writer yet.** `summary_status` is
   `pending` for every Mode C article (Phase 5), so every Mode C
   publish attempt will refuse `summary_pending` until a later
   phase writes the independent summary (into
   `article_metadata.extra["independent_summary"]` with status
   `ready` — the location this phase reads). That is the designed
   behaviour, not a bug: Mode C must never publish without its
   independent summary.
3. **Literal `reviewed` status (§3.5).** The publisher accepts
   `extracted` and `ready`; if the owner wants a literal `reviewed`
   value in the database, that needs a migration rebuilding the
   `articles` table (six child FKs) — say the word, it is not done
   here.
4. **Deploy is a later phase (Phase 13).** `publish_ready`
   regenerates `dist/` locally; uploading it to Cloudflare Pages
   is not part of Phase 8.
5. **The live `data/ane.db` is still at schema 0001** (only the
   0001 ledger row; no `public_id`, no queue-lease columns). It was
   created before migrations 0002–0004 existed. The migration
   runner applies 0002–0004 cleanly to a copy (proven by T8.25 and
   by Phase 7's copy test); the first run that opens the live DB
   through `run_migrations` will bring it to 0004.

**Phase 8 verdict: COMPLETE.** No phase-8 test failed on the final run.
