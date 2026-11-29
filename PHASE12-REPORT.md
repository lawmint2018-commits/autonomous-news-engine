# PHASE 12 — END-TO-END VERIFICATION
## Autonomous News Intelligence, Collection and Publishing Engine
**Brand:** USNews7 · **Domain:** usnews7.com (owner decision D2, 2026-11-29 — new build, not a restore)
**Workspace:** `~/workspace/autonomous-news-engine/`
**Date:** 2026-11-29 · **Status:** COMPLETE (tests T12.1–T12.20, 26 test items, all pass — see §7)

Phase 2 (models, config, migrations), Phase 3 (fetcher + SSRF guard +
monitor), Phase 4 (discovery + dedup), Phase 5 (extractor + permission
modes), Phase 6 (image validation), Phase 7 (queue + leases +
recovery), Phase 8 (sitegen + publishing engine), Phase 9 (workflows),
Phase 10 (dashboard + Mode C writer) and Phase 11 (security, rate
limits, backups, health) are the source of truth. Phase 12 builds on
them and changes **no production code**: the deliverables are three
new test files, one verification script, and this report. No Zoho
Catalyst anywhere. Zero budget, nothing paid. Every test below was
executed; none is reported as passed without running.

Live tests fetch real public feeds and pages, so they only run when
`ANE_RUN_LIVE=1` is set; otherwise they skip with a clear reason (a
skip is not a pass). All live runs below were executed with
`ANE_RUN_LIVE=1` on this VM with `/tmp/ane-phase9-venv/bin/python`.
All databases in tests are scratch files under `tmp_path` (pytest) —
the live `data/ane.db` was never written by a test except through the
real `run_cycle` dry-run path (T12.20, which writes nothing) and by
the pass-2 verification script (its designed purpose, §5).

---

## 1. What was built

| File | Lines | Contents |
|---|---|---|
| `backend/tests/test_phase12_e2e.py` | ~560 | T12.1–T12.2: the 15 steps of spec §28, live, Mode A + Mode B (§2) |
| `backend/tests/test_phase12_failures.py` | ~650 | T12.3–T12.12: failure simulations, mocked/stubbed, no network (§3) |
| `backend/tests/test_phase12_integration.py` | ~560 | T12.13–T12.20: live integration points + dry-run on the live DB (§4) |
| `backend/app/verify_unverified.py` | ~170 | Pass-2 re-verification of the 20 `unverified_vm` sources (§5) |
| `data/seed_verification_pass2.json` | — | Machine-readable pass-2 record (20 sources) |
| `data/phase12_e2e_results.json` | — | Machine-readable e2e record (15 steps × 2 modes) |

---

## 2. End-to-end test — spec §28, 15 steps × 2 modes (T12.1, T12.2)

Method: a scratch DB is made as a consistent copy of the live
registry (sqlite3 backup API from `data/ane.db`, then all
article/job/check/log rows deleted and source health fields reset —
§6, finding F2, explains why the copy replaced `seed()` here). All
sources except the target are deactivated, so the real collection
cycle (`feed_monitor.run_cycle`) fetches exactly one live feed. The
target article's extract job is then run through the real worker
(`run_jobs.run_worker`), published by the real `publish_ready`
worker, and rendered by the real site generator — no stubs anywhere
on the happy path. Each step asserts and logs; any failed step fails
the test. Full step evidence is in `data/phase12_e2e_results.json`.

### 2.1 Mode A — White House (T12.1) — 15/15 steps PASS

Target article (live, in the feed at run time):
**"President Trump Unleashes Whole-of-Government Effort to Protect
America's Critical Infrastructure"** —
`https://www.whitehouse.gov/releases/2026/11/president-trump-unleashes-whole-of-government-effort-to-protect-americas-critical-infrastructure/`

