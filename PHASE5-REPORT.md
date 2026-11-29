# PHASE 5 — CONTENT EXTRACTION
## Autonomous News Intelligence, Collection and Publishing Engine
**Brand:** USNews7 · **Domain:** usnews7.com (owner decision D2, 2026-11-29 — new build, not a restore)
**Workspace:** `~/workspace/autonomous-news-engine/`
**Date:** 2026-11-29 · **Status:** COMPLETE (tests T5.1–T5.17, 23 test items, all pass — see §7)

Phase 2 (models, config), Phase 3 (monitor, seed registry) and Phase 4
(discovery, dedup) are the source of truth; Phase 5 builds on them
unchanged. No Zoho Catalyst anywhere. Zero budget, nothing paid. Every
test below was executed; none is reported as passed without running.

**Brand correction applied mid-phase:** the original brief named the
proposed brand OpenWire and ordered the worker identity changed to
`OpenWire-Extractor/1.0`. The owner then decided D2 (2026-11-29): the
brand is **USNews7**, the domain **usnews7.com** — same as before, but
a NEW build, not a restore. The OpenWire proposal is dropped. The
worker User-Agent default is therefore
`USNews7-Extractor/1.0 (usnews7.com)` (configurable via config, as
briefed), and no code in this phase says OpenWire — the only
occurrences of that string in the tree are three negative assertions
in T5.1 that the UA contains no such name. The Phase 2 `project_name`
default and feed User-Agent were updated to USNews7 / usnews7.com at
the same time (no Phase 2 test pinned the old values).

---

## 1. What was built

| File | Lines | Contents |
|---|---|---|
| `backend/app/services/extraction/__init__.py` | 93 | The sanctioned import path for the salvaged worker: imports `extract_url`, `pick_best_image`, `word_count` (+ rungs, `fetch_html`, image helpers) from `backend.worker.extractor` and re-exports them — the ladder is imported, never copied. Owns `configure()` (worker UA + CA bundle from env). |
| `backend/app/services/block_detector.py` | 125 | Paywall/CAPTCHA detector with the corrected rule (see §3). |
| `backend/app/services/permission_manager.py` | 375 | Mode A/B/C enforcement from `source_permissions` rows (see §4). |
| `backend/app/services/article_extractor.py` | 285 | `extract_article()` + Jina budget + structured failures + CLI (see §5). |
| `backend/tests/test_phase5.py` | 573 | 23 pytest items, IDs T5.1–T5.17. |
| `backend/tests/live_phase5_check.py` | 159 | Live integration script (not a pytest test): real feeds + real ladder, scratch DB only. |
| `backend/worker/extractor.py` | 383 | Salvaged module, edited only for identity + TLS + one additive field (see §2). |
| `backend/worker/__init__.py` | 12 | New package marker (the salvaged dir had none). |
| `backend/app/config.py` | 253 | `DEFAULT_WORKER_UA` / `DEFAULT_FEED_UA` / `project_name` now USNews7 (see §2). |
| `backend/requirements.txt` | — | Added the worker's deps: `requests`, `trafilatura==2.4.0`, `readability-lxml==0.9`, `beautifulsoup4`, `lxml`, `Pillow` (pinned to the versions installed in the Phase 5 venv). |
| `data/phase5_live_results.json` | — | Machine-readable record of the live integration run (§6). |

---

## 2. Salvaged worker: identity + TLS (and one additive field)

### Identity

The salvaged module's `WORKER_UA` was
`USNews7-extraction-worker/1.0 (usnews7.com)`. Per the corrected
brief it is now `USNews7-Extractor/1.0 (usnews7.com)` — the old
string appears nowhere in the module any more. It is configurable:
`Settings.worker_user_agent` (env `ANE_WORKER_USER_AGENT`, default
`USNews7-Extractor/1.0 (usnews7.com)`), applied to the module by
`extraction.configure(settings)`, which `extract_article()` calls at
the start of every extraction. The Phase 2 config default for the
feed reader was likewise changed to
`USNews7-feed-reader/1.0 (+https://usnews7.com)` and `project_name`
to `USNews7`. T5.1 / T5.1b pin all three.

### Runner-aware TLS

The salvaged code already had the right shape — `CA_BUNDLE = None`
plus `_verify()` returning `CA_BUNDLE or True` — but the bundle was
only ever set by the old runner scripts (`worker.py`, `prove_20.py`),
never by the module itself. Phase 5 made the module runner-aware at
import time:

