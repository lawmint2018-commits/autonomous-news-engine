# PHASE 4 — ARTICLE DISCOVERY AND DUPLICATE DETECTION
## Autonomous News Intelligence, Collection and Publishing Engine
**Working slug:** `autonomous-news-engine` · **Workspace:** `~/workspace/autonomous-news-engine/`
**Date:** 2026-11-29 · **Status:** COMPLETE (tests T4.1–T4.18, 44 test items, all pass — see §7)

Phase 2 (models, migrations) and Phase 3 (feed parsing, fetching,
monitoring) are the source of truth; Phase 4 builds on them. No Zoho
Catalyst anywhere. Zero budget, nothing paid. Every test below was
executed; none is reported as passed without running.

---

## 1. What was built

| File | Lines | Contents |
|---|---|---|
| `backend/app/services/url_normalizer.py` | 195 | THE single canonical URL normaliser for the whole system. Lowercase scheme/host, default ports stripped, full tracking-param strip list (documented), trailing slash on non-root paths only, fragments dropped, remaining params sorted. Returns `(normalized_url, fingerprint_input)`; deterministic and pure (no network). |
| `backend/app/services/fingerprints.py` | 170 | Three fingerprints: exact (SHA-256 of normalised URL + normalised title), text (SHA-256 of normalised body, None until a body exists), headline token set + Jaccard similarity. Each documented with what it covers and when it is used. |
| `backend/app/services/duplicate_detector.py` | 309 | Exact detection (4 legs: `(source_id, canonical_url)` / fingerprint / normalised URL / publisher guid) and near-duplicate detection (Jaccard ≥ 0.75 cross-source, ≥ 0.90 same-source, 48 h window). `find_exact`, `find_near_duplicates`, `check_and_link`. A near-duplicate score never deletes or merges anything. |
| `backend/app/services/story_grouper.py` | 289 | Multi-publisher event grouping: `group_article` (create/reuse/merge a `stories` row, title from the earliest headline, `first_seen`/`last_seen`, links in `story_articles` with publisher + original URL preserved) and `get_story_coverage`. |
| `backend/app/services/article_discovery.py` | 256 | `discover(item, source, session)` — normalise → fingerprint → exact check → insert (`public_id` uuid hex, status `discovered`, content mode from source permissions) → `ArticleMetadata` (incl. feed guid) → enqueue `extract` job → near-duplicate check + story grouping. Idempotent; budget- and dry-run-aware. |
| `backend/migrations/0002_phase4_discovery.sql` | 29 | Adds `articles.public_id` (unique index, nullable) and `stories.first_seen` / `stories.last_seen`. See §4. |
| `backend/tests/test_phase4.py` | 838 | 44 pytest items, IDs T4.1–T4.18. |
| `backend/app/models.py` | +3 cols | `Article.public_id`, `Story.first_seen`, `Story.last_seen` (see §4). |
| `backend/app/services/feed_parser.py` | refactored | `normalize_url` and `fingerprint_for` delegate to the canonical modules; `TRACKING_PARAMS` is now a re-export of the canonical strip set (see §5). |
| `backend/app/services/feed_monitor.py` | refactored | `normalize_url` / `fingerprint_for` / `make_slug` delegate to the canonical modules; `_insert_new_items` now calls `article_discovery.discover` (see §5). |

---

## 2. Design decisions

### 2.1 The normalisation stability rule (binding)

Phase 3 proved this the painful way: the first cycle stored BBC
articles whose canonical URLs still carried
`at_medium=RSS&at_campaign=rss`; adding `at_*` to the strip list
afterwards changed the canonical form, so the second cycle saw the
same 8 stories as new and inserted 8 duplicates, which had to be
deleted by hand.

**Rule:** `url_normalizer.py` is the single canonical implementation.
Any future change to the strip list, the case rules, the port rules
or the trailing-slash rule MUST ship with a migration that rewrites
the stored `canonical_url` / `normalized_url` / `fingerprint` values
for every affected row (migration `0002` is the pattern). Never
change the normaliser without that migration. This rule is stated in
the module docstring, in the migration file, and here.

Normaliser choices, and why:

* **Strip list is explicit, not heuristic.** Exact names plus the
  `utm_` / `at_` / `ref_` prefixes (full list in the module
  docstring). Anything not listed is preserved — in particular the
  identifying parameters `id`, `article`, `story`, `p` (plus `page`,
  `slug`, `post`, `item`) are never stripped.
* **`www.` is NOT stripped.** `www.example.com` and `example.com`
  are different hosts; folding them would be inventing identity.
