# PHASE 6 — IMAGE PROCESSING
## Autonomous News Intelligence, Collection and Publishing Engine
**Brand:** USNews7 · **Domain:** usnews7.com (owner decision D2, 2026-11-29 — new build, not a restore)
**Workspace:** `~/workspace/autonomous-news-engine/`
**Date:** 2026-11-29 · **Status:** COMPLETE (tests T6.1–T6.23, 25 test items, all pass — see §7)

Phase 2 (models, config), Phase 3 (fetcher + SSRF guard) and Phase 5
(extractor, permission manager, salvaged worker) are the source of
truth; Phase 6 builds on them unchanged except for two small,
documented changes (§6). No Zoho Catalyst anywhere. Zero budget,
nothing paid. Every test below was executed; none is reported as
passed without running.

---

## 1. What was built

| File | Contents |
|---|---|
| `backend/app/services/image_discovery.py` | Thin wrapper around the salvaged worker's `image_candidates()` / `measure_image()` (imported via `backend.app.services.extraction`, never copied): `discover_images(html, base_url, feed_image)` returns the measurable candidates largest-first, with true measured dims. No new discovery logic. |
| `backend/app/services/image_picker.py` | The relevance fix (Phase 5 open point 5): `pick_article_image(html, base_url, feed_image)` — declared images first when HD, fallbacks only otherwise, feed image only last (see §2). Returns `{url, width, height, kind, source, tried}`. |
| `backend/app/services/image_validator.py` | `validate_image(url, session_bytes=None)`: URL → fetch (Phase 3 fetcher: redirects max 5, SSRF re-checked per hop) → HTTP 200 → Content-Type → magic bytes → Pillow `verify()` → measured dims → 8 MB size limit. Returns `{ok, width, height, format, bytes, sha256, error}`. |
| `backend/app/services/image_processor.py` | `process_image(raw_bytes, ...)`: standard derivative max 1200 px wide (JPEG q80) + thumbnail max 400 px wide (JPEG q75), aspect preserved, never upscaled, EXIF orientation applied, all other metadata stripped. Returns bytes + dims + format per derivative and the original SHA-256. |
| `backend/app/services/image_store.py` | `store_image(article, image_info, derivatives)`: content-hash filenames (`<sha256[:16]>.jpg` + `-thumb`) under `storage/images/`; writes files (skip-if-exists), upserts the `images` row and the `article_images` link; Mode B/C (and any source whose images permission forbids it) is measure-only — remote URL + dims recorded, no local file. `get_image_path(image_row)`; `prune_orphans()` lists stored files with no DB row, report-only, never deletes. |
| `backend/app/services/article_extractor.py` | Wired: after the ladder runs, the image is re-picked with `pick_article_image` using the ladder's already-measured `image_tried` list (no extra downloads), keeping the result shape the extractor already stores, plus `source` and `tried` (see §5). |
| `backend/app/services/feed_fetcher.py` | One additive field: `FetchResult.content_type` (set from the terminal response's Content-Type header) so the validator can check the claimed type. No behaviour change. |
| `backend/app/config.py` | `images_dir` default changed from `public/images` to `storage/images` (see §6). Still overridable with `ANE_IMAGES_DIR`. |
| `backend/app/models.py` | One docstring line: `Image.local_path` example now `storage/images/<hash>.jpg`. No schema change. |
| `backend/tests/test_phase6.py` | 25 pytest items, IDs T6.1–T6.23. |
| `backend/tests/live_phase6_check.py` | Live integration script (not a pytest test): the 5 Phase 5 live articles, scratch DB only. |
| `data/phase6_live_results.json` | Machine-readable record of the live run (§8). |

---

## 2. The relevance rule — and why

**The defect (Phase 5 §6/§8.6):** the salvaged worker's
`pick_best_image` takes the single largest MEASURED image on the
page. On the NASA APOD page for 2026-11-29 that picked a 6016×4016
moonrise photograph over the actual APOD figure (Barnard 68). The
largest-measured rule did what it said; largest is not most relevant.

**The rule** (`image_picker.pick_article_image`, HD bar = config
`hd_min_width`, default 1130 px):

1. **Declared images first.** A declared image is one the publisher
   itself named as the article's image in the page metadata:
   `og:image` / `og:image:secure_url`, `twitter:image` /
   `twitter:image:src`, or a JSON-LD `"image"` value. Among declared
   images that meet the HD bar, take the largest measured.
2. **Generic fallbacks only when no declared image meets the bar.**
   Generic candidates are the page's `<img src>` / `srcset` images.
   Among measured fallbacks take the largest measured (regardless of
   the HD bar — the publisher gate in a later phase decides whether a
   below-HD fallback may publish; the picker's job is to report the
   best available body image, honestly measured).
3. **Feed image only when the page has no measurable image at all.**
   The feed's media:content image is the last resort (the SCMP
   pattern from the salvaged worker: a page with no usable photo
   whose feed carries one).