```python
CA_BUNDLE = os.environ.get("SSL_CA_BUNDLE") or None
```

* On a GitHub Actions runner `SSL_CA_BUNDLE` is unset, `CA_BUNDLE`
  stays `None`, and `_verify()` returns `True`: `requests` verifies
  TLS against the system CA bundle exactly as normal.
* On this VM the egress proxy MITMs TLS, so the caller sets
  `SSL_CA_BUNDLE` to the proxy CA path and verification uses that
  bundle.
* Verification is NEVER disabled: `_verify()` returns a bundle path
  or `True`, never `False`.

`extraction.configure()` refreshes `CA_BUNDLE` from the current
environment on every call, so a process that gains the variable late
still picks it up. T5.2 proves both branches: env unset → `None` /
`_verify() is True`; env set → the path is used. The live run (§6)
ran with `SSL_CA_BUNDLE=/usr/local/share/ca-certificates/hatch-egress-ca.crt`
and verified TLS successfully against all five article hosts.

### One additive field

`extract_url()` now also returns `"html"` — the fetched page markup
(`None` when the fetch itself failed). The block detector needs the
raw HTML (paywall/CAPTCHA markers live in markup, not in extracted
text), and re-fetching the page to get it would double every fetch.
No ladder behaviour changed: rung order, word gates, image picking
and Jina pacing are byte-identical to the salvaged code.

---

## 3. Ladder + block detector design

### Ladder (salvaged, unchanged)

`trafilatura` (rung 0) → `readability` on the same HTML (rung 0b,
when trafilatura yields < 200 words) → Jina Reader (rung 1, text
only, neutral `curl/8.5.0` UA, ≥ 20 s pacing, 90 s backoff on 429,
cleaned markdown only — Jina raw counts never feed the 200-word
gate). Image picking: largest MEASURED variant across JSON-LD image,
og:image, twitter:image, srcset and feed media:content; true pixels
via Pillow; claimed dimensions never trusted; HD bar 1130 px.

### Block detector — the corrected rule

Proven by the old project: **a page counts as blocked ONLY when
there is block evidence AND extracted words < 200.** The old bug was
treating a marker (or the bare word "captcha" anywhere in the HTML)
as a block, which rejected pages that had extracted cleanly
(Time / Newsweek / NPR). `detect_block(html, extracted_text,
fetch_status)` returns `{blocked, evidence, words}`:

| Evidence label | What counts (real markers only) |
|---|---|
| `paywall_markup` | `paywall` / `subscribe-wall` / `subscription-wall` / `regwall` / `metered-paywall` inside a `class` / `id` / `data-*` attribute |
| `paywall_phrase` | "subscribe to continue reading", "this article is for subscribers", "you have reached your free article limit", "sign in to read the full article", … |
| `captcha_challenge` | `g-recaptcha`, `h-captcha`, `cf-challenge` / `cf-turnstile`, `data-sitekey`, `challenges.cloudflare.com`, `__cf_chl_`, `recaptcha/api.js` |
| `block_page_phrase` | "access denied", "verify you are human", "are you a robot", "you have been blocked", "unusual traffic", … |
| `http_401` / `http_403` | the fetch status itself — the article was not delivered |

Deliberately NOT evidence: the bare word "captcha" (or "paywall") in
article prose, a comment, or a footer link. And a page with ≥ 200
extracted words is NEVER blocked, however many markers its HTML
carries — evidence is still reported in that case (T5.5), the word
gate is what clears the page. An empty body with no evidence is NOT
blocked; it is a `too_short` / `no_body` extraction failure, a
different outcome (see §5). A block is a failure, never a bypass:
nothing in this phase solves, skips, or works around a CAPTCHA or
paywall.

---

## 4. Permission-mode enforcement

Authority is the Phase 2 `source_permissions` table, read together
with the cached flags on the `Source` row. Mode A requires BOTH the
`full_text` row to allow it AND `source.permission_full_text` to be
true; a disagreement resolves conservatively to not-A. Mode C comes
from an explicit `publication_rules.content_mode == "C"` override
(no Mode C source exists in the seed registry yet — all 55 are A or
B). Everything else defaults to B, the safe mode for commercial
publishers.

| | Mode A | Mode B | Mode C |
|---|---|---|---|
| Full body stored | yes | **never** | **never** |
| Image stored | yes, if images allowed | measured only, never stored | never |
| Excerpt | — | feed description, ≤ 200 chars | feed description, ≤ 200 chars |
| Facts (headline, date, source, URL, entities) | yes | yes | yes |
| `article_versions` row | yes, every store | none (no body) | none (no body) |
| Summary | — | — | `summary_status = "pending"` |