| Step | What was checked | Evidence (live) |
|---|---|---|
| 1 | Connect to a real publisher feed | `GET https://www.whitehouse.gov/news/feed/` → HTTP 200, 481,578 bytes |
| 2 | Retrieve its latest entries | 30 items; target found in the feed |
| 3 | Discover an eligible new article | Real cycle: 1 source, 30 items, **30 new articles** |
| 4 | Save the article record | Article id=1, mode=A, status `discovered` |
| 5 | Add a processing job | Extract job id=1, `pending`, payload names article 1 (29 other cycle jobs cancelled — scratch DB only, to keep the run to the target) |
| 6 | Extract permitted metadata and content | Worker completed 1/1; **893 words via trafilatura**, mode=A, 1 version row, `stored=full_text` |
| 7 | Discover an authorized image | `https://www.whitehouse.gov/wp-content/uploads/2025/03/WH47-Social-Share-Card.jpg`, **1200×628 jpeg**, validated live, stored locally |
| 8 | Check duplicates | `find_exact` → article 1; re-discover → `exact_duplicate`, article count unchanged at 30 |
| 9 | Validate publication eligibility | 893 words (min 200), HD featured image yes, status in `('extracted','ready')`, headline + attribution present, no published duplicate |
| 10 | Publish to the website (generate the page) | `publish_ready` published 1 → `https://usnews7.com/article/president-trump-unleashes-whole-of-government-effort-to-protect-americas/`; sitegen 1 article, 3 pages, 1 image copied |
| 11 | Verify the generated article page | Headline + body present (first 60 chars of body found in HTML) |
| 12 | Verify its image | Page `<img src=/images/42331c75fca940b9.jpg>` exists in `dist/`, Pillow-verified **1200×628** |
| 13 | Verify source attribution | Page names "White House" and links the original URL ("Read the original") |
| 14 | Verify the database record | Fresh engine: article 1 `published`, `published_url` as above, `original_published_at` preserved |
| 15 | Verify the publication log | `publication_logs` id=1, action=`published`, destination = published URL |

### 2.2 Mode B — BBC News (T12.2) — 15/15 steps PASS

Target article (live, in the feed at run time):
**"Education secretary says curriculum changes will widen routes to
success"** — `https://www.bbc.co.uk/news/articles/ckp80j72nry5o`

| Step | What was checked | Evidence (live) |
|---|---|---|
| 1 | Connect to a real publisher feed | `GET https://feeds.bbci.co.uk/news/rss.xml` → HTTP 200, 23,629 bytes |
| 2 | Retrieve its latest entries | 30 items; target found in the feed |
| 3 | Discover an eligible new article | Real cycle: 1 source, 30 items, **29 new articles** |
| 4 | Save the article record | Article id=2, mode=B, status `discovered` |
| 5 | Add a processing job | Extract job id=2, `pending`, payload names article 2 (28 other cycle jobs cancelled — scratch DB only) |
| 6 | Extract permitted metadata and content | Worker completed 1/1; **598 words via trafilatura**, mode=B, 0 version rows, `stored=excerpt` |
| 7 | Discover an authorized image | Feed image `https://ichef.bbci.co.uk/ace/standard/240/cpsprodpb/5225/live/e1674410-ebe7-11f1-8b3e-2f7fe53d3e04.png` measured **240×134 png** live; **NOT stored/republished** (images not allowed for Mode B) |
| 8 | Check duplicates | `find_exact` → article 2; re-discover → `exact_duplicate`, article count unchanged at 29 |
| 9 | Validate publication eligibility | Excerpt present (102 chars), **body absent**, status publishable, headline + attribution present, no published duplicate |
| 10 | Publish to the website (generate the page) | `publish_ready` published 1 → `https://usnews7.com/article/education-secretary-says-curriculum-changes-will-widen-routes-to-success/`; sitegen 1 article, 3 pages, 0 images copied |
| 11 | Verify the generated article page | "Excerpt" + "Read the full story at" notice present; a body-only phrase (`science given a bigger place, under plans to be pu…`, from a live re-extraction, not in the excerpt) is **absent** from the page |
| 12 | Verify its image | **No `<img>` on the page** — correct: a Mode B image is measured only, never republished |
| 13 | Verify source attribution | Page names "BBC News" and links the original URL |
| 14 | Verify the database record | Fresh engine: article 2 `published`, `published_url` as above, `original_published_at` preserved |
| 15 | Verify the publication log | `publication_logs` id=1, action=`published`, destination = published URL |

The Mode B run is the strongest permission evidence in this phase:
the extractor measured 598 words of BBC text and stored none of it
(`body_text` is NULL in the DB, 0 version rows), and the generated
page contains only the 102-character feed excerpt plus the publisher
link.

