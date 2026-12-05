# Phase 4 — All 11 sections + 8 war topics in the new design (React frontend redesign)

**Worktree:** `~/workspace/ane-react-frontend`, branch `react-frontend`
**Base:** HEAD `111410f` (Phase 3 report; Phase 3 code `93d202b`)
**Commit:** `5121c08` — "Phase 4: all 11 sections + 8 war topics in the new design, mirror _render_section_page" (11 files, +115 / −31). Local only, **not pushed**. This report is committed separately (see `git log`).
**Date:** 2026-12-05 ~01:00–03:30 PKT
**Status:** DONE — build passes, all Phase 4 gates pass as far as they can without a browser. **Not pushed, not deployed** (parent decides).
**Spec:** `~/workspace/usnews7-react-source/INTEGRATION-PLAN.md` §5, §6, §7, §11, §12 (Phase 4).

> **File-name note:** the task brief said to write this report to `PHASE4-REPORT.md`, but that path already holds the tracked **backend** Phase 4 report — do NOT overwrite it; this React Phase 4 report lives at `PHASE4-REPORT-REACT.md` instead, same as Phases 2–3.

## 0. What was already done (corrections to the brief)

Three things the brief assumed were missing turned out to already exist from Phases 1–2:

- **The 11 sections already existed in the data layer.** `frontend/src/data/sections.ts` (ported in Phase 2) already lists all 11 sections in BBC menu order (world, us, politics, business, tech, ai, science, health, sports, culture, opinion) and all 8 war topics, and `frontend/src/data/content.tsx`'s `sec()` already resolves all 11. `SectionPage.tsx` filtered `stories` by `s.section === id` generically, so it already rendered any section. What Phase 4 actually had to do to it: plain-URL chips, an honest empty state, and the new `TopicPage`.
- **The `topics` / `major` fields already existed on the adapted story type** (`frontend/src/data/types.ts:10-12`, adapter `adapter.ts:74-75`). Topic pages filter on them directly.
- **The static `_render_section_page` tokens were already new** — it shares `_CHROME_CSS` with `_render_homepage`, which Phase 3 already mirrored (Caslon/Franklin, `#0b1a33` ink, dark navy masthead `#060d1c` / footer `#040a16`, red `#e0182d`). Verified, not re-done; the one gap found and filled is the topic eyebrow (see §4).
- **`explainers` was already gone from `src/`** except one comment in `index.css` (stripped by the minifier — 0 hits in `dist/`) and one word in `frontend/index.html`'s meta description, which Phase 4 removed. No `explainers` section, route, or string survives anywhere in the built output.

## 1. Sections — all 11 in the new design

**`frontend/src/pages/SectionPage.tsx`** (lead feature + card grid, all stories major + minor, newest first):