Enforcement proof (all executed, see §7):

* `store_body()` raises `PermissionRefused` (a `PermissionError`)
  for a Mode B/C source and stores nothing (T5.8).
* `apply_mode()` for Mode B forces `body_text = None`,
  `word_count = 0`, stores only the feed-description excerpt capped
  at 200 characters — the cap is enforced as 199 chars + "…" = 200
  total (T5.8, T5.8b). The excerpt comes from `article.summary`
  (feed metadata), never from the extracted body.
* Mode B never stores an image even when the ladder measured one
  (T5.10b), and writes no version row (T5.8, T5.15).
* Mode A stores full text + image + author + timestamps and writes
  a version row per store; a re-extraction writes version 2 while
  version 1 keeps the old body (T5.9, T5.16).
* Mode C stores facts only, marks `summary_status = "pending"` in
  both `extraction_evidence` and `article_metadata.extra`, carries
  feed entities when present, and invents no prose (T5.10).
* `attribution_required()`: CC basis → True; public-domain → True
  only when the permission notes say "with attribution" (EU
  institution material); pure US federal public domain → False
  (T5.10c).

**Autoflush note (found live, fixed in code):** Phase 2 sessions run
with `autoflush=False`, so permission rows added by `add_source`
earlier in the same unit of work are invisible to queries until an
explicit flush. `permission_manager` now flushes before every
permission / version / image query. This is the codebase's existing
explicit-flush pattern, not a behaviour change.

**Status-enum note:** the brief says the article row goes to
`extracted` or `extraction_failed`. The Phase 2 database CHECK
constraint on `articles.processing_status` does not contain
`extraction_failed` (its values are the §15 enum), so the row uses
`failed` and the specific reason lives in
`article.extraction_evidence.error` and in the returned result dict,
whose `status` IS `extraction_failed`. No migration was needed and
no constraint was weakened.

---

## 5. Extraction service

`extract_article(article, source, session=None, settings=None)`:

1. Applies `extraction.configure(settings)` (UA + CA).
2. Takes the feed image URL from `article_metadata.extra`
   (`image_url`) as the ladder's fallback image.
3. Gates the Jina rung with a process-wide budget
   (`Settings.max_jina_calls_per_run`, default 3;
   `reset_jina_budget()` resets it). The counter counts each
   extraction *permitted* to use Jina: the service cannot see inside
   the ladder, so a granted-but-unused Jina permission still consumes
   one unit. That is conservative by design — the cap is a hard
   ceiling on third-party calls, never a target. T5.11 proves the
   4th call in a process gets `allow_jina=False`.
4. Runs the block detector on the ladder's HTML + text. Blocked →
   `extraction_failed` / `blocked`, body untouched.
5. A fetch problem (non-200 / timeout) is fatal only when the ladder
   could not produce usable text — the Jina rung may have rescued a
   failed fetch. Otherwise Mode A applies the 200-word gate
   (`no_body` at 0 words, `too_short` below 200); Modes B/C succeed
   on a fetched page regardless of word count, since they store no
   body.
6. Applies the permission mode (§4), sets
   `processing_status = "extracted"` (or `"failed"`), records the
   full evidence payload (rung word counts, fetch status, block
   evidence, Jina allowance, mode, image) in
   `article.extraction_evidence`, flushes, and returns::

       {"status": "extracted" | "extraction_failed",
        "words": int, "extractor": str | None,
        "image": dict | None, "blocked": bool, "evidence": [str],
        "error": str | None, "mode": "A"|"B"|"C", ...}

   Failure codes are specific — `timeout`, `http_403`, `http_404`,
   `http_<status>`, `fetch_failed`, `blocked`, `too_short`,
   `no_body` — never a bare exception. A failed extraction never
   touches the stored body.

CLI: `python -m backend.app.services.article_extractor
--article-id <id> --db <path>` — extracts one stored article, prints
the result JSON, exit 0 on `extracted`, 1 on `extraction_failed`,
2 when the article is not found. Proven live on a scratch DB copy
(§6): article 1 re-extracted, exit 0, 893 words via trafilatura,
version row 2 written with version 1 preserved.

---

## 6. Live integration (real URLs, scratch DB)

