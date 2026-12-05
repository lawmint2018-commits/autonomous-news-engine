# Phase 3 — Home wired to real data, hero 7s auto-slide (React frontend redesign)

**Worktree:** `~/workspace/ane-react-frontend`, branch `react-frontend`
**Base:** HEAD `81283f6` (Phase 2)
**Commit:** `93d202b` — "Phase 3: home wired to real data, hero 7s auto-slide, remove Markets/Most Read/Explainers/Newsletter, mirror _render_homepage" (9 files, +203 / −318)
**Date:** 2026-12-05 ~00:20–02:30 PKT
**Status:** DONE — build passes, all Phase 3 gates pass as far as they can without a browser. **Not pushed, not deployed** (parent decides).
**Spec:** `~/workspace/usnews7-react-source/INTEGRATION-PLAN.md` §4, §5, §6, §8, §11, §12 (Phase 3).

> **File-name note:** the task brief said to write this report to `PHASE3-REPORT.md`, but that path already holds the tracked **backend** Phase 3 report (committed in `a6473af`, "Autonomous News Engine — Phases 1-14"). Overwriting it would destroy tracked repo content, so this React Phase 3 report lives at `PHASE3-REPORT-REACT.md` instead — same as Phase 2 did (`PHASE2-REPORT-REACT.md`). Parent to decide the naming.

> **Correction to the brief:** Markets, Most Read and Explainers were ALREADY removed from `Home.tsx`/`Blocks.tsx` in Phase 2 (see `PHASE2-REPORT-REACT.md` §6). What Phase 3 actually removed from the home was the **Newsletter** (the last remaining dead component), its strings, and all the dead CSS for the four removed blocks. Nothing else in the brief's removal list was still present.

## 1. Hero 7-second auto-slide (owner order)

**One line, exactly as specified** — `frontend/src/index.css`, line 247 (was line 289 in the demo; the file shifted during Phases 1–2):

```css
/* before */
.rail7 button[aria-current=true] .bar i { animation: fill 9s linear forwards; }
/* after */
.rail7 button[aria-current=true] .bar i { animation: fill 7s linear forwards; }
```

Nothing in `Stage.tsx` changed: arrows, numbered rail, swipe, keyboard arrows, pause button, "Up next", hover/focus/off-screen pause, and the `onAnimationEnd → go(i + 1)` advance are all untouched. The cycle already wraps with modulo, so a full cycle is now 7 stories × 7 s = **49 s** (was 63 s).

**Built-output check:** the minifier reorders the shorthand, so the literal string `fill 7s` does not appear in `dist/` — the rule is there as `aria-current=true] .bar i{animation:7s linear forwards fill}` (7 s duration, `fill` keyframes). `fill 9s`: **0 hits** in `dist/` (the only `9s` substring anywhere is a `.9s` photo-hover transition, unrelated).

## 2. Home wiring — verified, not re-derived

Phase 2 had already wired every home component to the adapter; Phase 3 verified each one reads the adapter's slots (no component re-derives selections):

| Component | Adapter slot | Law |
|---|---|---|
| `Stage` (hero) | `seven` — first 7 major non-opinion stories, newest first | `Stage.tsx:17,30` — `seven.map(id => by[id])`; `live[0]` for the stage-live line |
| `LiveBand` | `live` (top 7 major, `{text, at, story, key}`) + `liveStory` | `Blocks.tsx` — `liveStory` resolves the band's story; `Timeline` renders `live.slice(0, 5)` |
| `Front` (Top stories + Latest wire) | `top` (next 6 major) + `latest` (fresh major only) | `Blocks.tsx` — lead + 3-row + 2-text from `top`; wire from `latest` with a Show-more |
| `Feature` | `feature` — next major story not in SEVEN | `Blocks.tsx` — `by[feature]`, null-safe |
| `Opinion` | `opinion` (up to 3) | `Blocks.tsx` — `if (!opinion.length) return null` (block hidden when empty) |