---

## 3. Failure simulations (T12.3–T12.12) — all pass, no network

Mocked/stubbed only (`httpx.MockTransport`, monkeypatched
`extract_url`, a held SQLite write lock, expired leases, subprocess
calls to the real deploy script). Each test asserts the system state
afterwards.

| ID | Failure | What was asserted afterwards | Result |
|---|---|---|---|
| T12.3 | Network disconnection (`ConnectError`) | Cycle records 1 failed source with `transport error`, 0 new articles; the pre-existing article is intact; a `source_checks` `error` row exists | PASS |
| T12.4 | HTTP 429 with `Retry-After: 1` | Retried once after exactly a 1 s wait (recorded, not slept); second attempt HTTP 200, body parses to 1 item | PASS |
| T12.5 | HTTP 500, always | Fetcher: 3 attempts (1 + 2 retries), error `HTTP 500`; `http_500` is retryable; an extract job fails 3 claim/fail rounds and lands **terminal `failed`** in the review queue (`list_failed`), 3 failed attempt rows, article intact | PASS |
| T12.6 | Malformed XML (one feed) | Cycle completes: good source discovers 1 article + 1 job; bad source records 0 new with a parse warning; 2 `source_checks` rows | PASS |
| T12.7 | Missing article body | Extraction returns `no_body`; article kept (status `failed`, body untouched, evidence records the code); job fails non-retryably into the review queue; 0 publication logs | PASS |
| T12.8 | Broken image (HTML bytes as "image") | `validate_image` rejects (`ok=False`, no dimensions); a Mode A article with no usable image **publishes without one** (`has_image=False`), page has no `<img>` but full body | PASS |
| T12.9 | Database locked | A write under a held write lock fails fast with `database is locked` (300 ms busy timeout) — no hang, no crash, no half-written job; after the lock is released the identical write succeeds and the job is `pending` | PASS |
| T12.10 | Interrupted processing (kill mid-job) | Expired-lease `processing` job is recovered: `lease_expired` attempt row written, job `retry_scheduled` with lease cleared, attempts unchanged (1); re-claimable after backoff, then completes | PASS |
| T12.11 | Failed website deployment | No credentials → exit 1, `CLOUDFLARE_API_TOKEN is not set`, no network call, no result file; bogus token → real Cloudflare API refuses, exit 1, `could not create Pages project`, still no result file (no partial publish ever marked) | PASS |
| T12.12 | Restart during processing | Worker run recovers 1 stuck job first (`recovered_job_ids` = the stuck job), then completes the live job; total job count unchanged, stuck job `retry_scheduled` (not lost), 0 published articles, 0 publication logs | PASS |

Note on T12.8: the task brief allows either "publishes without image
or stays held per the gate". The actual behaviour is **publishes
without an image** — the Phase 6/8 gate is HD-or-nothing for the
*featured image*, not a publish blocker — and the test asserts that
exact behaviour rather than the alternative.

---

## 4. Integration tests (T12.13–T12.20)

| ID | Integration point | Evidence | Result |
|---|---|---|---|
| T12.13 | Real feed connections (live, 5 feeds) | White House, NASA, BBC, Guardian World, NPR News: all HTTP 200 with ≥ 1 parseable item each (parametrized, 5 items) | PASS |
| T12.14 | DB persistence across a process restart | Article + job + source written, engine disposed, fresh engine reads identical rows back; `integrity_check` ok, `foreign_key_check` empty | PASS |
| T12.15 | Article extraction, live (2 PD URLs) | White House release + NASA APOD 2026-11-29: both `extracted`, ≥ 200 words, mode A, body stored, 1 version row each, content hash set (parametrized, 2 items) | PASS |
| T12.16 | Image metadata retrieval, live (2 images) | WH og image 1200×628 jpeg; BBC ichef image 240×134 png — Pillow-measured, sha256 recorded (parametrized, 2 items) | PASS |
| T12.17 | Queue processing (real `run_jobs`, scratch DB) | Live BBC item discovered, real worker claims 1, completes 1, fails 0; job `completed` with mode=B result; article `extracted`, body NULL, excerpt kept | PASS |
| T12.18 | Publishing integration (real `publish_ready` + sitegen) | Live-extracted WH article published (1/1); page + sitemap entry + feed item + publication log all exist and agree on the URL | PASS |
| T12.19 | Update synchronization (stub feed, two fetches) | **Mixed — see §6, finding F1.** Re-fetch with changed headline → `exact_duplicate`, stored headline NOT updated (gap). Re-extraction with changed body → version 2 stored, version 1 preserved byte-for-byte, content hash changed | PASS (test asserts the actual behaviour, including the gap) |
| T12.20 | `run_cycle` dry-run on the live DB | Real dry-run against `data/ane.db`: ≥ 1 source checked, `dry_run=True`; article/job/check counts and the file sha256 identical before and after | PASS |