- Works for all 11 sections with no per-section code: `SECTION_IDS` (11) drives the chips row, `sec(id)` supplies name/blurb. Verified against the real `data/newsroom.json` (1,377 stories) — every section renders (see §6 for counts; smallest is opinion with 3 stories, largest world with 450).
- **Honest empty state (new):** when a section has no stories, the page now renders `<div className="empty"><p>No {name} stories yet. Stories will appear here as soon as they are collected, checked and published.</p></div>` instead of a bare header + empty grid. New string `noSectionStories` in `frontend/src/i18n/en.ts` — worded identically to the static generator's empty state, so SPA and static agree.
- **Chips now use plain URLs:** `href={to.section(x)}` (`/world/`, …) instead of the demo's `href={`#${x}`}`.
- **The `explainers` pseudo-section is gone:** it never existed in `sections.ts` / `SECTION_IDS`, and the last trace (the word in the shell's meta description) was removed from `frontend/index.html` ("Live coverage, analysis and explainers." → "Live coverage and analysis.").

## 2. Topic pages — all 8 built

**New `TopicPage` export in `frontend/src/pages/SectionPage.tsx`**, adapting `SectionPage` as the plan specifies:

- Same lead + grid layout (`s-lead` + `grid3` + `GridCard`), same `<title>{name}: USNews7</title>` shape.
- **Eyebrow "War & Conflicts"** above the H1 (the existing `.kick` style, soft-red on the dark band) and in the breadcrumb (`Home / War & Conflicts / {name}`).
- **Filter is the story's `topics` list** (`s.topics.includes(id)`), not its section — a story keeps its section and gains a topic.
- **Chips row lists the other 7 topics** with plain URLs via `to.topic(x)` (`/topic/<slug>/`), `aria-label` "Other topics" (new string `otherTopics`).
- **Same honest empty state** as sections when a topic has no stories — which is the real case for 3 of the 8 topics in the current data (sudan-vs-rsf, myanmar-vs-rebels, syria-vs-rebels all have 0 stories; see §6).
- **Wired in `frontend/src/App.tsx`:** the topic route now lazy-renders `<TopicPage id={route.id} />` (same chunk as `SectionPage`); the Phase 3 placeholder `{route.name === 'topic' && <Home />}` and its TODO comment are gone.

| Topic | Slug | Stories in current data |
|---|---|---|
| Iran vs America | iran-vs-america | 17 |
| Iran vs Israel | iran-israel | 3 |
| Ukraine vs Russia | ukraine-vs-russia | 28 |
| Israel vs Gaza | israel-vs-gaza | 15 |
| Sudan vs RSF | sudan-vs-rsf | 0 — empty state |
| Myanmar vs Rebels | myanmar-vs-rebels | 0 — empty state |
| Yemen vs Houthis | yemen-vs-houthis | 7 |
| Syria vs Rebels | syria-vs-rebels | 0 — empty state |

## 3. Routing — plain URLs everywhere, hash fallbacks kept

Every section/topic link in the SPA now goes through the router's `to.*` builders (plain URLs to the real static pages); the hash spellings still parse as legacy fallbacks in `parseRoute` (unchanged — `#world` → section, `#topic-iran-us` → topic, `#/section/world`, `#section/world`, `#topic/iran-us` all handled). Fixed in this phase (the demo's hash section links had survived in six places):

| File | Change |
|---|---|
| `pages/SectionPage.tsx` | section chips `#${x}` → `to.section(x)`; topic chips → `to.topic(x)` |
| `components/Chrome.tsx` | sticky nav links, menu list links, menu "All {name} stories", footer section links → `to.section(id)` |
| `components/ui.tsx` | `Kicker` section link `#${s.section}` → `to.section(s.section)` — this is in **every card on every page** |
| `pages/StoryPage.tsx` | breadcrumb section link + "All {name} stories" → `to.section(s.section)` |
| `components/home/Blocks.tsx` | Opinion block "All opinion" `#opinion` → `to.section('opinion')` |

Home (`#`), story (`#story-<slug>`), and saved (`#saved`) links are unchanged — hash is correct for those by design. The menu itself still lists sections only (no War & Conflicts topics row) — that is the **Phase 6** item per plan §12, not Phase 4; noted again in §7.

## 4. Static-generator mirror — `_render_section_page`

`backend/app/sitegen/build.py` only (data, order, SEO untouched):

- **Verified, no change needed:** the shared `_CHROME_CSS` already carries the Phase 3 tokens (verified on rendered output: Caslon Display/Text, Franklin, `#060d1c` masthead, `#040a16` footer, `#e0182d`; old fonts Instrument Serif / Inter Tight / Newsreader: 0 hits). The masthead already lists all 11 sections + all 8 topics with plain URLs (two rows, `aria-current` on the current page); the footer already has the four columns. Lead feature + card grid markup, max 50 stories on page 1, self-canonical, OG/Twitter, meta description — all unchanged.
- **Gap filled — topic eyebrow:** a topic page now renders `<p class="eyebrow">War &amp; Conflicts</p>` above its H1, matching the SPA `TopicPage`; new CSS rule `.section-head .eyebrow` (Franklin 13px/600, `#e0182d`, uppercase, letterspaced). Section pages do not get it (verified: 0 eyebrow hits on `/world/`). Docstring updated to record the Phase 4 mirror.

## 5. Build + test results

**Frontend:** `npm run build` (`tsc -b && vite build`) — **exit 0, zero TypeScript errors**. `dist/` 712 KB; JS main chunk 403.96 KB; CSS 43.09 KB; exactly the 7 kept woff2 files in `dist/assets/`.

**Backend suite** (venv `~/workspace/ane-test-venv`, pytest 9.2.0, `TMPDIR=~/workspace/.tmp-test` — `/tmp` is a 512 MB tmpfs and a full run fills it):