**No-duplicate gate (re-run in Phase 3 against the current sources):** a fresh gate script compiled the real `src/lib/api.ts` + `src/data/adapter.ts` with `tsc` and ran them over the real `data/newsroom.json` (1,377 stories). All 15 checks passed — SEVEN 7, FEATURE 1, TOP 6, opinion 3, **1,230 slots, 1,230 unique ids, zero near-duplicate titles** (`dupKey`), SEVEN newest-first and major/non-opinion, Latest wire major-only, live 7, `liveStory` resolves, ticker 5 all resolve. (Gate script kept at `~/workspace/.tmp-test/phase3-adapter/gate3.cjs`; compiled outputs under `~/workspace/.tmp-test/phase3-adapter/out-cjs/`.) One note: the gate's first ticker check used the wrong field (`ticker` holds `{text, story}` objects; ids live in `tickerIds`) — the script was wrong, not the adapter; fixed and re-passed.

Titles pass through verbatim (adapter does not touch them); no read counts anywhere (`reads` is not in the adapted type).

## 3. Components removed

**`Newsletter()` deleted** from `frontend/src/components/home/Blocks.tsx` (the whole React 19 form-action component, its `NlState` type, the fake 600 ms submit, the mail mockup) and from `frontend/src/pages/Home.tsx` (import + `<Newsletter />`). Imports cleaned: `useActionState`, `LStory`, `Logo` removed from `Blocks.tsx` (all were Newsletter-only).

**Strings deleted** from `frontend/src/i18n/en.ts` (17 keys): `nlTitle`, `nlLede`, `howOften`, `freq_daily`, `freq_weekdays`, `freq_sundays`, `email`, `emailPh`, `signUp`, `signingUp`, `nlNote`, `nlBad`, `nlOk` ("This is a demo, so no email will be sent." — gone), `mailFrom`, `mailFromSuffix`, `mailSubject`, `mailGreet`.

**Dead CSS deleted** from `frontend/src/index.css`: the `.mkts`/`.mk*` Markets block, the `.mr5`/`.mr-n`/`.mr-reads` Most Read block, the `.ex-grid` Explainers block, and the `.nl`/`.freq`/`.nl-row`/`.nl-note`/`.mail*` Newsletter block, plus all their responsive overrides. A header comment now records the removal. (These components were already gone from the JSX in Phase 2; their CSS was still shipping.)

**Greps after removal** (home files `Home.tsx`, `Blocks.tsx`, `Stage.tsx`, `index.css`, `en.ts`): `newsletter`, `Newsletter`, `market`, `Market`, `Most Read`, `Explainer`, `mr5`, `mkts`, `ex-grid`, `nlOk`, `freq_` → **0 hits** except one comment in `index.css` explaining the removal. Remaining `demo`/`sample` hits in `src/` are code comments only, never rendered strings. `t('read')` is the menu/footer "Read" section heading, not a read count.