* **Path case is kept, path content is otherwise untouched.** No
  `%`-decoding, no collapsing of inner slashes — those can change
  what a URL means. Only a trailing `/` on a non-root path is
  stripped (`/news/` → `/news`); the root path stays `/`.
* **Remaining query params are sorted by (name, value)** so
  `?b=2&a=1` and `?a=1&b=2` are the same URL.
* **A URL with no scheme or host is returned unchanged** rather than
  given an invented identity.
* **Default ports stripped** (`:80` http, `:443` https); any other
  port is kept. A trailing dot on the host is dropped
  (`example.com.` is `example.com`).

### 2.2 Fingerprints — what each covers

| Fingerprint | Covers | Used when |
|---|---|---|
| Exact: SHA-256 of `normalized_url + "\n" + normalized_title` (title lowercased, punctuation-stripped, whitespace-collapsed) | Identity: where the article lives + what it is called | Discovery, as `articles.fingerprint` (UNIQUE). Changes on a real headline change or URL change; NOT on a case/whitespace/punctuation-only headline edit. |
| Text: SHA-256 of normalised body (lowercased, whitespace-collapsed; punctuation KEPT) | The stored body text only | After extraction, as `articles.content_hash`: detects body updates and the same body under a different URL. None until a body exists — never used at discovery. |
| Headline token set (stopword-stripped, lowercased) + Jaccard | What the headline is about, as an unordered set | Near-duplicate detection only. Never deletes or merges anything on its own. |

**Fingerprint format change vs Phase 3 (flagged, not hidden).** The
Phase 3 fingerprint was `title.strip().lower() + "\n" + canonical_url`
— title first, no punctuation stripping, no whitespace collapsing.
The Phase 4 form is URL-first with a fully normalised title. All 8
rows in the live DB therefore carry Phase 3 fingerprints (the smoke
check in §6 confirms 8/8 differ from the Phase 4 form). Exact dedup
of those rows still works, because `find_exact` checks
`(source_id, canonical_url)` and `normalized_url` before it checks
the fingerprint — the URL legs do not depend on the fingerprint
value. A future migration that rewrites stored fingerprints to the
Phase 4 form is possible and would follow the stability rule (§2.1);
it is not required for correct dedup, so it was not done in this
phase (see §8, open point O1).

**No stemming, by design.** Jaccard runs on raw tokens, so
`votes` ≠ `vote` and `seeks` ≠ `seeking`. Stemming would raise
recall but also conflate distinct events; with a system whose hard
rule is "never merge distinct stories", the conservative choice is
raw tokens plus a high threshold. Consequence, stated honestly: the
0.75 bar catches near-identical headlines (wires, syndication,
light rewording) and will miss freely reworded reports of the same
event. That is the intended precision/recall trade-off for this
phase; recall improvements (stemming, entity-aware matching) belong
to a later phase with real multi-source data to tune against.

### 2.3 Thresholds — why 0.75 / 0.90 / 48 h

* **Cross-source Jaccard ≥ 0.75.** High enough that two different
  stories about the same topic ("Spain votes…" vs "France
  votes…", measured 0.333 in T4.5) never group, low enough that a
  reworded wire headline (measured 0.889 in T4.5/T4.8) does.
* **Same-source Jaccard ≥ 0.90.** The same outlet re-reporting its
  own story (updates, corrections, new URL) is common; 0.90 keeps
  those visible as review candidates without ever story-grouping
  them — a story is, by definition, multi-publisher. T4.8 proves
  both sides: same-source 1.0 is a candidate, same-source 0.889 is
  not.
* **48-hour window on effective time** (`published_at` when the
  source states one, else `discovered_at`). Two similar headlines a
  week apart are a recurring topic, not the same event. T4.9 proves
  72 h apart is not a candidate and 47 h apart is.
* **Shared significant token required** (beyond stopwords): a
  high Jaccard with an empty token set is impossible by
  construction (`jaccard_similarity` returns 0.0 when either set is
  empty), and `find_near_duplicates` additionally requires a
  non-empty intersection.

### 2.4 Story grouping rules

* Title from the **earliest** member's headline (earliest by
  effective time, then id); the earliest member is primary
  (`is_primary`, position 0); `first_seen` / `last_seen` are the
  min/max effective times across members and are recomputed on
  every join.
* **One article belongs to at most one story.** If a new member
  bridges two existing stories, they merge: the largest story
  survives, its links absorb the other's, emptied stories are
  deleted.
* **Publishers are never conflated.** Coverage always names each
  member's own publisher and original URL; the story is a view over
  the articles, not a merged article.
* Same-source pairs are never grouped, however similar.