**Why declared wins:** a declared image is the publisher's chosen
article photo — the image the article is *about* (or that
illustrates it) and the one its author/editor selected for sharing.
Body images may be decorative (a moonrise banner), related-story
thumbnails, author photos, or gallery extras that happen to be
larger. Presenting one of those as the article's photo would
misrepresent the story. The relevance rule exists so we never present
an unrelated image as the publisher's photo.

**Measurement:** candidate enumeration is the salvaged worker's
`image_candidates` (imported, never copied); measurement is its
`measure_image`. When the caller already has measured dimensions —
the extractor passes the ladder's `image_tried` list — no image is
downloaded again (`tried` is used as the measurement source; T6.18b
proves the measure function is never called in that mode).
Otherwise each candidate is measured, declared first, then
fallbacks, capped at 12 (`max_measure`). The returned `tried` list
records every candidate considered, in candidate order, successes
and failures, so a pick is auditable. Candidates the ladder never
measured appear in `tried` as `"not measured by ladder"` rather
than being silently dropped.

**Live proof (§8):** the NASA pick is now the APOD figure —
`barnard68v2_vlt_4000.jpg … cq5dam.web.1280.1280.jpeg`, 1280×1280,
`og:image`, `source: "declared"` — while the moonrise photo is in
the tried list, considered and rejected. The BBC #1 pick also
changed for the right reason: Phase 5 took a 1920×1080 `img-src`;
Phase 6 takes the 1200×675 `og:image` the BBC declared.

---

## 3. Validator design

`validate_image(url, session_bytes=None, settings=None, fetcher=None,
max_bytes=8 MB)`, checks in order:

1. **URL valid + http(s)** with a hostname (syntactic; `ftp://` and
   empty URLs fail here).
2. **Fetch** — via the Phase 3 fetcher (`fetch_feed`), which follows
   redirects manually (max 5) and calls `check_url_safe` on every
   hop. No SSRF logic is reimplemented here; a refused URL is never
   fetched. When `session_bytes` is supplied no fetch happens at all
   (unit tests). A fake `fetcher` object may be injected in tests.
3. **HTTP 200** (any other status / fetch error fails with the
   specific code, e.g. `http_404`).
4. **Content-Type is a real image type** — `image/jpeg`, `image/png`,
   `image/webp`, `image/gif` only. SVG (`image/svg+xml`) and
   `text/html` masquerading as an image are rejected. A missing
   Content-Type is not fatal on its own — the magic check below
   still has to pass.
5. **Magic bytes match the claimed type** — JPEG `FF D8`, PNG
   `89 50 4E 47`, WebP `RIFF…WEBP`, GIF `GIF87a`/`GIF89a`. PNG bytes
   served as `image/jpeg` fail as `magic_mismatch`.