Script: `backend/tests/live_phase5_check.py`. Ran 2026-11-29
10:52:18–10:54:14 UTC (~116 s) against scratch DB
`/tmp/ane-phase5-live.db` (record:
`data/phase5_live_results.json`). Production `data/ane.db` was never
opened for writing — sha256 `43cc7c2f…d9ad3c7` identical before and
after. Feeds were fetched live with the Phase 3 fetcher; articles
were discovered with Phase 4 `discover()` and extracted through the
real ladder. Jina budget granted: 3 (first three extractions);
trafilatura succeeded on all five, so Jina was never actually
called.

| # | Source / Mode | Title (truncated) | Words | Extractor | Image (measured) | Stored |
|---|---|---|---|---|---|---|
| 1 | White House / A | President Trump Unleashes Whole-of-Government Effort to Protect America's Critical Infrastructure | 893 | trafilatura | 1200×628 og:image | full text + image (id 1), version 1 |
| 2 | White House / A | Trump Administration Leads Whole-of-Government Effort to Safely Neutralize Obama-Era Explosives Threat in Iowa | 2028 | trafilatura | 1200×628 og:image (same URL, reused id 1) | full text + image, version 1 |
| 3 | NASA / A | APOD: 2026 November 29 – Barnard 68: Dark Molecular Cloud | 215 | trafilatura | 6016×4016 img-src | full text + image (id 2), version 1 |
| 4 | BBC / B | Israeli leadership rivals hold talks to break election deadlock | 487 (measured) | trafilatura | 1920×1080 img-src, measured only | excerpt only; **body NOT stored**, image NOT stored, 0 versions |
| 5 | BBC / B | Spaniards vote in general election with PM Sanchez in tight race | 387 (measured) | trafilatura | 1200×675 og:image, measured only | excerpt only; **body NOT stored**, image NOT stored, 0 versions |

Checks: 3/3 Mode A extracted; 2/2 BBC seen, 0 bodies stored.
All five fetched HTTP 200, none blocked, no evidence.

Observation (not a failure): the NASA APOD pick is the page's
largest measured image (6016×4016 `img-src`), a moonrise photograph
— the largest-measured rule does what it says, and image *relevance*
is a Phase 6 (images) concern, not a Phase 5 defect. The two White
House articles share one og:image URL and correctly reuse one `Image`
row (id 1).

---

## 7. Phase 5 tests (all executed, none assumed)

Clean venv (`/tmp/ane-phase5-venv`, Python 3.12.3) with pytest 9.2.0
plus the Phase 2–5 requirements. Unit tests use mocked fetch only
(the `extract_url` name in `article_extractor` is monkeypatched);
the live section (§6) is the only network use. Final full run:
**114 passed in 7.80 s** (9 Phase 2 + 38 Phase 3 + 44 Phase 4 +
23 Phase 5). First Phase 5 run failed 3 tests: one test bug (a
missing `ANE_` env prefix) and two failures that exposed the real
`autoflush=False` issue in §4 — fixed in production code, not by
weakening assertions.