### 2.5 Discovery details

* **Stable internal ID:** every new article gets `public_id =
  uuid4().hex` (32 hex chars, unique index, nullable so pre-Phase-4
  rows coexist). It is also carried in the `extract` job payload, so
  a job can reference its article without exposing the integer PK.
* **Publisher article ID (feed guid)** is stored in
  `article_metadata.extra["guid"]` and is the fourth leg of
  `find_exact` — a story re-published under a new URL but the same
  guid is still an exact duplicate (T4.7). URL guids are skipped on
  that leg (already covered by the URL legs).
* **Budget semantics preserved from Phase 3:** exact duplicates
  never consume budget; a genuinely new item past the cap reports
  `skipped_cap` and inserts nothing (T4.18, and T3.18 still green).
* **Dry-run semantics preserved:** nothing is written, but the
  exact check and budget accounting still run, so a dry run reports
  the same counts a real run would (T4.14).
* **Idempotency** is by construction: the exact check runs before
  any insert, on the normalised URL, so calling `discover` twice —
  even with different tracking params, even once as a `FeedItem`
  and once as a dict — inserts once and enqueues one job (T4.13).

---

## 3. Dedup layers (in the order discovery applies them)

| Layer | Key | Where | Effect |
|---|---|---|---|
| 1. Within-feed | guid / link (parser) | `feed_parser` | Duplicate entries in one feed dropped at parse time (Phase 3, unchanged). |
| 2. Exact — identity | `(source_id, canonical_url)` | `duplicate_detector.find_exact` | Same source, same canonical URL → existing row. DB UNIQUE constraint is the backstop. |
| 3. Exact — fingerprint | `articles.fingerprint` (UNIQUE) | `find_exact` | Same normalised URL + normalised title → existing row. |
| 4. Exact — normalised URL | `normalized_url`, any source | `find_exact` | Same story carried under the same canonical URL by another outlet → existing row (not a second article). |
| 5. Exact — publisher ID | feed `guid` in `article_metadata.extra` | `find_exact` | Same guid under a new URL → existing row. |
| 6. Near — cross-source | Jaccard ≥ 0.75, ≤ 48 h, shared token | `find_near_duplicates` + `story_grouper` | Candidate → story group created/reused. Both articles kept. |
| 7. Near — same-source | Jaccard ≥ 0.90, ≤ 48 h | `find_near_duplicates` | Candidate returned for review only. Never grouped, never merged. |

Layers 6–7 never delete, never merge, never change an article's
status or content. The only writes they cause are `stories` rows and
`story_articles` links.

---

## 4. Schema change — migration 0002 (and the two Phase 2 test updates)

Phase 4 needs two things the Phase 2 schema did not have: a stable
internal article ID and story time bounds. Both arrived the sanctioned
way — new columns plus a new numbered migration, never an edit to
`0001`:

* `articles.public_id VARCHAR(32)`, nullable, with unique index
  `ix_articles_public_id` (NULLs allowed, so the 8 pre-Phase-4 rows
  are unaffected).
* `stories.first_seen DATETIME`, `stories.last_seen DATETIME`,
  nullable.

Two Phase 2 tests had to be updated for the new migration, and the
reasons are recorded here rather than hidden:

* **T2.4** hardcoded the first-run migration list as `["0001"]`;
  it now expects `["0001", "0002"]` and 2 ledger rows. The test
  still proves exactly what it proved before (idempotency, ledger
  integrity) — only the version list changed, because a migration
  was added.
* **T2.8** compared migrated-vs-model schema SQL byte-for-byte.
  SQLite rewrites the stored `CREATE TABLE` text when `ALTER TABLE
  ADD COLUMN` runs, appending the new column as `, col TYPE`
  without the `\n\t` prefix `create_all()` emits — the same schema,
  different whitespace. The comparison now collapses whitespace
  before comparing, so it still catches any real drift (missing
  column, wrong type, missing index) while tolerating formatting.
  Verified before the change: the only differences between the two
  dumps were those two whitespace spots.

---

## 5. Phase 3 refactors (no behaviour change intended)

* `feed_parser.normalize_url` now delegates to
  `url_normalizer.normalized_url` (same str-in/str-out contract);
  the old tracking set is deleted and `TRACKING_PARAMS` is a
  re-export of the canonical strip set. `feed_parser.fingerprint_for`
  now delegates to `fingerprints.exact_fingerprint` — note this
  drops the publication date from the parser fingerprint (a
  re-published item with a corrected date is the same article).
  T4.15 pins the delegation.