6. **Pillow opens the bytes and `verify()` passes** — corrupt images
   are rejected. Dimensions are then read from a second Pillow open;
   claimed dimensions are never trusted.
7. **File size within limits** — originals over 8 MB are rejected.
   The check runs before Pillow parsing (cheaper; same outcome).

Returns `{ok, width, height, format, bytes, sha256, error}` where
`bytes` is the original byte count, `format` is the lower-case
Pillow format, and `sha256` is the hex digest of the original bytes.
On failure `ok` is False, dims are None, and `error` names the first
failed check.

---

## 4. Processor design

`process_image(raw_bytes, ...)` (validate first, process second;
raises `ValueError` on bytes Pillow cannot open):

* **standard** — at most `max_image_width_px` (default 1200) wide,
  aspect ratio preserved, JPEG quality 80 (config
  `image_jpeg_quality`). **Never upscaled**: an 800 px image stays
  800 px.
* **thumbnail** — at most 400 px wide, JPEG quality 75, also never
  upscaled.
* **EXIF orientation applied** (`ImageOps.exif_transpose`) so a
  phone photo displays the right way up; the orientation tag is then
  gone — derivatives carry no EXIF at all.
* **All other metadata stripped**: derivatives are saved with no
  EXIF, ICC profile, or comments (Pillow writes no metadata unless
  passed explicitly; nothing is passed).
* **No watermark/copyright handling**: no notice or watermark is
  ever added, and none present in the file is ever removed —
  processing is resize / transpose / quality only. Transparency
  (PNG/GIF alpha) is composited onto white, which is a format
  conversion, not a content edit.
* **Dedup by SHA-256 of the ORIGINAL bytes**: the same image from
  two URLs has the same `original_sha256` and therefore stores once
  (the store keys files by that hash; T6.14 proves equal bytes give
  equal hashes and different bytes give different ones). Live, the
  two White House articles share one og:image URL and produced
  exactly one file pair (§8).

---

## 5. Store design + extractor wiring

**Store** (`image_store.store_image(article, image_info, derivatives,
session, settings, role="hero")`):

* Files under `settings.images_dir` (default `storage/images`,
  §6), named `<sha256[:16]>.jpg` and `<sha256[:16]>-thumb.jpg`.
  A write is skipped when the hash file already exists — the same
  image from two URLs stores once, and an existing file is never
  overwritten.
* The `images` row is upserted by URL (measured width/height, file
  size, content type, credits when supplied, permission status from
  the source's permission basis — `public_domain` / `cc` / `unknown`,
  same mapping as Phase 5) and the `article_images` link (role
  `hero`, position 0) is created when missing. Flushes; the caller
  commits.
* **Permission gate (hard):** files are written ONLY when the source
  is Mode A **and** `permission_manager.allowed_images` allows it.
  Otherwise the call is measure-only: the `images` row is still
  created/updated with the remote URL + measured dims (for
  attribution) and the link is still recorded, but `local_path`
  stays NULL and no file is written. This is the Mode B behaviour
  (commercial publishers: measured, never republished/hosted) and
  the Mode C behaviour as well; a Mode A source whose images are not
  allowed is treated the same way. A Mode A call with no derivatives
  is also measure-only (`measure_only_no_derivatives` — nothing to
  write). The returned dict always states the reason
  (`stored` / `measure_only_permission` / `measure_only_no_derivatives`).
* `get_image_path(image_row)` resolves `local_path` against the
  project root (absolute paths pass through); None for measure-only
  rows.
* `prune_orphans(session, settings, images_dir)` lists files in the
  images dir whose path — or content hash (filename stem, ignoring a
  `-thumb` suffix) — appears in no `images.local_path`. Report-only:
  it never deletes anything in this phase.