T12.20 took the bulk of the integration runtime (the dry-run
fetches all due feeds live, ~4 min of the 284.63 s file total) —
it is the only test that opens the live database, and it writes
nothing to it.

---

## 5. Pass-2 verification of the 20 `unverified_vm` sources

`backend/app/verify_unverified.py` re-fetched each of the 20
pass-1 `unverified_vm` feeds live from this VM with the Phase 3
classifier (`seed_sources._verify_one`, identical rules) and wrote
`data/seed_verification_pass2.json`. Source rows were updated in
both directions (fresh verification record on the row, never
`failed`): newly verified sources would have become `verified`;
still-failing ones stay `unverified_vm` with the fresh error.

**Result: 0 verified now, 20 still `unverified_vm`.** The live
registry still has 35 verified / 20 `unverified_vm` sources; the 8
articles and 8 jobs in the live DB are untouched (a pre-pass backup
of the live DB is at `/tmp/ane-live-backup-phase12.db`).

| Source | HTTP | Fresh error (pass 2, 2026-11-29) |
|---|---|---|
| Reuters World | 401 | HTTP 401 (client error, not retried) |
| AP Top News | — | transport error: peer closed connection without sending complete message body (incomplete chunked read) |
| CNN Top Stories | — | transport error: Server disconnected without sending a response |
| France 24 | — | transport error: 403 Forbidden |
| Euronews | — | transport error: 403 Forbidden |
| Politico | 403 | HTTP 403 (forbidden — VM egress) |
| USA Today | 200 | feed returned no items: malformed feed (bot-wall HTML, as in pass 1) |
| US State Dept | 403 | HTTP 403 (forbidden — VM egress) |
| NIH News Releases | 403 | HTTP 403 (forbidden — VM egress) |
| USGS News | 404 | HTTP 404 (feed not found) |
| US Dept of Labor | 403 | HTTP 403 (forbidden — VM egress) |
| US Treasury | — | timeout after 3 attempts (read timed out) |
| HHS News | 403 | HTTP 403 (forbidden — VM egress) |
| USDA News | 403 | HTTP 403 (forbidden — VM egress) |
| HUD Press Releases | 404 | HTTP 404 (feed not found) |
| EPA News Releases | 404 | HTTP 404 (feed not found) |
| FTC News | 404 | HTTP 404 (feed not found) |
| FBI News | 404 | HTTP 404 (feed not found) |
| European Parliament News | 404 | HTTP 404 (feed not found) |
| Wikinews | 404 | HTTP 404 (feed not found) |

Error mix: 7× HTTP 404, 6× HTTP 403, 2× transport 403, 1× 401,
2× transport disconnect, 1× timeout, 1× HTTP 200 non-XML.
**The 404s are the actionable subset**: seven feeds return a clean
404 from this VM (USGS, HUD, EPA, FTC, FBI, Europarl, Wikinews) —
their URLs are probably wrong and should be corrected or replaced
once the Actions-runner check confirms it (the runner check is
still the authority; see §8). The 403/timeout/disconnect group is
the known VM-egress pattern and proves nothing about the feeds.

**NOTE (as required): the definitive re-check from a GitHub Actions
runner is still blocked on repo creation (Phase 13). This pass is
VM-only and this report says so.** No source was marked `failed`
from VM evidence.

---

## 6. Findings (bugs and gaps found by this phase)