* `feed_monitor.normalize_url` / `fingerprint_for` / `make_slug`
  now delegate to the canonical modules; `_insert_new_items` is now
  a thin loop over `article_discovery.discover` (budget, cap,
  dry-run and `last_discovered_at` behaviour preserved). T3.13 /
  T3.14 / T3.15 / T3.18 all still pass unchanged, and T4.14 proves
  the cycle end-to-end through discovery.

---

## 6. Live smoke check — real `data/ane.db` (8 BBC articles)

Method: the real DB was **never opened for writing**. It was copied
to `/tmp/ane-phase4-smoke.db` (script `/tmp/ane-phase4-smoke.py`),
the copy was migrated to 0002, and discovery was run against the
copy. The real file's sha256 was identical before and after
(`43cc7c2f…d9ad3c7`). Local reads only; no network.

| Check | Result |
|---|---|
| Copy migrates to 0002 | Applied `['0002']`; status clean, no pending |
| Stored rows | 8 articles, 8 jobs, 0 stories — all source `bbc-news`, all `public_id` NULL (pre-Phase-4 rows) |
| Stored fingerprints vs Phase 4 form | **8/8 differ** — expected: the fingerprint format changed (§2.2). Dedup must not depend on it, and it does not (next row) |
| Re-discover all 8 (reconstructed from stored rows) | **8/8 `exact_duplicate`**, 0 new articles, 0 new jobs |
| Re-discover all 8 with fresh tracking params (`?utm_source=smoke4&fbclid=smoke` appended) | **8/8 `exact_duplicate`**, 0 new articles, 0 new jobs |
| Pairwise headline Jaccard among the 8 | Max **0.067** (thresholds 0.75 / 0.90) — the 8 stories are genuinely distinct |
| Near-duplicate candidates among the 8 | **0/8** articles have any candidate |
| Stories after the smoke run | **0 stories, 0 story links** — correct: no multi-publisher event exists in a single-source, 8-article DB |

Verdict: discovery is idempotent against the real data, including
across the fingerprint-format change and across new tracking params,
and it correctly finds no story groups where none exist.

---

## 7. Phase 4 tests (all executed, none assumed)

Clean venv (`/tmp/ane-phase4-venv`, Python 3.12.3) with only
pytest 9.2.0, SQLAlchemy 2.1.9, feedparser 6.0.11, httpx 0.28.1.
Final run 2026-11-29 10:42 UTC: **91 passed in 2.37 s**
(9 Phase 2 + 38 Phase 3 + 44 Phase 4 items). First Phase 4 run
failed 1 test on a test-code bug only (a wrong expected value for a
trailing-slash case in T4.2 — the code was right, the expectation
contradicted the stated rule); fixed the expectation, re-ran clean.
Per-test times below are the measured `call` durations from the
Phase 4 run (44 passed in 0.94 s); parametrized cases each took
<0.005 s.