**Extractor wiring** (`article_extractor.extract_article`): after
`extract_url` returns, when HTML was actually fetched, the image is
re-picked with `pick_article_image(html, final_url, feed_image,
hd_min_width, tried=result["image_tried"])`. Reusing the ladder's
tried list means the re-pick costs no extra downloads. A picker
failure never fails the extraction — the ladder's pick is kept.
When no HTML was fetched (failed/mock fetch) the ladder's image is
kept untouched, which is what keeps the Phase 5 mocked tests green.
The result shape is unchanged apart from two additive keys on the
image dict, `source` and `tried` (the full audit list, also stored
in `extraction_evidence`). `permission_manager._store_image` still
receives `{url, width, height, kind}` and is untouched.

---

## 6. Changes to earlier phases (deliberate, recorded)

1. **`images_dir` default is now `storage/images`, not
   `public/images`.** The Phase 6 brief names `storage/images`
   explicitly ("configurable via config, default `storage/images`
   relative to the project root"); the Phase 1/2 default
   `public/images` is superseded by that instruction. The setting
   is still overridable with `ANE_IMAGES_DIR`, and `Image.local_path`
   is stored repo-relative, so a deployment that prefers
   `public/images` sets one env var. No Phase 2 test pinned the old
   default (all 9 still pass). One docstring line in `models.py`
   was updated to match; no schema change.
2. **`FetchResult.content_type` added** to the Phase 3 fetcher
   (set from the terminal response's Content-Type header). Additive
   only; all 38 Phase 3 tests still pass. It exists so the validator
   can check the claimed type without reimplementing the fetcher's
   redirect/SSRF loop.
3. **Live `local_path` values are absolute** in the Phase 6 live
   record only, because the live run pointed `ANE_IMAGES_DIR` at a
   scratch dir outside the project root (`/tmp/ane-phase6-live-images`);
   `_relative_path` falls back to absolute there. Under the default
   config the stored path is repo-relative (`storage/images/<hash>.jpg`).

---

## 7. Phase 6 tests (all executed, none assumed)

Clean venv (`/tmp/ane-phase5-venv`, Python 3.12.3) with pytest 9.2.0
plus the Phase 2–6 requirements. Unit tests use Pillow-generated
fixture bytes and mocked/injected fetch and measure functions; no
network in any test. Final full run 2026-11-29 ~16:05 PKT:
**139 passed in 8.66 s** (9 Phase 2 + 38 Phase 3 + 44 Phase 4 +
23 Phase 5 + 25 Phase 6). Per-test times below are the measured
`call` durations from the final Phase 6 run (25 passed in 3.22 s);
tests not listed in the slowest durations took < 0.01 s each.

| Test ID | Description | Time (actual) | Outcome | Result |
|---|---|---|---|---|
| T6.1 | Validator accepts a valid JPEG (1200×675) | 0.06 s | ok, dims + format + sha256 correct | PASS |
| T6.2 | Validator accepts a valid PNG (800×600) | 0.03 s | ok, format png | PASS |
| T6.3 | Validator accepts a valid WebP (640×480) | 0.11 s | ok, format webp | PASS |
| T6.4 | Validator rejects HTML-as-image (bytes + `text/html` fetch) | <0.01 s | `unrecognized_image_data` / `text/html` rejected | PASS |
| T6.5 | Validator rejects SVG (bytes + `image/svg+xml` fetch) | <0.01 s | rejected both ways | PASS |
| T6.6 | Validator rejects corrupt bytes (JPEG magic + garbage; plain text) | <0.01 s | `corrupt_image` | PASS |
| T6.7 | Validator rejects oversize (> 8 MB, padded valid JPEG) | 0.07 s | `oversize` | PASS |
| T6.8 | Validator rejects wrong magic bytes (PNG served as `image/jpeg`) | <0.01 s | `magic_mismatch` | PASS |
| T6.9 | Validator fetch path: fake 200 JPEG ok; fake 404 → `http_404`; `ftp://` URL → `invalid_url` | <0.01 s | all three as specified | PASS |
| T6.10 | Processor resize keeps aspect (2000×1000 → standard 1200×600, thumb 400×200) | 0.20 s | dims exact | PASS |
| T6.11 | Processor never upscales a small image (800×400 stays 800×400; thumb 400×200) | 0.02 s | no upscale | PASS |
| T6.12 | Processor thumbnail dims (1600×900 PNG → thumb 400×225, real JPEG) | 0.30 s | thumb verified by re-opening | PASS |
| T6.13 | Processor EXIF transpose (orientation 6, stored 100×50 → 50×100) | <0.01 s | dims swapped | PASS |
| T6.14 | Processor dedupe: same bytes → same SHA-256; different bytes → different | 0.26 s | hashes as specified | PASS |
| T6.14b | Processor rejects invalid bytes with ValueError | <0.01 s | ValueError raised | PASS |
| T6.15 | Picker: declared og:image 1200×675 beats decorative img-src 6016×4016 | <0.01 s | pick = declared, `source: "declared"`, tried = 2 | PASS |
| T6.16 | Picker: no declared image → largest fallback (1920×1080 img-src) | <0.01 s | pick = fallback | PASS |
| T6.17 | Picker: declared image below HD bar (800×450) → fallback wins (1920×1080) | <0.01 s | pick = fallback | PASS |
| T6.18 | Picker: feed image used only when page has none; no feed → None | <0.01 s | `source: "feed"`; None without feed | PASS |
| T6.18b | Picker uses a supplied `tried` list without measuring (measure fn raises if called) | <0.01 s | pick = declared, measure never called | PASS |
| T6.19 | Discovery wrapper returns ranked measured list (6016 px first — size rank, not relevance) | <0.01 s | order [decorative, declared] | PASS |
| T6.20 | Store: hash filename, skip-if-exists on second store, one Image row, standard 1200×675 on disk | 0.36 s | same path both stores, bytes unchanged | PASS |
| T6.21 | Store Mode B: measures but does not store (row with dims, `local_path` NULL, no files) | 0.20 s | `stored` False, `measure_only_permission` | PASS |
| T6.22 | Store `prune_orphans` lists only the orphan file, never the stored pair | 0.19 s | orphans == [orphan] | PASS |
| T6.23 | Extractor wiring: mocked ladder picks decorative 6016 px, extractor returns declared og:image and stores it; decorative never gets a row | 0.08 s | image + image_stored = declared | PASS |
| T2.1–T2.9 | Phase 2 regression | 0.01–0.03 s each | All 9 pass unchanged | PASS |
| T3.1–T3.18 | Phase 3 regression | 0.01–0.12 s each | All 38 pass unchanged | PASS |
| T4.1–T4.18 | Phase 4 regression | <0.01–0.09 s each | All 44 pass unchanged | PASS |
| T5.1–T5.17 | Phase 5 regression | <0.05–1.44 s each | All 23 pass unchanged | PASS |

**Total: 139 passed in 8.66 s** (final run 2026-11-29 ~16:05 PKT).

---

## 8. Live integration (real URLs, scratch DB)

Script: `backend/tests/live_phase6_check.py`. Ran 2026-11-29
11:03:16–11:05:01 UTC (~105 s) against scratch DB
`/tmp/ane-phase6-live.db` and scratch images dir
`/tmp/ane-phase6-live-images` (record:
`data/phase6_live_results.json`). Production `data/ane.db` was never
opened for writing — sha256 `43cc7c2f…d9ad3c7` identical before and
after. The five articles are the exact Phase 5 live URLs (White
House ×2, NASA APOD, BBC ×2); each was re-extracted through the real
ladder with the relevance picker, its picked image validated over
the network, processed, and stored (Mode A) or measure-only recorded
(Mode B). Jina budget granted: 3; trafilatura succeeded on all five,
so Jina was never actually called.

| # | Source / Mode | Picked image (measured) | Validation | Derivatives | Stored |
|---|---|---|---|---|---|
| 1 | White House / A | 1200×628 og:image, `WH47-Social-Share-Card.jpg`, `declared` | jpeg, 111,433 B, sha `42331c75…` | std 1200×628, 29,243 B; thumb 400×209, 5,061 B | Yes — `42331c75fca940b9.jpg` + `-thumb.jpg`, image id 1 |
| 2 | White House / A | Same og:image as #1, `declared` | jpeg, 111,433 B, same sha | std 29,243 B; thumb 5,061 B (identical) | Yes — same files, same image id 1 (dedupe: one file pair for two articles) |
| 3 | NASA / A | **1280×1280 og:image, `barnard68v2_vlt_4000.jpg … cq5dam.web.1280.1280.jpeg`, `declared`** — the APOD figure, NOT the moonrise | jpeg, 777,547 B, sha `ede92134…` | std 1200×1200, 442,413 B; thumb 400×400, 61,531 B | Yes — `ede92134b1378bbc.jpg` + `-thumb.jpg`, image id 2 |
| 4 | BBC / B | 1200×675 og:image, ichef PNG, `declared` (Phase 5 had picked a 1920×1080 `img-src` here) | png, 1,431,615 B, sha `fbfb005b…` | std 1200×675, 111,287 B; thumb 400×225, 18,287 B (computed, not stored) | **No** — measure-only, `local_path` NULL, image id 3, `measure_only_permission` |
| 5 | BBC / B | 1200×675 og:image, ichef JPEG, `declared` | jpeg, 62,309 B, sha `483a8c46…` | std 1200×675, 65,744 B; thumb 400×225, 12,152 B (computed, not stored) | **No** — measure-only, `local_path` NULL, image id 4, `measure_only_permission` |

Checks: 5/5 articles processed, 5/5 extracted, 5/5 images validated
ok, 3/3 Mode A stored, 2/2 Mode B not stored, NASA pick is the APOD
figure (`"barnard"` in URL, no `"moonrise"`), and the moonrise photo
(`moonrise-at-vasquez-rocks…jpg`) appears in the NASA tried list —
considered and rejected, not missed. Live check exit 0.

Note: the NASA standard derivative (442,413 B) is larger than the
1200×675 BBC PNG standard (111,287 B) because it is a 1200×1200
photograph re-encoded at q80 from a 777 KB original; the size is the
honest output of the stated settings, not a failure — the thumbnail
(61,531 B) shows the same image compresses normally at small size.

---

## 9. Open points / decisions for the parent

1. **Nothing is blocked for the next phase.** The image pipeline
   (discovery → relevance pick → validation → processing → storage)
   is built, tested, and proven live; the publisher gate (Phase 7)
   can build on `pick_article_image`'s `source` and the stored
   `images` rows (measured dims + `local_path`).
2. **Fallback images below the HD bar are picked, not rejected.**
   When no declared image meets 1130 px, the picker returns the
   largest measured fallback whatever its size, and records its true
   dims. Whether such an article may publish is a Phase 7 gate
   decision, not a picker decision — the picker never invents a
   better image than the page has.
3. **`prune_orphans()` deletes nothing in this phase by design.**
   If a later phase wants actual cleanup, it needs an explicit
   owner decision (deleting files is irreversible) — the listing
   function is ready for it.
4. **The picker measures at most 12 candidates** (`max_measure`)
   when it has no supplied `tried` list. Declared images are
   enumerated first, so the cap binds on body images only; a page
   whose declared image sat beyond 12 candidates would be missed,
   but declared images are the first candidates the salvaged worker
   enumerates, so this has not occurred.
5. **`images_dir` default changed to `storage/images`** (§6). If a
   deployment wants the old `public/images` location, set
   `ANE_IMAGES_DIR` — one env var, no code change.

**Phase 6 verdict: COMPLETE.** No phase-6 test failed on the final run.
