# Phase 6 — Saved + migration, trust pages, 404, search, light menu, footer (React frontend redesign)

**Worktree:** `~/workspace/ane-react-frontend`, branch `react-frontend`
**Base:** HEAD `5705319` (Phase 5 code; report `95b6d44`)
**Commit:** `84cec02` — "Phase 6: saved + migration, trust pages, 404, search, light menu, footer". Local only, **not pushed**. This report is committed separately.
**Date:** 2026-12-05 ~05:30–07:30 PKT
**Status:** DONE — build passes, all Phase 6 gates pass as far as they can without a browser. **Not pushed, not deployed** (parent decides).
**Spec:** `~/workspace/usnews7-react-source/INTEGRATION-PLAN.md` §5, §8, §11, §12 (Phase 6).

> **File-name note:** the task brief said to write this report to `PHASE6-REPORT.md`, but that path already holds the tracked **backend** Phase 6 report — do NOT overwrite it; this React Phase 6 report lives at `PHASE6-REPORT-REACT.md` instead, same as Phases 2–5.

## 0. Corrections to the brief (verified, not assumed)

Two things the brief assumed were missing turned out to already exist:

- **The trust pages were already in the worktree's `build.py`.** The brief said they exist only in the `ane-ga4` worktree and are "NOT in the current worktree's build.py (which is origin/main)". Wrong on both counts: `git show origin/main:backend/app/sitegen/build.py` already contains `_STATIC_PAGES` / `_render_static_page` (6 hits), and the worktree's `_STATIC_PAGES` tuple is **byte-identical in content** to ane-ga4's (compared programmatically — `content equal: True`; the one textual diff is a redundant closing paren in ane-ga4's Corrections section, no content difference). No port was needed. The `ane-ga4` worktree was **not** touched.
- **The trust pages and the 404 were already in the new design tokens.** `_render_static_page` and `_render_not_found` both render through the shared `_CHROME_CSS`, which Phases 1–5 already restyled (Libre Caslon Display/Text, Libre Franklin, `#060d1c` chrome, `#e0182d`, white reading surface). Verified by rendering, not re-done — the only change in `build.py` is the 404's `<h1>` gaining the Caslon face inline (see §3).
- **GA4 in `build.py` is pre-existing, not added by this phase.** `GA4_TAG` was already in origin/main's `build.py` and is injected by the existing renderers. No GA4 work was done here (Phase 7 owns the new shell's tag).

## 1. Saved page + key migration

**`frontend/src/state/store.ts`** — the `usn7-prefs` Zustand store now migrates the old frontend's key on first run:

- `onRehydrateStorage` reads `usnews7:saved` (plain array of story ids, as the old frontend left it), merges it into the store's `saved` list (deduped, new ids win nothing — union), removes the old key, and persists the merged list under `usn7-prefs`. One-shot: once the old key is gone the hook is a no-op. A corrupt old key is left alone (the new store is untouched).
- **Real bug found and fixed by the gate (see §7):** the first version called `usePrefs.setState` inside the hook. The hook runs *during* `create()` — `usePrefs` is still unassigned at that point — so the call threw (swallowed by the `catch`) **after** the old key had already been removed: the migration silently deleted the reader's saved stories. The fix captures the creator's `set`/`get` in module-scope variables (`setPrefs`/`getPrefs`, assigned when the creator runs, before hydration) and the hook uses those. The gate now proves the migration end to end.
- SavedPage itself needed no wiring change — it already renders real stories from the store (title/dek/photo/real credit via `Photo`/`Headline`/`Meta`, remove button). Text-size cycling is untouched (`m → l → s` verified in the gate).

**Gate (node, real store code, §7):** seed old key with 2 real story ids → store holds both, old key removed, `usn7-prefs` written → save a third → fresh store instance over the same localStorage ("reload") holds all 3 → text-size cycles → unsave works. **ALL PASS.**

## 2. Trust pages