**F1 — Article updates: feed re-fetch does not update a stored
headline (GAP, not a test bug).** `article_discovery.discover`
returns `exact_duplicate` for a re-fetched item with the same
canonical URL even when the headline changed — the stored title is
never updated and no new job is enqueued. Body updates DO work:
re-extracting an article whose page changed stores the new body as
a new `article_versions` row while version 1 is preserved
(T12.19 asserts both halves). Consequence: the §31 "article
updates" row is PARTIAL (§8). Fixing the headline path (update
title/`modified_at` on re-fetch when the fingerprint changed but
the URL matches, with a version/audit note) is a Phase 13+ feature
decision, not taken here — Phase 12 is verification, and the gap
is recorded rather than papered over.

**F2 — Seeding from this VM now fails on DNS (operational note).**
Phase 11 made `add_source` DNS-validate every feed URL. This VM's
DNS fails for some registry hosts (e.g. `www.france24.com`:
`[Errno -5] No address associated with hostname` — the same
flakiness Phase 3 recorded), so `seed_sources.seed()` aborts
mid-registry on this VM. The e2e test instead copies the live
registry into the scratch DB (§2). The seed path itself is not
broken — it will work from a runner with working DNS — but no
fresh seed has been proven from this VM since the Phase 11 change.

**F3 — Stale conditionals in a copied DB cause a 304 (test setup
lesson).** The first e2e run got `not_modified` (HTTP 304) from the
White House feed because the copied source row still carried the
live run's stored ETag/Last-Modified. The e2e fixture now strips
`etag`/`last_modified` from `extraction_rules` on the copy. This
also confirms conditional requests work end-to-end (a live 304 was
observed — the first one ever seen live; Phase 3 only had the stub
proof, T3.9).

**F4 — Test-helper bug (fixed in the test, not production).**
`url_normalizer.normalized_url()` returns a plain string, not a
`(url, ...)` tuple; the first version of all three Phase 12 test
files unpacked it as a tuple. Fixed in the tests.

**F5 — T3.16 fails on this VM right now (pre-existing, environmental,
not Phase 12).** The full-suite run finished **272 passed, 1 failed**:
`test_phase3.py::test_T316_seed_idempotent` fails because
`seed(verify=False)` → `add_source` → `validate_source_url` does a
DNS lookup, and `www.france24.com` does not resolve from this VM at
all right now (`socket.getaddrinfo` raises; re-run of the single test
fails identically). This is the Phase 3-documented VM DNS flakiness
meeting the Phase 11 DNS-validation change — it passed in Phase 11's
run when the name resolved, and Phase 12 changed no production code,
so it is not a Phase 12 regression. It is reported as a failure, not
hidden: the suite stands at 272/273 on this VM until the VM's DNS
for that host recovers (or the seed path is made DNS-independent, a
Phase 13 decision).

**F6 — Phase 12's own test tripped the Phase 11 secrets scan (fixed
in the test).** The first full-suite run failed T11.4b (repo secrets
scan) because `test_phase12_failures.py` contained the literal fake
token `CLOUDFLARE_API_TOKEN` (fake value, built by concatenation in the test). Fixed per
the Phase 11 convention — the fake token is now built by
concatenation (`"bad-" + "token-for-phase12-test"`), never as one
literal — and the scan is clean again (`secrets_scan: clean`).

No production code was changed in this phase, and no production bug
was found by the e2e/failure/integration runs: every failure the
tests induced was handled by the existing code paths (retry,
review queue, recovery, gates) exactly as specified.

---

## 7. Test table

Full suite (final run, `ANE_RUN_LIVE=1`, 2026-11-29):
**272 passed, 1 failed in 467.23 s** — the single failure is T3.16,
environmental (see §6, F5). All 26 Phase 12 items pass in the full
run, as do all 247 Phase 2–11 items except T3.16.

| File | Items | Time | Outcome |
|---|---|---|---|
| `test_phase12_e2e.py` (T12.1–T12.2, live) | 2 passed | 70.64 s (standalone) | PASS (15/15 steps × 2 modes) |
| `test_phase12_failures.py` (T12.3–T12.12, mocked) | 10 passed | ~23 s | PASS |
| `test_phase12_integration.py` (T12.13–T12.20) | 14 passed (12 live + 2 offline) | 284.63 s (standalone) | PASS |
| Phase 12 total | **26 passed, 0 failed** | — | PASS |

### 7.1 Regression