| Run | Failed | Passed | Skipped |
|---|---|---|---|
| HEAD baseline (`111410f`, changes stashed) | 21 | 785 | 18 |
| Post-change | 21 | 785 | 18 |
| **Final (after 2 test path fixes below)** | **19** | **787** | **18** |

The post-change failure list is **identical** to the baseline list (verified with `comm` — zero lines either way): zero regressions from Phase 4. The two test fixes then remove 2 pre-existing failures, so the final list is a **strict subset** of the baseline:

- `test_phase31_menu_wars_footer.py::test_t31_4_frontend_and_backend_topic_lists_agree` — read `src/data/sections.js`, which became `sections.ts` in the Phase 1/2 redesign. Path updated only; the invariant (frontend/backend topic ids, slugs and labels agree, 8 topics) is unchanged and now **passes** — it directly verifies the Phase 4 data agreement.
- `test_phase31b_ai_section.py::test_t31b_4_ai_in_every_section_list` — same one-word path fix (`.js` → `.ts`); invariant (all 11 section ids in order, `ai` right after `tech`, AI homepage block) unchanged, now **passes**.

The remaining 19 failures are all pre-existing at HEAD: tests reading old-frontend paths the redesign removed (`frontend/src/styles/app.css`, `src/components/Masthead.jsx`, `Section.jsx`/`Topic.jsx`, `src/lib/router.js`), the GA4-less new `frontend/index.html` shell (Phase 7 item), and two flaky worker tests (`test_phase20_rewrite.py::test_worker_fresh_first_newest_only`, `test_phase21_homepage_major.py::test_select_jobs_fresh_newest_first_and_old_skipped` — each passed in at least one of the three full runs in Phase 3). The briefed baseline (806/3/15) does not reproduce in this environment; the honest comparison is HEAD-vs-final in the same environment, which is clean (19 ⊆ 21).

## 6. Gate evidence

**Static renders (direct `_render_section_page` calls, real `data/newsroom.json`, 1,377 stories)** — script `~/workspace/.tmp-test/phase4/verify_phase4.py`, exit 0, **20 pages, 0 failures**:

| Page | Stories | Result |
|---|---|---|
| /world/ | 450 | OK — lead + 49 cards, all 50 titles verbatim |
| /us/ | 65 | OK |
| /politics/ | 276 | OK |
| /business/ | 69 | OK |
| /tech/ | 53 | OK |
| /ai/ | 79 | OK |
| /science/ | 36 | OK |
| /health/ | 62 | OK |
| /sports/ | 143 | OK |
| /culture/ | 141 | OK |
| /opinion/ | 3 | OK — lead + 2 cards |
| /topic/iran-vs-america/ | 17 | OK + eyebrow |
| /topic/iran-israel/ | 3 | OK + eyebrow |
| /topic/ukraine-vs-russia/ | 28 | OK + eyebrow |
| /topic/israel-vs-gaza/ | 15 | OK + eyebrow |
| /topic/sudan-vs-rsf/ | 0 | OK — honest empty state, no lead/grid |
| /topic/myanmar-vs-rebels/ | 0 | OK — honest empty state |
| /topic/yemen-vs-houthis/ | 7 | OK + eyebrow |
| /topic/syria-vs-rebels/ | 0 | OK — honest empty state |
| /opinion/ (constructed empty) | 0 | OK — honest empty state |

Each check: self-canonical correct, OG/Twitter present, new tokens present, old fonts + fictional strings 0, lead is the newest story, card count = shown − 1, every shown title present verbatim (HTML-escaped), eyebrow on topics only.

**Full site build (real DB copy, `build_site` into `~/workspace/.tmp-test/phase4-site/`, with the new `frontend/dist` for SPA tags):** 1,377 articles, **19 section pages**, 22 hub pagination pages. All 19 plain-URL paths exist as files: `/world/index.html`, `/us/`, `/politics/`, `/business/`, `/tech/`, `/ai/`, `/science/`, `/health/`, `/sports/`, `/culture/`, `/opinion/`, and `/topic/<slug>/index.html` for all 8 slugs. Spot-checked in the real output: eyebrow present on topic pages (1 hit each), 0 on `/world/`; the real Sudan page shows "No Sudan vs RSF stories yet. Stories will appear here as soon as they are collected, checked and published." with 0 lead features; canonicals `https://usnews7.com/world/` and `https://usnews7.com/topic/iran-vs-america/` correct.