| Test ID | Description | Time (actual) | Outcome | Result |
|---|---|---|---|---|
| T5.1 | Worker identity is USNews7: module UA, config default, project name USNews7, no OpenWire in any UA | <0.05 s | `USNews7-Extractor/1.0 (usnews7.com)` everywhere | PASS |
| T5.1b | `configure()` applies a configured UA, restores the default | <0.05 s | Test-Agent applied, then default restored | PASS |
| T5.2 | CA bundle runner-aware: unset → `None` / verify `True`; set → path used; never `False` | <0.05 s | Both branches as specified | PASS |
| T5.2b | Extraction package imports (not copies) the salvaged functions | <0.05 s | `extract_url` / `pick_best_image` / `word_count` are the worker's objects | PASS |
| T5.3 | Word "captcha" in HTML + 400 words → not blocked | <0.05 s | `blocked False`, evidence `[]`, words 400 | PASS |
| T5.4 | Paywall markers + 114 words → blocked | <0.05 s | `blocked True`, `paywall_markup` + `paywall_phrase` | PASS |
| T5.5 | Paywall markers + 500 words → not blocked | <0.05 s | `blocked False`, markers still reported | PASS |
| T5.6 | 403 + block page → blocked | <0.05 s | `blocked True`, `http_403` + `block_page_phrase` | PASS |
| T5.7 | Empty body → not blocked, too_short | <0.05 s | `blocked False`, words 0 | PASS |
| T5.7b | Real CAPTCHA challenge markup (`g-recaptcha` + `data-sitekey`) + 50 words → blocked | <0.05 s | `blocked True`, `captcha_challenge` | PASS |
| T5.8 | Mode B refusal: `store_body` raises PermissionError, body stays None; `apply_mode` stores excerpt only | 0.06 s | Refusal raised; excerpt stored; 0 version rows | PASS |
| T5.8b | Mode B excerpt capped at 200 chars | 0.05 s | 500-char feed description stored as ≤ 200 chars, body None | PASS |
| T5.9 | Mode A stores full text + version row; re-extraction writes v2, v1 preserved | 0.06 s | v1 300w, v2 320w, both bodies kept | PASS |
| T5.10 | Mode C stores facts only, summary pending | 0.06 s | Body None, `summary_status pending` in evidence + metadata, entities kept, 0 version rows | PASS |
| T5.10b | Mode B never stores a measured image | 0.07 s | 0 `images`, 0 `article_images` rows | PASS |
| T5.10c | `attribution_required()`: CC True; US public domain False; EU PD "with attribution" True | 0.05 s | All three as specified | PASS |
| T5.11 | Jina budget enforced (4th call refused) | 0.10 s | `allow_jina` = True, True, True, False; reset restores | PASS |
| T5.12 | Structured failures: timeout → `timeout`; 404 → `http_404` | 0.05 s | Both `extraction_failed`, article `failed`, body None | PASS |
| T5.13 | `too_short` (150 words) and `no_body` (empty, HTTP 200) | 0.07 s | Both `extraction_failed` with the specific code | PASS |
| T5.14 | Blocked article is a failure, not a bypass | 0.04 s | `blocked`, evidence has `paywall_markup`, body None | PASS |
| T5.15 | Mode B end-to-end: 800 measured words, body never stored | 0.06 s | `extracted`, excerpt ≤ 200 chars, 0 images, 0 versions | PASS |
| T5.16 | Mode A end-to-end with image | 0.10 s | `extracted`, 260 words, image row + hero link, 1 version | PASS |
| T5.17 | CLI `--help` | 1.44 s | Exit 0, `--article-id` + `--db` present | PASS |
| T2.1–T2.9 | Phase 2 regression | 0.01–0.03 s each | All 9 pass unchanged | PASS |
| T3.1–T3.18 | Phase 3 regression | 0.01–0.12 s each | All 38 pass unchanged | PASS |
| T4.1–T4.18 | Phase 4 regression | <0.01–0.09 s each | All 44 pass unchanged | PASS |

**Total: 114 passed in 7.80 s** (final run 2026-11-29 ~15:55 PKT).

---

## 8. Open points / decisions for the parent

1. **Nothing is blocked for the next phase.** Extraction (this
   phase) can feed the image pipeline (Phase 6) and the publisher
   gate (Phase 7) as designed.
2. **Mode C has no seeded source yet.** The seed registry is 24
   Mode A / 31 Mode B; Mode C is reachable only via an explicit
   `publication_rules.content_mode == "C"` override, proven by
   T5.10. If a real source should be Mode C, that is a registry
   decision, not a code change.
3. **Discovery still assigns A/B only.** Phase 4 `discover()` sets
   `content_mode` from `permission_full_text` (A or B). A Mode C
   source's row is corrected to C at extraction time by
   `apply_mode()`. If Mode C sources are seeded later, discovery
   should consult `mode_for()` so the row is right from birth —
   a one-line follow-up, not done here to avoid rewriting Phase 4.
4. **Article status wording.** The DB row uses `failed` (the §15
   enum); the result dict and evidence carry `extraction_failed`
   plus the specific error code (§4). If the owner wants the literal
   `extraction_failed` value in the database, that needs a migration
   rewriting the CHECK constraint — say the word.
5. **Jina budget counts permissions, not calls.** The 3-per-run cap
   is enforced by granting the Jina rung to at most 3 extractions
   per process; a granted-but-unused permission still consumes one
   unit (§5). The live run used 3 grants and 0 actual Jina calls.
   If a later phase wants call-accurate counting, the ladder would
   need to report whether the rung actually ran.
6. **Image relevance is Phase 6's problem.** The ladder picks the
   largest measured image, which on the NASA APOD page was a
   6016×4016 moonrise photo rather than the APOD figure (§6). No
   Phase 5 rule is violated; a relevance check belongs with image
   download/resize.

**Phase 5 verdict: COMPLETE.** No phase-5 test failed on the final run.