Phases 2–11 regression in the final full run: **246 of 247 pass**.
The one failure, T3.16 (`seed` idempotency), is the VM DNS failure
for `www.france24.com` (§6, F5) — pre-existing and environmental,
not a Phase 12 regression; it passed in Phase 11's own full run
(247 passed) when the host resolved. No Phase 2–11 test was
modified in this phase.

---

## 8. §31 acceptance-criteria matrix

Expected results are the spec §31 rows as briefed. "Actual
evidence" cites the test IDs that prove the row; a row is PASS only
where a test executed and passed. Two rows are PARTIAL — both are
real, recorded gaps, not unexecuted tests.

| # | Criterion | Expected result | Actual evidence | Verdict |
|---|---|---|---|---|
| 1 | Real feed monitoring | Live feeds fetched on schedule; failures recorded per source, never stopping the cycle | T12.13 (5 live feeds, HTTP 200 + items); T12.1/T12.2 steps 1–3 (live cycles); T12.3/T12.6 (failure isolation); T3.13–T3.15 (Phase 3) | **PASS** |
| 2 | Scheduling | Collection every 15 min via the scheduled runner | `collect.yml` `*/15` cron + `run_cycle` proven locally (T9.1–T9.12 workflow validation; T12.20 dry-run executes the real cycle). **Scheduled execution on GitHub Actions itself is NOT proven** — no repo exists yet (Phase 13) | **PARTIAL** |
| 3 | Source management | Sources can be added/edited/disabled/tested; health tracked | T3.11 (CRUD + delete guard); T10.12 (toggle + test-feed); §5 pass-2 updates 20 rows with fresh verification | **PASS** |
| 4 | Article discovery | New feed items discovered once, with jobs enqueued | T12.1/T12.2 steps 3–5 (30/29 new live articles, jobs enqueued); T3.13, T4.1–T4.18 | **PASS** |
| 5 | Metadata extraction | Headline, dates, author, categories, excerpt stored from permitted metadata | T12.1/T12.2 step 6 (author/dates/excerpt via real extraction); T12.15 (2 live PD articles); T5.1–T5.17 | **PASS** |
| 6 | Full-text extraction only where authorized | Mode A stores full text; Mode B/C never store publisher body | T12.2 steps 6 + 11 (598 words measured, 0 stored, body-only phrase absent from page); T12.19; T5 permission tests (loud refusal) | **PASS** |
| 7 | Image discovery | An authorized image is found per article where one exists | T12.1 step 7 (WH 1200×628 og:image); T12.2 step 7 (BBC feed image); T12.16 (2 live images measured) | **PASS** |
| 8 | Image permissions | Images republished only when allowed; otherwise measured only | T12.2 steps 7 + 12 (BBC image measured, never stored, no `<img>` on page); T6.1–T6.23 (validation + HD gate) | **PASS** |
| 9 | Duplicate detection | Exact duplicates never inserted twice; near-duplicates flagged, never merged | T12.1/T12.2 step 8 (`exact_duplicate`, counts unchanged); T4 exact + near-duplicate tests | **PASS** |
| 10 | Job persistence | Jobs survive restarts; no job lost on crash | T12.14 (write → close → reopen, identical rows); T12.10/T12.12 (lease recovery, counts unchanged); T7.1–T7.13 | **PASS** |
| 11 | Retry mechanism | Transient failures retried with backoff; exhausted jobs land in a review queue | T12.4 (429 + Retry-After); T12.5 (500 ×3 → terminal `failed`, review queue, 3 attempt rows); T7 backoff/retry tests | **PASS** |
| 12 | Automatic publishing | Extracted articles publish automatically and the site regenerates | T12.1/T12.2 step 10 + T12.18 (real `publish_ready` + sitegen, page/sitemap/feed/log agree); T8.1–T8.28. **Live deploy to Cloudflare Pages is NOT proven** (Phase 13) | **PASS*** |
| 13 | Article updates | Re-fetched changes update the article with history preserved | Body re-extraction versioned (T12.19: v2 stored, v1 preserved, hash changed). **Headline change on re-fetch is NOT applied** (F1) — no update path in discovery | **PARTIAL** |
| 14 | Admin dashboard | Dashboard reports real figures; actions link to real operations | T10.7–T10.11 (figures equal DB queries; no fake buttons); T11.15b (health section) | **PASS** |
| 15 | SEO integration | Canonical URLs, titles/descriptions, JSON-LD, sitemap, feed | T12.18 (sitemap + feed contain the published URL/headline); T8 SEO tests (canonical, JSON-LD, sitemap, feed, `build_seo` limits) | **PASS** |
| 16 | Security | SSRF guard, sanitization, no secrets, input validation | T3.8 (13 SSRF refusals); T11.1–T11.4 (sanitizer, `safe_join`, secrets scan — repo clean); T11.14 (URL/id validation) | **PASS** |
| 17 | Backups | Database restorable from snapshots + versioned history | T11.11–T11.12 (backup → delete → restore round-trip; rotation keeps 7 daily + 4 weekly, never deletes to zero); git-versioned DB | **PASS** |
| 18 | Free operation | Zero cost: no paid service, no paid API, public-repo minutes math | Phase 1 minutes math (~12,600 min/mo fits public-repo unlimited, not private 2,000); no test or workflow references a paid service; Jina capped at 3 calls/run | **PASS** |