| Test ID | Description | Time (actual) | Outcome | Result |
|---|---|---|---|---|
| T4.1 | Normaliser strips tracking params (18 cases: utm_*, fbclid, gclid, at_*, ref, ref_*, __twitter_impression, igshid, twclid, msclkid, mc_*, _ga/_gac/_gl, yclid, dclid, srsltid, fb_*, vero_id, case-insensitive, keep+sort) | <0.005 s each | All 18 normalise as expected; fingerprint input == normalised URL | PASS |
| T4.2 | Normaliser: case, ports, fragments, param order, identifying params preserved (9 cases) | <0.005 s each | Scheme/host lowercased, :80/:443 stripped, :8443 kept, fragments dropped, params sorted, id/article/story/p preserved, root `/` kept, trailing `/` stripped | PASS |
| T4.2b | Normaliser: empty input and scheme-less input | <0.005 s | `""` → `("", "")`; `"not a url"` returned unchanged | PASS |
| T4.3 | Exact fingerprint: determinism + sensitivity | <0.005 s | Same inputs → same; case/whitespace/punctuation-only title change → same; real title or URL change → different; 64 hex chars | PASS |
| T4.4 | Text fingerprint | <0.005 s | Same body → same; case/whitespace-only → same; real change → different; punctuation-only → different (by design); empty/None → None | PASS |
| T4.5 | Headline tokens + Jaccard | <0.005 s | Stopwords/reporting verbs dropped; "us"/numbers kept; same-event pair 0.889 (≥0.75); different stories 0.333; empty → 0.0 | PASS |
| T4.6 | Exact duplicate: same URL, different tracking → same article; different URL → different | 0.09 s | 2nd discover returns existing id, no insert; 3rd (new URL) inserts; totals 2 articles / 2 jobs; public_id is 32-hex | PASS |
| T4.7 | Exact duplicate via fingerprint and via publisher guid | 0.03 s | All four `find_exact` legs hit the stored row; unknown article → None; discovery honours the guid leg (same guid, new URL → dup); 1 article total | PASS |
| T4.8 | Near-duplicate thresholds | 0.02 s | Cross-source 0.889 candidate; different stories none; same-source 1.0 candidate (bar 0.90); same-source 0.889 NOT a candidate | PASS |
| T4.9 | 48 h window | 0.02 s | Identical headline 72 h apart → no candidate; 47 h apart → candidate at 1.0 | PASS |
| T4.10 | Near-duplicate never deletes or merges | 0.03 s | After `check_and_link`: both articles exist, distinct ids/URLs/sources/statuses; only 2 story links added | PASS |
| T4.11 | Story grouping: 3 publishers, 1 story | 0.05 s | 1 story, 3 links, publishers {bbc, guardian, reuters} preserved, original URLs preserved, title = earliest headline, first_seen/last_seen correct, earliest is primary | PASS |
| T4.12 | Unrelated similar headlines → no group | 0.04 s | 0.333-similar pair → no story; near-identical headlines 72 h apart → no story; 0 stories total | PASS |
| T4.13 | Idempotency: discover twice → 1 article, 1 job | 0.03 s | 2nd call (dict form, different tracking) → exact_duplicate, same id; 1 article, 1 extract job with matching public_id | PASS |
| T4.14 | Monitor regression: cycle uses discovery end to end | 0.07 s | 2 new articles with public_id, jobs carry it, canonical URLs tracking-free, 2nd cycle 0 new, dry run fetches 2 items but writes nothing | PASS |
| T4.15 | Parser refactor: parser delegates to canonical normaliser | <0.005 s | `normalize_url` / `fingerprint_for` match canonical outputs on all probes; `TRACKING_PARAMS` is the canonical set | PASS |
| T4.16 | Story coverage preserves publishers | 0.03 s | Unknown story → None; coverage names each member's own publisher + original URL; canonical URLs tracking-free | PASS |
| T4.17 | Migration 0002 columns; legacy NULL public_id allowed | 0.02 s | Status current `0002`; two NULL-public_id rows coexist; story first/last_seen round-trip | PASS |
| T4.18 | Discovery budget cap | 0.03 s | Spent budget → `skipped_cap`, nothing inserted; exact duplicate past the cap still reports `exact_duplicate` | PASS |
| T2.1–T2.9 | Phase 2 regression (config, engine, migrations, constraints, indexes, schema match, concurrency) | 0.01–0.03 s each | All 9 pass unchanged (T2.4/T2.8 updated per §4) | PASS |
| T3.1–T3.18 | Phase 3 regression (parser, SSRF, conditional requests, retries, source manager, monitor cycles, dry-run, budget cap, seed) | 0.01–0.12 s each | All 38 pass unchanged | PASS |

**Total: 91 passed in 2.37 s** (final run 2026-11-29 10:42 UTC).

---

## 8. Open points / decisions for the parent

1. **O1 — Stored fingerprints are still Phase 3 form.** All 8 live
   rows carry the old fingerprint format (§2.2, §6). Dedup is
   correct without rewriting them, but a future migration that
   rewrites stored fingerprints to the Phase 4 form would make the
   fingerprint leg self-consistent. Not done here because it is not
   needed for correctness; say the word if you want it done (it must
   ship with the URL rewrite the stability rule requires, since the
   fingerprint is derived from the URL).
2. **O2 — Same-source near-duplicate candidates are not persisted.**
   `check_and_link` returns them and discovery surfaces them, but
   there is no review-queue table or admin surface for them yet, so
   a same-source candidate is visible only to the caller. If review
   matters, a `near_duplicates` table + dashboard row is a small
   later-phase addition.
3. **O3 — Recall is deliberately conservative** (no stemming, 0.75
   bar — §2.2). Freely reworded reports of the same event will not
   group until a later phase tunes matching against real
   multi-source data. No threshold change should be made without
   re-running T4.8/T4.11/T4.12 against that data.
4. **O4 — Monitor does not yet surface near-duplicate/story counts**
   in its cycle summary. `discover` returns them; wiring two counters
   into `run_cycle`'s summary is a one-line follow-up.
5. **Nothing is blocked for the next phase.** Extraction (Phase 5)
   can build on `discover`'s `extract` jobs and on
   `fingerprints.text_fingerprint` for `content_hash`.

**Phase 4 verdict: COMPLETE.** No phase-4 test failed on the final run.
