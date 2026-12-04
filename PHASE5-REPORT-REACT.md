# Phase 5 — Article page wired to real data (React frontend redesign)

**Worktree:** `~/workspace/ane-react-frontend`, branch `react-frontend`
**Base:** HEAD `6359cb6` (Phase 4 report; Phase 4 code `5121c08`)
**Commit:** `5705319` — "Phase 5: article page wired to real data, mirror _render_article_page" (9 files, +270 / −39). Local only, **not pushed**. This report is committed separately (see `git log`).
**Date:** 2026-12-05 ~03:30–05:30 PKT
**Status:** DONE — build passes, all Phase 5 gates pass as far as they can without a browser. **Not pushed, not deployed** (parent decides).
**Spec:** `~/workspace/usnews7-react-source/INTEGRATION-PLAN.md` §5, §6, §8, §11, §12 (Phase 5).

> **File-name note:** the task brief said to write this report to `PHASE5-REPORT.md`, but that path already holds the tracked **backend** Phase 5 report — do NOT overwrite it; this React Phase 5 report lives at `PHASE5-REPORT-REACT.md` instead, same as Phases 2–4.

## 0. What was already done (corrections to the brief)

Three things the brief assumed were missing turned out to already exist from Phases 1–4:

- **The static `_render_article_page` tokens were already new** — Phase 3/34 had already restyled it to the new design (Caslon Display/Text, Franklin, `#060d1c` topbar, `#e0182d`, drop cap, Key points, "More in", "Up next", Listen/Save/Share dock). Verified, not re-done; the gaps found and filled are the progress bar, the text-size dock button and the end-mark (see §3).
- **The backend dedup already existed** — `_dedup_body_blocks`, `_key_points`, `_short_credit`, `_dropcap_class` in `build.py` already implement the old Article.jsx Fix 4 logic, and `_render_article_page` already applies them. What was missing was the **SPA side**: `StoryPage.tsx` rendered `s.body` raw, with no dedup at all, and showed the dek again as Key point 1 (in the current data the dek is `summary[0]` in 1,333 of 1,377 stories).
- **The adapter already mapped every field StoryPage needs** (`imageCredit`, `topics`, `major`, `live`, `ts`, `readMins`, `summary`, body blocks). No adapter change was needed.

## 1. StoryPage wiring — every element