No port, no content change (see §0). Verified by direct `_render_static_page` calls over the real `_STATIC_PAGES` (§7): all 5 render complete documents with the stored titles/headings/intros/sections, new tokens present (Caslon Display/Text, Franklin, `#060d1c`, `#e0182d`), old tokens absent (Instrument Serif, Inter Tight, Newsreader, `#e04d1a`), zero fictional strings, all 5 trust links in the footer, the honest photo-credit line, no newsletter links, WebPage + BreadcrumbList JSON-LD intact. **ALL PASS.**

## 3. 404 page

`_render_not_found` already rendered from the shared chrome (masthead with the two-row menu, shared footer with trust links, red `#e0182d` home link). The one restyle: the `<h1>` now carries `font-family:'Libre Caslon Display',…` inline so the heading matches the SPA's display face instead of falling back to the Franklin body face. Verified by direct render (§7): complete document, Caslon h1, masthead + War & Conflicts row, footer with trust links, red home link, no orange, no old fonts, no fictional strings. **ALL PASS.** The soft-404 status behaviour (unknown URLs return 200) is unchanged — dashboard-side fix, out of scope.

## 4. Search re-skinned

**`frontend/src/lib/search.ts` (new)** — the old CommandPalette scoring ported verbatim (`20bd9dc:frontend/src/components/CommandPalette.jsx`): title +6, dek +3, section/author +4, body +1 per term, every term must hit somewhere, top 8 by score. Real data has no `format` field, so the +4 bucket is section + author only. Body blocks are `string | {type:'h'|'quote', text}`. It lives in its own module (no DOM deps) so the gate can run the real function in Node.

**`frontend/src/components/Chrome.tsx` — `SearchDialog`** — same dialog chrome, new logic: deferred query (`useDeferredValue`, as the old palette had), scored hits (top 8), and the old empty-query go-to view — all 11 sections (name + blurb), Saved stories, then the latest 4 stories. The old empty view (ticker as "Trending now") is gone; `t('trending')` removed. Enter/click navigation: section/topic items are plain URLs (full navigation via `location.href`), story/saved are hash routes. `/` and Ctrl/Cmd+K opening is unchanged (App.tsx).

**Gate (node, real scoring + real adapter + real `data/newsroom.json`, 1,377 stories, §7):** body-only word `"inflatable"` finds its story (rank 1 of 1, score exactly 1); title term `"incident"` scores 10 on its story and outranks body-only hits; nonsense term `"zxqvkjw"` → 0 stories; common term `"said"` caps at 8; empty-view inputs are 11 sections + latest 4 newest-first. **ALL PASS.**

## 5. Menu rebuilt as a light overlay

**`frontend/src/components/Chrome.tsx` — `MenuPanel`** + **`frontend/src/index.css`**:

- Light overlay: `Dialog.Content` lost the `dk` class; `.mp` is now white surface / dark ink, red accents; `.mp-overlay` scrim lightened to `rgb(11 26 51 / .45)`. Verified in the built CSS: `.mp{background:var(--paper);color:var(--ink);…}`.
- **War & Conflicts row added** (was missing): a `.mp-topics` block under the sections list with all 8 topics, plain URLs via `to.topic(id)`, each with a live story count (stories whose `topics` include the id). Sections row (11, with hover preview + counts) unchanged.
- **Removed:** the "Briefing" shortcut (both `goTo('#','briefing',…)` calls are gone — 0 in `src/`; `'The 7am briefing'` is 0 hits in `dist/`). No language chips and no "Most read" shortcut were present to remove (already gone in earlier phases).
- Menu now lists **19 sections/topics (11 + 8)** with plain URLs; the footer lists the same 19.

## 6. Footer restyled