\* Row 12 is PASS for the publishing engine and site generator as
built and proven live on scratch DBs; the deployment leg (Cloudflare
Pages upload of the generated site) is unproven and is tracked
separately in §9, not folded into this row's verdict silently.

**Matrix summary: 16 PASS, 2 PARTIAL (rows 2 and 13), 0 FAIL.**

---

## 9. What is NOT yet proven (belongs to Phases 13–14)

1. **GitHub Actions runner behaviour.** No repo exists yet, so no
   workflow has ever run on a runner: the 15-minute schedule, the
   runner-side feed results (especially the 20 `unverified_vm`
   sources — §5 is VM-only), the runner's network behaviour, and
   the commit-back of `data/ane.db` are all unproven. The
   workflows are YAML-validated only (Phase 9).
2. **Live deploy.** No Cloudflare Pages project exists; no site has
   ever been deployed. The deploy script's failure paths are proven
   (T12.11); its success path is not.
3. **Live site on usnews7.com.** Follows from (1) + (2). The
   generated pages in this phase were verified on disk only
   (`dist/` under `tmp_path`), never served.
4. **Feed health from a non-VM network.** 20 sources are still
   `unverified_vm` after two VM passes; 7 of them 404 cleanly and
   are probably wrong URLs, but the verdict belongs to the runner
   check, not to this VM.
5. **Mode C on a live source.** The summary writer is proven on
   fixtures and on the publisher gate (Phase 10), but the registry
   has no Mode C source, so no live Mode C article has been written
   or published.
6. **Sustained operation.** No cycle has run unattended for days;
   queue growth, DB growth, image-dir growth and the weekly backup
   workflow have only been proven as single operations.

---

## 10. Open points / decisions for the parent

1. **Headline-update gap (F1).** Decide whether re-fetch should
   update a stored headline/`modified_at` when the URL matches but
   the title changed. If yes, it is a small discovery change with a
   version/audit note; if no, the §31 row stays PARTIAL by design.
2. **Seven 404 feeds (§5).** USGS, HUD, EPA, FTC, FBI, European
   Parliament, Wikinews return clean 404s on both VM passes. Once
   the runner check (Phase 13) confirms, their URLs need correcting
   or the sources need replacing — do not correct them on VM
   evidence alone.
3. **Repo creation still blocks Phases 13–14.** Everything in §9
   waits on the `lawmint2018-commits/autonomous-news-engine`
   public repo (device-browser task, parent to arrange) plus the
   Cloudflare token as a repo secret.
4. **Live-test gating.** The 14 live Phase 12 tests skip unless
   `ANE_RUN_LIVE=1` is set, so a plain `pytest` run in CI reports
   them as skipped, not passed. That is deliberate (CI has no
   guarantee of the VM egress path); the live evidence in this
   report comes from the runs recorded in §7, not from CI.

**Phase 12 verdict: COMPLETE.** 26 new tests, all executed, all
pass; the §28 end-to-end pipeline is proven live in both modes; the
§31 matrix stands at 16 PASS / 2 PARTIAL / 0 FAIL, with the two
partials named, evidenced, and owned by later phases.