**`frontend/src/pages/StoryPage.tsx`** (rewritten; the demo's structure kept, the wiring fixed):

- **Verbatim title** — `<h1>{s.title}</h1>`, no clamp, no rewording; the adapter passes the title through untouched (`adapter.ts`: `title: s.title`). Verified character-for-character against the static H1 for 5 stories (see §5).
- **Italic dek** — `<p className="art-dek">` (Caslon Text italic, existing CSS).
- **Single-author byline** — `author(s.author)` resolves to the one real author ("USNews7 Newsroom"); verified in node that all 1,377 adapted stories carry exactly that author key.
- **Hero photo with the real credit** — `<figcaption>{shortCredit(s.imageCredit)}</figcaption>`, rendered **only when a credit exists** (was: credit-or-`imageAlt`, i.e. the title as a caption on the 1,263 stories without a credit — now aligned with the old Article.jsx and the static page). Only 114 of 1,377 stories carry a credit. "Sample photo." — 0 hits in `src/` and in `dist/`.
- **Key Points box** — now uses the ported `keyPoints()` (dek dropped, exact duplicates dropped), so the panel shows up to 3 points and never repeats the dek. Previously it rendered the raw `summary`, dek included.
- **Body: render-time dedup** — `keyPoints()`, `stripLeadingSentence()` and `dedupBody()` ported line-for-line from old `Article.jsx` (20bd9dc) into `frontend/src/lib/format.ts`. The SPA dedup was run in node against the real `format.ts` and compared with the backend's `_dedup_body_blocks` for the 5 verification stories: **identical output** (see §5). Subheads (`{type:'h'}`) render with the step-number style; pull-quotes: real data emits 0 quote blocks (verified across all 1,377 stories), so the branch exists but never renders — nothing invented. Drop cap via the existing `first` class; end-mark (`<Mark className="endmark" />`) after the last paragraph.
- **Tools rail** — Listen now reads the **deduped** body (title + dek + deduped blocks, via the existing `speak()`/`speech.ts`); Share tries the **Web Share API first** and falls back to copy-link (cancelled share sheets stay quiet — no spurious "Link copied" toast); Save persists via the existing `useSaveToggle` / `usn7-prefs` store; text-size cycles small/medium/large via the existing `cycleSize()` with a toast. All four buttons verified present in the built chunk.
- **"More in {section}"** — the rel band heading now reads "More in {name}" (was "More from {name}", the one string the static page disagrees with; the now-unused `moreFrom` key was removed from `en.ts`). Cards are same-section first, filled with newest overall, current story excluded — same rule as the old Article.jsx. The aside "More in" mini-list is unchanged.
- **"Up next" — NEW, was missing entirely.** Ported from old Article.jsx: the next-newest story overall, wrapping to the newest when this is the oldest; hidden when the newsroom holds a single story (next would be itself). Verified in node over the real adapted data (see §5): wraps oldest → newest, target always a real story.
- **Reading-progress bar — NEW, was missing entirely.** `Progress` component ported from old Article.jsx (3px red bar, `scaleX` fill driven by the `.body` rect, rAF-throttled scroll/resize listeners), plus `.progress` CSS in `index.css` (z-index 120, above the search/toast layers it needs to beat).
- **Inline LivePanel for live stories — rewired.** The old condition was `s.live`, which is always false in real data, so the panel could never render. Liveness now comes from the top-level live array: `isLive = live.some(u => u.story === s.id)`. That required carrying the story id through the live pipeline — `LiveItem.story` added to `types.ts`, `applyLive` in `content.tsx` now keeps `u.story` (it was dropped there before). The byline shows "Updated {live update time}" and the Kicker shows the Live tag only when `isLive` (new optional `live` override prop on `Kicker` in `ui.tsx`); the panel's `Timeline` takes a new `onlyStory` prop so it shows only that story's updates (queued items, which have no story yet, stay). Verified in node (see §5): the key live story `girl-dies-after-incident-on-small-boat-trying-to-cross-channel` is detected live, a non-live story is not, and its panel has exactly its own update(s).

## 2. What did NOT change (owner laws)

- Titles verbatim everywhere; no fictional content; no third-party source names; light reading surface; red `#e0182d`.
- `_article_json_ld` **untouched** — `git diff` shows zero lines in or around it; the JSON-LD fields were verified against the stored data instead (see §5).
- Meta / OG / canonical / Twitter Card unchanged.
- Demo source `~/workspace/usnews7-react-source/usnews7/` untouched; main clone, `ane-ga4` worktree and `~/workspace/usnews7-frontend-source/` untouched.

## 3. Static-generator mirror — `_render_article_page`

`backend/app/sitegen/build.py` only (data, order, SEO untouched):

- **Verified, no change needed:** head (title, meta description, self-canonical, OG/Twitter, article:published/modified_time, section, tags), `_article_json_ld` + FAQ JSON-LD, GA4 tag, hero figure with thumb srcset + measured dimensions + `fetchpriority="high"`, shortened credit via `_short_credit`, Key points panel via `_key_points`, deduped body via `_dedup_body_blocks`, drop cap via `_dropcap_class`, Q&A section, "More in" photo cards, "Up next", compact topbar, footer. All already in the new design tokens.
- **Gap 1 — progress bar:** `<div class="progress" aria-hidden="true"><i></i></div>` right after `<body>`, `.progress` CSS in `_CHROME_CSS` (same 3px red bar as the SPA), and the fill math added to the existing dock IIFE (same `.story-body` rect computation as the SPA's `Progress`).
- **Gap 2 — text-size dock button:** a fourth dock button (`data-dock-action="size"`, label "Text size: Default") cycles `.story-body` 17/19/22px and remembers the choice in `localStorage` under the old frontend's `usnews7:size` key. Existing tests pin the three old actions with `in page` assertions, not exact counts, so this is additive and safe — confirmed by the suite (see §4).
- **Gap 3 — end-mark:** `.story-body>p:not(.body-link):last-of-type::after` draws the SPA's small red end-mark in pure CSS (a `.78em` red square; the SPA's is the red-7 SVG tile). Scoped to a plain last paragraph so a trailing in-body link paragraph never carries it.
- The extracted dock script (3,430 bytes) passes `node --check`.

## 4. Build + test results

**Frontend:** `npm run build` (`tsc -b && vite build`) — **exit 0, zero TypeScript errors**. `dist/` 714 KB; JS main chunk 404.74 KB; CSS 44.62 KB; exactly the 7 kept woff2 files in `dist/assets/`.

**Backend suite** (venv `~/workspace/ane-test-venv`, pytest 9.2.0, `TMPDIR=~/workspace/.tmp-test/phase5` — `/tmp` is a 512 MB tmpfs and a full run fills it):

| Run | Failed | Passed | Skipped |
|---|---|---|---|
| HEAD baseline (`6359cb6`, before changes) | 19 | 787 | 18 |
| Post-change (`5705319`) | 19 | 787 | 18 |

The post-change failure list is **identical** to the baseline list (verified with `comm` — zero lines either way): **zero regressions**. The baseline list is also exactly the Phase 4 recorded final list (19), minus the 2 tests Phase 4 fixed (`test_t31_4_frontend_and_backend_topic_lists_agree`, `test_t31b_4_ai_in_every_section_list` — both now pass, as they did in Phase 4's final count).

The remaining 19 failures are all pre-existing at HEAD: tests reading old-frontend paths the redesign removed (`frontend/src/styles/app.css`, `src/components/Masthead.jsx`, `Section.jsx`/`Topic.jsx`, `src/lib/router.js`), the GA4-less new `frontend/index.html` shell (Phase 7 item), and two flaky worker tests (`test_phase20_rewrite.py::test_worker_fresh_first_newest_only`, `test_phase21_homepage_major.py::test_select_jobs_fresh_newest_first_and_old_skipped` — each passed in at least one full run in Phase 3).

## 5. Gate evidence

**Static renders (direct `_render_article_page` calls, real `data/newsroom.json`, 1,377 stories)** — script `~/workspace/.tmp-test/phase5/verify_phase5.py`, exit 0, **5 pages, 0 failures**:

| Article | Section | Paras | Subheads | Key points | Credit | Result |
|---|---|---|---|---|---|---|
| anti-government-protesters-gather-across-lebanon-in-day-of-rage-called-by | politics | 7 | 2 | 2 | yes | OK |
| nvidia-shares-plummet-and-us-markets-slide-on-ongoing-ai-concerns | ai | 7 | 2 | 2 | no | OK |
| all-aboard-venices-new-trash-eating-boat | business | 4 | 2 | 2 | no | OK — short |
| helping-faith-leaders-support-veterans-experiencing-homelessness | health | 20 | 0 | 3 | no | OK — long, no subheads |
| the-guardian-view-on-china-and-north-korea-a-crowded-relationship-benefits-kim | opinion | 7 | 2 | 2 | yes | OK |

Each check: renders end to end (`</html>`); H1 title == newsroom title character for character (and OG title agrees); every deduped body paragraph present; every subhead present; Key points ≤ 3, present in the panel, never duplicated as a body paragraph; body does not open with the dek; hero photo present with the real shortened credit (or no caption when there is no credit); "Sample photo." 0; NewsArticle JSON-LD present with headline == title, author "USNews7 Newsroom", canonical == page URL, articleSection == section, articleBody == deduped body text, wordCount correct, image present; "More in" cards link to real stories with verbatim titles; "Up next" link + title resolve to the next-newest real story; progress-bar div + all 4 dock actions + text-size script present; new tokens present, old fonts + fictional strings 0; self-canonical + OG article type intact.

**SPA-side dedup (node, real `frontend/src/lib/format.ts`)** — `dedup_entry.ts` run directly under Node 24 type-stripping: Key points 2–3 per story (dek dropped); deduped body block lists **identical** to the backend's `_dedup_body_blocks` for all 5 stories (compared element-for-element in `verify_phase5.py`).

**SPA-side adapter + live + Up-next + More-in (node, real `adapter.ts` + `hydrate`)** — `adapter_check.ts` (tsc-compiled to CommonJS; Node's type-stripper cannot resolve the extensionless imports in the source tree), **all 15 checks pass**: 1,377 stories adapted; all titles verbatim; single real author; live array carries 7 story ids; key live story detected live from the array, non-live story not; `liveStory` resolves to the key live story; inline panel has that story's own update(s); Up-next wraps oldest → newest and always targets a real story; "More in" counts per section (politics 275, ai 78, business 68, health 61, opinion 2), all same-section with the current story excluded.

**Built frontend `dist/` greps:**

| Check | Result |
|---|---|
| `Sample photo` / `sample photo` | **0 hits** |
| `gulf-compact`, `mara lindqvist`, `lumenfold`, `ray thibodeaux`, `sample data` | **0 hits each** |
| `moreFrom` (removed string) | **0 hits** |
| `Up next`, `Text size`, `More in`, `Key points`, `In this story`, `Live updates`, `Link copied` | present in the shared index chunk |
| `navigator.share`, `scaleX` (progress) | present in the StoryPage chunk |
| `.progress` | present in the built CSS |

## 6. What needs LIVE BROWSER verification (cannot be done from this VM)

- An article renders end to end in the SPA (open `#story-<slug>` for one of the 5 verified stories); the SPA title matches the static page character for character on screen.
- Listen reads the article aloud (title + dek + deduped body, no repeated dek/Key points); the rail button toggles to Stop and back.
- Save persists across reload (saved story survives; Saved page lists it).
- Share opens the native share sheet where supported, else copies the link with the toast.
- Text-size button cycles small → large → default and the body font size visibly changes.
- Reading-progress bar fills from 0 to full as the article is scrolled.
- The inline LivePanel renders on the live story (`#story-girl-dies-after-incident-on-small-boat-trying-to-cross-channel`) and only there; the byline reads "Updated …" and the Kicker shows the Live tag.
- "Up next" at the foot of an article navigates to the next-newest story; "More in {section}" cards navigate to same-section stories.
- No broken images (all 1,377 stories have images in this snapshot, but the hero and card slots need a live look); no console errors; static page matches the SPA visually (same title size, dek, byline, Key points, body, dock).
- The end-mark: SPA shows the red-7 SVG tile after the last paragraph; static shows a small red square — confirm they read as the same mark at a glance.

## 7. Commit

Commit: `5705319` — "Phase 5: article page wired to real data, mirror _render_article_page" (9 files, +270 / −39). Local only, **not pushed**. This report is committed separately (see `git log`).

Files changed (9): `frontend/src/pages/StoryPage.tsx`, `frontend/src/lib/format.ts`, `frontend/src/data/types.ts`, `frontend/src/data/content.tsx`, `frontend/src/components/ui.tsx`, `frontend/src/components/home/Blocks.tsx`, `frontend/src/i18n/en.ts`, `frontend/src/index.css`, `backend/app/sitegen/build.py`. `dist/` and `node_modules/` gitignored, not committed. Local only, **not pushed**.

## 8. Notes / open items for the parent

- **Not pushed, not deployed.** Do not deploy this build — Saved / trust pages / 404 / search / menu / footer (Phase 6) are not wired yet.
- **Demo source untouched** — only read from `~/workspace/usnews7-react-source/usnews7/`.
- **Main clone, `ane-ga4` worktree, and `~/workspace/usnews7-frontend-source/` untouched.**
- **The three queued data handovers (QA-03, classifier re-filing, T-02) were not run.**
- **GA4 in the new shell is still missing** (`frontend/index.html` has no gtag — `test_ga4_tag_on_every_rendered_page` fails at HEAD too). Phase 7 carry-over.
- **Static pages do not render the LivePanel** — liveness is a runtime condition (the live array at page-load time); the static article page is a snapshot and has no live section. If the owner wants the live story's static page to carry its updates, that needs the live array passed into `_render_article_page` at build time — a Phase 7 decision, not a Phase 5 gap.
- **Figcaption parity:** only 114 of 1,377 stories carry a photo credit, so most article pages (SPA and static alike) now show no caption under the hero photo — that is the old frontend's behaviour, restored, not a regression.
- **Test environment notes:** full pytest run takes ~7 minutes; `/tmp` is a 512 MB tmpfs — always set `TMPDIR` into the workspace. Verification scripts kept at `~/workspace/.tmp-test/phase5/` (`verify_phase5.py`, `dedup_entry.ts`, `spa_dedup.json`, `adapter_check.ts`, `pytest-baseline.log`, `pytest-postchange.log`, `fails-baseline.txt`, `fails-postchange.txt`, `dock_script.js`). Node 24 runs `.ts` directly (type-stripping) but cannot resolve extensionless imports — the adapter check was compiled to CommonJS with the project's own `tsc` instead.