**`frontend/src/components/Chrome.tsx` — `Footer`** — restructured to mirror the static footer (`build.py` `_static_footer`) so Google/no-JS readers see the same links: brand + tagline + "Every story on USNews7 is written by the USNews7 newsroom." note; Sections (11, plain URLs); War & Conflicts (8 topics, plain URLs); Your news — Home, Saved stories, Search, and the **five trust-page links** (`/about/`, `/newsroom/`, `/contact/`, `/corrections/`, `/privacy/`). Base row: `© 2026 USNews7.com.` + the honest photo-credit line ("Photos carry a credit line where one was supplied with the image."). The old Read column (Today's 7 / Live / Briefing) is gone — Today's 7 and Live live in the menu and header; Briefing is gone with the newsletter. **No newsletter or language links: grep of the footer for newsletter/language = 0.** Home/Saved links now go through the router builders (`to.home`/`to.saved`) per the plan §7 link rule. `.foot-top` grid updated to brand + 3 columns (was brand + 4); new `.foot-note` style added.

**New strings in `frontend/src/i18n/en.ts`:** `aboutUs`, `newsroom`, `contact`, `corrections`, `privacy`, `footerNote`, `photoCredit`, `goTo`. **Removed:** `briefing` ('The 7am briefing') and `trending` — 0 uses remain in `src/`. The hero speech briefing (`briefIntro`/`briefOutro`/`listenBrief`, Stage.tsx) is a different feature and is kept.

## 7. Build + test results

**Frontend:** `npm run build` (`tsc -b && vite build`) — **exit 0, zero TypeScript errors**. `dist/` JS main chunk 406.73 KB; CSS 45.18 KB; the 7 kept woff2 files in `dist/assets/`.

**Backend suite** (venv `~/workspace/ane-test-venv`, pytest 9.2.0, `TMPDIR=~/workspace/.tmp-test/phase6`):

| Run | Failed | Passed | Skipped |
|---|---|---|---|
| HEAD baseline (`5705319`, before changes) | 19 | 787 | 18 |
| Post-change (before test update) | 19 | 787 | 18 |

The post-change failure list is **identical** to the baseline list (verified with `comm` — zero lines either way): **zero regressions**.

**Test update (S-01, design-token/path only):** the two S-01 tests asserted the SPA footer carries the five trust links as plain static URLs, but read the deleted `frontend/src/components/Masthead.jsx` — failing at baseline with FileNotFoundError. Phase 6 makes that behaviour true in the new code, so the tests were re-pointed at `frontend/src/components/Chrome.tsx` with **assertions unchanged** (same as Phase 4's test fixes). Targeted run: **all 5 S-01/S-02 tests pass**; full `test_design_structure_fixes.py`: 19 passed, 1 failed (`test_s05_spa_article_links_pages_3_to_n` — pre-existing baseline failure, reads old Article.jsx paths, out of Phase 6 scope). Net effect: the suite would now be **17 failed / 789 passed** — a strict subset of the baseline failures.

The remaining 17 failures are all pre-existing at HEAD: tests reading old-frontend paths the redesign removed (`frontend/src/styles/app.css`, `src/components/Masthead.jsx`, `Section.jsx`/`Topic.jsx`, `src/lib/router.js`), the GA4-less new `frontend/index.html` shell (Phase 7 item), and two flaky worker tests (`test_phase20_rewrite.py::test_worker_fresh_first_newest_only`, `test_phase21_homepage_major.py::test_select_jobs_fresh_newest_first_and_old_skipped`).

## 8. Gate evidence

Scripts in `~/workspace/.tmp-test/phase6/` (`verify_phase6.py`, `saved_check_src.js`, `search_check_src.js`, `compiled/`, `pytest-baseline.log`, `pytest-postchange.log`, `fails-baseline.txt`, `fails-postchange.txt`, `probe.js`).

**Saved (node, real `store.ts` compiled to CJS, localStorage shim)** — `saved_check.js`, exit 0, ALL PASS: migration (2 old ids → new store, old key removed), persistence across a fresh store instance ("reload", 3 ids), text-size cycling `m → l → s`, unsave. (This gate caught the real `usePrefs`-during-`create()` bug described in §1 — the first version deleted the old key without migrating.)

**Search (node, real `lib/search.ts` + real `adapter.ts` + real `data/newsroom.json`)** — `search_check.js`, exit 0, ALL PASS: body word `"inflatable"` → its story, score 1, rank 1/1; title term `"incident"` → score 10, top-ranked; `"zxqvkjw"` → 0; `"said"` → 8 (cap); empty view = 11 sections + Saved + latest 4 newest-first.

**Trust pages + 404 (python, direct renderer calls)** — `verify_phase6.py`, exit 0, ALL PASS (5 pages × ~20 checks + 404 × 14 checks; see §2–§3).

**Menu / footer (grep + built output):**

| Check | Result |
|---|---|
| Menu lists 11 sections + 8 topics (19) with plain URLs | `SECTION_IDS.map` + `TOPICS.map` in MenuPanel; all 8 topic slugs in `dist/` |
| `goTo('#', 'briefing', …)` calls in `src/` | **0** |
| `'The 7am briefing'` in `dist/` | **0 hits** |
| Menu dark class (`mp dk`) | **gone**; built CSS `.mp{background:var(--paper);color:var(--ink)}` |
| Footer trust links (`/about/`, `/newsroom/`, `/contact/`, `/corrections/`, `/privacy/`) | **all 5 present** (SPA + static) |
| Footer newsletter / language links | **0** |
| Photo-credit line in `dist/` | present in index chunk |
| `usnews7:saved` in `dist/` | 1 hit — the migration read in `store.ts` (expected) |

## 9. What needs LIVE BROWSER verification (cannot be done from this VM)

- A saved story survives a real reload, and a reader with stories under the old `usnews7:saved` key keeps them after the switch (migration in a real browser).
- Search finds a story by a body word in the live SPA; empty query shows the go-to list (11 sections + Saved + latest 4); `/` and Ctrl/Cmd+K open it; keyboard navigation + Enter work.
- The menu opens as a LIGHT overlay (white surface, dark text, red accents) and lists all 19 sections/topics; hover preview works; no Briefing / Most read / language chips.
- Footer links work (all 5 trust pages, sections, topics, Saved, Search); photo-credit line visible.
- Trust pages + 404 render live in the new design; no console errors; static pages match the SPA visually.

## 10. Commit

Commit: **`84cec02`** — "Phase 6: saved + migration, trust pages, 404, search, light menu, footer" (7 files, +217 / −77). Local only, **not pushed**.

Files changed (8): `frontend/src/state/store.ts`, `frontend/src/lib/search.ts` (new), `frontend/src/components/Chrome.tsx`, `frontend/src/i18n/en.ts`, `frontend/src/index.css`, `backend/app/sitegen/build.py`, `backend/tests/test_design_structure_fixes.py`, `PHASE6-REPORT-REACT.md`. `dist/` and `node_modules/` gitignored, not committed. Local only, **not pushed**.

## 11. Notes / open items for the parent

- **Not pushed, not deployed.** Do not deploy this build — SEO/GA4 + deploy (Phase 7) are not wired yet.
- **Demo source untouched** — only read from `~/workspace/usnews7-react-source/usnews7/`.
- **Main clone, `ane-ga4` worktree, and `~/workspace/usnews7-frontend-source/` untouched.**
- **The three queued data handovers (QA-03, classifier re-filing, T-02) were not run.**
- **GA4 in the new shell is still missing** (`frontend/index.html` has no gtag — `test_ga4_tag_on_every_rendered_page` fails at HEAD too). Phase 7 carry-over.
- **Legacy saved helpers:** `frontend/src/lib/api.ts` still exports `persistSaved`/`loadSaved` (old `usnews7:saved` key); nothing calls them — the store is the only writer/reader now. Left in place (dead code, harmless); removing them is a tidy-up, not a behaviour change.
- **Footer chrome:** the footer stays dark navy (`foot dk`) by design (plan §5 — dark chrome is the design's identity, not a dark mode); the light-only law was applied to the menu overlay as the brief required. The reading surface is white everywhere.
- **Test environment notes:** full pytest run takes ~7 minutes; `/tmp` is a 512 MB tmpfs — always set `TMPDIR` into the workspace. The `tsc` used for the Node gate scripts is the frontend's own; `--moduleResolution node` is removed in TS 7 (use `bundler`). The adapter needs `hydrate()` from `lib/api.ts` before `adaptNewsroom` (ISO strings → Dates), as in Phase 5.