**Built frontend `dist/` greps:**

| Check | Result |
|---|---|
| `explainers` (case-insensitive) | **0 hits** |
| Section ids `politics`, `health`, `sports`, `world`, `science`, `culture`, `business`, `tech` | present (SECTIONS data) |
| All 8 topic slugs | present (TOPICS data, 1–2 hits each) |
| `to.section` builder `` `/${e}/` `` + `to.topic` builder | present in `dist/assets/index-*.js` |
| `noSectionStories` empty-state string | present in `dist/assets/index-*.js` |
| "War & Conflicts" | present (TopicPage eyebrow + chips label) |

**Router hash fallbacks:** verified from the (unchanged) `parseRoute` code — `#world`, `#topic-iran-us`, `#/section/world`, `#section/world` all parse to the right route; no code change was needed, so no new risk. Live-click verification is still pending (see §7).

## 7. What needs LIVE BROWSER verification (cannot be done from this VM)

- Every plain URL returns 200 and matches its static page (all 11 sections + all 8 topics); the `_redirects` vs static-pages precedence from Phase 0 still needs its live check if not already done.
- Menu links point at plain URLs (header nav, menu panel, footer) — click one and confirm a full navigation to `/world/` (not a hash change).
- A topic page renders in the SPA from its hash fallback (`#topic-iran-us`) and from its plain URL; an empty topic (e.g. Sudan) shows its empty state in the SPA, not a blank page.
- An empty section in the SPA (construct one — no section is empty in the current data) shows the new empty state.
- Section/topic pages: no broken images (all 1,377 stories have images in this snapshot, but the render path needs a live look); no console errors; lead + grid match the static page visually.
- The menu still has no War & Conflicts topics row — Phase 6 item; confirm the owner is happy to wait for Phase 6, or fold it in then.

## 8. Commit

Commit: `5121c08` — "Phase 4: all 11 sections + 8 war topics in the new design, mirror _render_section_page" (11 files, +115 / −31). Local only, **not pushed**. This report is committed separately (see `git log`).

Files changed (11): `frontend/src/pages/SectionPage.tsx`, `frontend/src/App.tsx`, `frontend/src/components/Chrome.tsx`, `frontend/src/components/ui.tsx`, `frontend/src/components/home/Blocks.tsx`, `frontend/src/pages/StoryPage.tsx`, `frontend/src/i18n/en.ts`, `frontend/index.html`, `backend/app/sitegen/build.py`, `backend/tests/test_phase31_menu_wars_footer.py`, `backend/tests/test_phase31b_ai_section.py`. `dist/` and `node_modules/` gitignored, not committed. Local only, **not pushed**.

## 9. Notes / open items for the parent

- **Not pushed, not deployed.** Do not deploy this build — the article page (Phase 5) is not wired yet.
- **Demo source untouched** — only read from `~/workspace/usnews7-react-source/usnews7/`.
- **Main clone, `ane-ga4` worktree, and `~/workspace/usnews7-frontend-source/` untouched.**
- **The three queued data handovers (QA-03, classifier re-filing, T-02) were not run.**
- **GA4 in the new shell is still missing** (`frontend/index.html` has no gtag — `test_ga4_tag_on_every_rendered_page` fails at HEAD too). Phase 7 carry-over.
- **Count-line note (pre-existing, not changed):** on a hub page the static count line shows the page-1 chunk size (50 max), not the hub total — e.g. `/world/` says "50 stories" while the hub holds 450 (the total is in `_hub_data_html`). That is the long-standing pagination behaviour, out of Phase 4 scope; flagging it here in case the owner wants the total shown instead.
- **Test environment notes:** full pytest run takes ~8 minutes; `/tmp` is a 512 MB tmpfs — always set `TMPDIR` into the workspace. Verification scripts kept at `~/workspace/.tmp-test/phase4/` (`verify_phase4.py`, `pytest-*.log`, `failures-*.txt`, `build-site.log`); full generated site at `~/workspace/.tmp-test/phase4-site/` (19 hub pages verified there).