**Left for Phase 6 (as briefed):** the "The 7am briefing" links in `frontend/src/components/Chrome.tsx` (menu line 139, footer line 229) still call `goTo('#', 'briefing', …)` — the `#briefing` anchor (the Newsletter section's `id`) no longer exists, so those links currently go to the home top with no target. The `briefing` string in `en.ts` stays because Chrome uses it. The Stage's audio "briefing" (Listen) is a different, kept feature.

## 4. Static-generator mirror — `_render_homepage`

`backend/app/sitegen/build.py` only (data, order, SEO untouched):

- **`_FONT_FILES`**: the 5 old files (Instrument Serif / Inter Tight / Newsreader) replaced by the 7 new ones — `caslon-display-400`, `caslon-text-400`, `caslon-text-400-italic`, `caslon-text-700`, `franklin-wght`, `logo-us`, `logo-news` (all already in `frontend/src/assets/fonts/`; the copy step in `build_site` needed no change).
- **`_CHROME_CSS` @font-face block**: 5 old rules → 7 new rules, same `/fonts/<name>` URLs, `font-display:swap`.
- **Font families** (whole shared sheet): `Instrument Serif` → `Libre Caslon Display` (headlines), `Newsreader` → `Libre Caslon Text` (reading serif: body, dek, cards), `Inter Tight` → `Libre Franklin` (body/UI). Wordmark uses the logo faces (`LogoUS` / `LogoNews`); footer tagline is italic Caslon Text, white.
- **Colour tokens** (whole shared sheet): `#111216` → `#0b1a33` (ink), `#464953`/`#444`/`#333` → `#34425b` (ink2), `#74777f`/`#5a5a5a` → `#5d697f` (mute), `#e3e3df`/`#d7d7d2`/`#e5e5e5`/`#e9e9e4` → `#dde3ec` (rule), `#f5f5f3`/`#fafaf7` → `#f2f5f9` (mist), `#1d1f24` → `#0b1a33`. Red `#e0182d` unchanged.
- **Dark chrome** (masthead, topbar, footer — shared, so article/section pages gain it too, which is the Phase 4–5 mirror done early): masthead/topbar `background:#060d1c`, footer `background:#040a16`, wordmark white, nav links `#c9d2e3` (current/hover white), row rules `rgb(255 255 255/.13)`, footer headings `#8f9cb5`, footer links white, Latest pill white-on-dark. Reading surface stays white; the article dock stays a white pill.
- **`_render_homepage`**: markup unchanged (lead feature + 20-card grid, same stories, same order, same major-only law — the data comes from the caller, untouched); its docstring now notes the Phase 3 tokens. Meta/OG/canonical/Twitter/JSON-LD untouched.

**Static render check** (direct `_render_homepage` call, 21 major stories from the real `newsroom.json`): 51,784 bytes, 1 feature + 20 cards, lead title present, **all 21 titles present verbatim** (HTML-escaped where needed — the first raw-string check missed one `&` title; escaped check passes), **21 unique headline slots**, Caslon ×24 / Franklin ×3 in the sheet, dark masthead `#060d1c` and footer `#040a16` present, old fonts **0**, fictional strings **0**, `<div id="root">` + masthead + footer present (complete with no JavaScript). Rendered HTML kept at `~/workspace/.tmp-test/homepage-render.html`.

**Test updates (design-token assertions only):** 7 tests asserted the OLD design and failed after the mirror — they were updated to the new tokens, keeping every behavioural assertion (sizes, line-heights, clamps, layout) intact:
- `test_design_responsive.py::test_r02` — sticky masthead background `#fff` → `#060d1c`.
- `test_phase34_article_unify.py::test_t34_1` — body `Newsreader 19px/1.7, #1d1f24` → `Libre Caslon Text 19px/1.7, #0b1a33`.
- `test_phase34_article_unify.py::test_t34_2` — drop cap / subheads `Instrument Serif` → `Libre Caslon Display`.
- `test_phase34_article_unify.py::test_t34_4` — title `Instrument Serif` → `Libre Caslon Display`, dek `Newsreader` → `Libre Caslon Text`.
- `test_phase37_section_card_grid.py::test_t37_2` — card dek `Newsreader` → `Libre Caslon Text`.
- `test_phase41_typography.py::test_t41_1` — keypoints border `#e3e3df` → `#dde3ec`; `.qa` border `#e5e5e5` → `#dde3ec`.
- `test_phase41_typography.py::test_t41_2_font_face_families_match_spa_names` — 5 faces → 7, families now Caslon Display/Text, Franklin, LogoUS, LogoNews, `font-display:swap` ×7.

## 5. Build + test results

**Frontend:** `npm run build` (`tsc -b && vite build`) — **exit 0, zero TypeScript errors**. `dist/` 712 KB; JS main chunk 403.44 KB (132.88 KB gzip); CSS 43.08 KB (10.23 KB gzip); exactly the 7 kept woff2 files in `dist/assets/`.

**Backend suite** (fresh venv at `~/workspace/ane-test-venv`, `pytest 9.2.0`, `TMPDIR=~/workspace/.tmp-test` — note: `/tmp` is a 512 MB tmpfs and the first full run filled it, which corrupted that run's results; all numbers below used the workspace TMPDIR):

| Run | Failed | Passed | Skipped |
|---|---|---|---|
| HEAD baseline (`81283f6`, stashed) | 23 | 783 | 18 |
| Post-change (before test updates) | 28 | 778 | 18 |
| **Final (after test updates)** | **21** | **785** | **18** |

Final failure list is a **strict subset of the HEAD baseline** (verified with `comm`): zero regressions from Phase 3. The 21 remaining failures are all pre-existing at HEAD — tests reading old-frontend paths that Phase 1/2 removed (`frontend/src/styles/app.css`, `src/data/sections.js`, `src/components/Article.jsx`), the GA4-less new `frontend/index.html` shell (Phase 7 item), and two flaky tests (`test_t41_2_fonts_copied_into_dist_and_declared`, `test_T78_max_seconds_respected` — each passed in at least one of the three full runs). The parent's briefed baseline (806/3/15) does not reproduce in this environment at HEAD (23 failed here); the honest comparison is HEAD-vs-final in the same environment, which is clean.

## 6. Gate evidence

| Check | Result |
|---|---|
| Hero rule in `src/index.css` | `fill 7s linear forwards` (line 247), `fill 9s` 0 hits |
| Hero rule in built `dist/` CSS | `animation:7s linear forwards fill`; `fill 9s` 0 hits |
| `dist/` grep: `newsletter`, `Newsletter`, `sample photo`, `sample data`, `gulf-compact`, `mara lindqvist` | **0 hits each** |
| Adapter slots (real data) | 1,230 slots, 1,230 unique, 0 near-dup titles — ALL CHECKS PASSED |
| Static homepage render | 1 feature + 20 cards, 21/21 titles verbatim, 21 unique headlines, new tokens, 0 fictional |
| `npm run build` | exit 0, zero TS errors |
| Backend suite | 21 failed / 785 passed / 18 skipped — subset of HEAD baseline (23/783/18), zero new failures |

## 7. What needs LIVE BROWSER verification (cannot be done from this VM)

- Hero cycles every 7 s and wraps 7→1 — watch 3 full cycles (~2.5 min); arrow click restarts the 7 s timer on the new slide; hover pauses; pause button stops it; no slide change mid-fade (1.1 s cross-fade is independent of the fill timer).
- No broken images on the home page (all 1,377 stories have images in this snapshot, but the render path needs a live look).
- Pre-rendered homepage matches the SPA visually (same dark masthead, lead story, card grid, dark footer).
- No-JS homepage complete and usable (static render verified by inspection above, not in a browser).
- No console errors on home load; 2-minute poll picks up a new story.
- The Chrome menu/footer "The 7am briefing" links (Phase 6 item) currently point at a removed anchor — confirm the dead-target behaviour live, or fold the fix into Phase 6.

## 8. Commit

Commit: `93d202b` — "Phase 3: home wired to real data, hero 7s auto-slide, remove Markets/Most Read/Explainers/Newsletter, mirror _render_homepage". Local only, **not pushed**. This report is committed separately (see `git log`).

Files changed (9): `frontend/src/index.css`, `frontend/src/pages/Home.tsx`, `frontend/src/components/home/Blocks.tsx`, `frontend/src/i18n/en.ts`, `backend/app/sitegen/build.py`, `backend/tests/test_design_responsive.py`, `backend/tests/test_phase34_article_unify.py`, `backend/tests/test_phase37_section_card_grid.py`, `backend/tests/test_phase41_typography.py`. Net: +203 / −318 lines. `dist/` and `node_modules/` gitignored, not committed.

## 9. Notes / open items for the parent

- **Not pushed, not deployed.** Do not deploy this build — sections/topics/article pages are not fully wired yet (Phases 4–5).
- **Demo source untouched** — only read from `~/workspace/usnews7-react-source/usnews7/`.
- **Main clone, `ane-ga4` worktree, and `~/workspace/usnews7-frontend-source/` untouched.**
- **The three queued data handovers (QA-03, classifier re-filing, T-02) were not run.**
- **GA4 in the new shell is still missing** (`frontend/index.html` has no gtag — `test_ga4_tag_on_every_rendered_page` fails at HEAD too). That is the Phase 7 carry-over from `ane-ga4`, not a Phase 3 item — but it means the SPA currently ships no analytics.
- **Test environment notes:** `/tmp` is a 512 MB tmpfs — the full pytest suite fills it (356 MB of `pytest-of-root` alone) and corrupts results; future runs must set `TMPDIR` into the workspace (used here) or clean `/tmp` first. The reusable venv is at `~/workspace/ane-test-venv` (pytest 9.2.0 + backend requirements). The suite has flaky/order-dependent tests (`test_t41_2_fonts_copied_into_dist_and_declared`, `test_T78_max_seconds_respected`, `test_phase20/21` worker tests) — full-run counts vary by ±2 run to run; compare failure *lists*, not just counts.
- **Transform script:** the `_CHROME_CSS` edit was applied by a pattern-verified, atomic throwaway script; removed after use — the git diff is the record.
