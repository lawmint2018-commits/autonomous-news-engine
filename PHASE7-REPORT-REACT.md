# Phase 7 — SEO + deploy + live verification (React frontend redesign)

**Worktree:** `~/workspace/ane-react-frontend`, branch `react-frontend`
**Base:** HEAD `89a1c56` (Phase 6 report; code `84cec02`)
**Date:** 2026-12-05 ~07:30–10:15 PKT
**Status:** ⚠️ **BLOCKED — SEO work DONE and verified locally, but the rebase / merge / push / deploy steps did NOT run.** A system execution-risk check tripped on the `git fetch origin main` result, and the notice forbids checking out, applying, rebasing onto, or otherwise processing the fetched origin/main content without the user's explicit go-ahead. Everything up to that point is complete and committed locally (not pushed). The parent must get the user's approval to proceed — see §6 for the exact question.
**Spec:** `~/workspace/usnews7-react-source/INTEGRATION-PLAN.md` §11 (SEO checklist), §12 (Phase 7).

> **File-name note:** same as Phases 2–6 — the backend Phase 7 report would collide with `PHASE7-REPORT.md`, so this React Phase 7 report lives at `PHASE7-REPORT-REACT.md`.

## 0. What is done vs what is blocked

| Step | Status |
|---|---|
| A.1 Shell `index.html` head + GA4 | ✅ DONE, verified (§1) |
| A.2 Static generator mirror check | ✅ DONE — old fonts 0, new fonts present (§2) |
| A.3 Deploy-output files verified | ✅ DONE — local sitegen build + deploy-merge simulation (§3) |
| A.4 `npm run build` + backend suite | ✅ DONE — exit 0; **15 failed / 791 passed / 18 skipped, zero new failures** (§4) |
| B.5 Rebase onto latest origin/main | ❌ BLOCKED — fetch done (`origin/main` now `1fdb72c`), rebase NOT run (§5) |
| C. Merge to main + push | ❌ NOT DONE — blocked on B |
| D. Backdate + deploy trigger | ❌ NOT DONE — blocked on B/C |
| E. Live verification | ❌ NOT DONE — no deploy landed; pre-deploy live state recorded only (§7) |
| F. This report | ✅ DONE, committed locally |

## 1. SEO work — shell `index.html`

**`frontend/index.html`** — rewritten head, copied verbatim from the old shell at `20bd9dc:frontend/index.html` (only the entry point differs: `/src/main.tsx` vs `/src/main.jsx`; the new shell keeps `<!doctype html>` lowercase and `dir="ltr"`):

- `viewport-fit=cover` + `color-scheme: light only` restored (were missing from the new shell).
- `theme-color` verified still `#ffffff`.
- Description updated to the current slogan: "USNews7 — News from around the world, as it happens. Full stories, updated as they publish."
- OG tags: `og:title`, `og:description`, `og:image` (`https://usnews7.com/og-image.png`), `og:site_name`, `og:url`.
- Twitter Card: `summary_large_image`, title, description, image.
- `rel="canonical"` → `https://usnews7.com/`. Favicon (identical data-URI) unchanged. `<title>USNews7</title>` unchanged.
- **GA4 snippet added** — the exact two tags from `~/workspace/ane-ga4/frontend/index.html` (identical to the old shell's): loader `https://www.googletagmanager.com/gtag/js?id=G-L5SN3RPDP7` + `gtag('config', 'G-L5SN3RPDP7')`.

**Counting convention (matches the test's own docstring in `test_site_seo.py::_assert_ga4_tag_once`):** "the tag once" = loader ×1 and config ×1, both inside `<head>`. The bare measurement-id string therefore appears **twice** per page by design (once in the loader URL, once in the config call) — never count the bare id alone. Verified in the new shell: loader 1, config 1, bare id 2, all in `<head>`. The built `frontend/dist/index.html` carries the same counts.

**GA4 duplication check:** the shell has it once; `build.py` injects `GA4_TAG` once per static page (lines 720/748/2151/2793/4218/4472 are six different renderers, each injecting once). No page gets it from both sources — the deploy overwrites the Vite shell's `dist/index.html` with the pre-rendered homepage (build.py), so there is exactly one injection path per served page. Verified on rendered output (§3).

**Not done (out of the brief's scope, flagged for the parent):** the plan §11 "recommended improvement" of firing a `gtag('config', …, {page_path})` page-view on SPA route change (hash navigations `#story-…` currently fire no separate pageview, so GA4 under-counts story reads). No code was added for this; it needs a decision, not silent scope creep.

## 2. Static generator mirror — verified

- Old fonts in `build.py`: **0** — but only after a cleanup. The 5 hits were all in comments (lines 957, 969, 1326–1327, 1648); no rendered output ever used them. The three comments were reworded to drop the old font names so the gate grep is literally 0. Comment-only change, no behaviour change.
- New fonts in `build.py`: **49 hits** (`Caslon`/`Franklin`).
- `_render_homepage`, `_render_section_page`, `_render_article_page`, `_render_static_page`, `_render_not_found` all render through the shared new-token chrome (verified by direct render in §3: Caslon + Franklin + `#060d1c` present, old fonts absent on every page type).

## 3. Deploy-output verification (local build, not a deploy)

Ran the real sitegen build against the worktree's local `data/ane.db` (Dec 4, 18:26) into `~/workspace/.tmp-test/phase7/dist` — exit 0, **1,423 pages, 1,377 newsroom stories, 1,439 sitemap entries, 650 news-sitemap entries, 50 feed items, 19 section pages, 5 static pages, 19 homepage pages, 22 hub pagination pages** (2 gate-excluded articles, same class as before).

Files present in the sitegen `dist/`:

| File | Present |
|---|---|
| `sitemap.xml` (1,439 URLs) | ✅ |
| `news-sitemap.xml` (650 URLs) | ✅ |
| `robots.txt` (lists both sitemaps) | ✅ |
| `feed.xml` (50 items) | ✅ |
| `_redirects` | ✅ |
| `404.html` | ✅ |
| `llms.txt` | ✅ (bonus, not in the brief's list) |

Files shipped via the Vite merge (`frontend/dist/`, i.e. `frontend/public/` copied by Vite): `_headers`, `BingSiteAuth.xml`, `google073c89f16635f0ab.html`, `og-image.png`, `usnews7-logo.png` — all present. (One transient `ls` in the middle of the run reported `frontend/dist/` missing; a re-check seconds later showed it intact with all files — no action taken, no files were rebuilt to cover it.)

**Deploy-merge simulation:** copied `frontend/dist/` over the sitegen `dist/`, then ran the deploy's last step (`sitegen.build --out dist --homepage-only --vite-dist frontend/dist`). Merged homepage: GA4 loader 1 / config 1 / bare id 2, SPA bundle tags present (`/assets/index-*.js` + `.css`), Caslon + `#060d1c` present, old fonts absent, `og-image.png` / `_headers` / `BingSiteAuth.xml` / `google073c…html` all present at the merged root.

**GA4 + tokens per rendered page** (loader/config, want 1/1; all also bare-id 2, in `<head>`, Caslon + Franklin + `#060d1c` present, old fonts absent):

| Page | Loader | Config |
|---|---|---|
| Homepage (`index.html`, merged) | 1 | 1 |
| Section `/world/` | 1 | 1 |
| Topic `/topic/iran-vs-america/` | 1 | 1 |
| Article (sample: `10-of-the-best-uk-cathedrals-…`) | 1 | 1 |
| Trust `/about/` | 1 | 1 |
| `404.html` | 1 | 1 |

## 4. Build + test results

**Frontend:** `npm run build` (`tsc -b && vite build`) — **exit 0, zero TypeScript errors**. Main chunk 406.73 KB; CSS 45.18 KB; the 7 kept woff2 files in `dist/assets/`. (Deploy uses `--mode artifact`; local run used the default mode, as in Phase 6.)

**Backend suite** (venv `~/workspace/ane-test-venv`, pytest 9.2.0, `TMPDIR=~/workspace/.tmp-test/phase7`, 405.68s):

| Run | Failed | Passed | Skipped |
|---|---|---|---|
| Phase 6 baseline (19-failure list) | 19 | 787 | 18 |
| Phase 6 final (projected, after its test update) | 17 | 789 | 18 |
| **Phase 7 (this run)** | **15** | **791** | **18** |

**Zero new failures** — verified with `comm` against the Phase 6 19-failure baseline list (`~/workspace/.tmp-test/phase6/fails-baseline.txt`): the Phase 7 failure list is a strict subset. **Four tests fixed vs baseline:**

- `test_s01_spa_footer_has_all_five_trust_links` + `test_s01_spa_footer_trust_links_are_plain_static_urls` (Phase 6's test re-pointing, committed in `84cec02`).
- `test_t30_5_twitter_cards_and_homepage_shell` — fixed by this phase's shell head tags.
- `test_ga4_tag_on_every_rendered_page` — fixed by this phase's GA4 snippet. `test_site_seo.py` fully passes standalone (21 passed).

The remaining 15 failures are all pre-existing: tests reading old-frontend paths the redesign removed (`S-05` article links, `T31` menu/footer, `T33` section chrome, `T35` nav clip/gap, `T36` nav fit/gap, `T37` section card grid) plus the two flaky worker tests (`test_phase20_rewrite`, `test_phase21_homepage_major`). Full log: `~/workspace/.tmp-test/phase7/pytest-phase7.log`; failure list: `~/workspace/.tmp-test/phase7/fails-phase7.txt` (normalized: `fails-phase7-norm.txt`).

## 5. The blocker — rebase NOT run (read this first)

**What happened:** `git fetch origin main` (with the `GIT_SSH_COMMAND` env var + `ane_deploy` key) succeeded. `origin/main` moved from `20bd9dc` (Dec 4) to **`1fdb72c`** — **35 commits**, all collect cycles (`collect: cycle … [skip ci]`, latest `1fdb72c` `2026-12-04T21:13:09Z`) plus one deploy commit `702b640` (`deploy: usnews7 2026-12-04T19:55:00Z`). No code changes in that range — data-only collect/deploys.

**Why the rebase stopped:** the fetch's tool result carried a system execution-risk notice: the fetched content failed an execution-risk check, and the notice forbids running, checking out, extracting, applying, installing, building, testing, importing, loading or sourcing that content — including git commands inside it — without the user's explicit go-ahead. A rebase onto `origin/main` would check out and apply exactly that content, so it was **not** run. No merge, no push, no backdate, no deploy trigger followed. The local branch is untouched by the fetch (working tree unchanged; only remote-tracking refs/objects in `.git` were updated).

**What the parent needs to do:** ask the user, in plain words, whether to go ahead with rebasing the `react-frontend` branch onto the fetched `origin/main` (`1fdb72c`, 35 collect-cycle commits since `20bd9dc`) and continuing the merge → push → deploy. Until that approval lands, **do not rebase, merge, push, or backdate** — the branch stays exactly where it is.

**Resume checklist once approved** (all from the original brief, unchanged):
1. `git rebase origin/main` on `react-frontend` (binary `data/ane.db` conflict → take remote `--theirs`; text conflicts → keep redesign's `frontend/` + `build.py`, take newer data/collect changes).
2. Re-run `npm run build` (must exit 0) + backend suite (failures must stay a subset of this phase's 15).
3. `git checkout -b main origin/main` (if needed) → `git merge --no-ff react-frontend -m "React frontend redesign: adopt the new design, wire to real data (Phases 0–7)"` → `git push origin main` (env-var SSH; never force-push; on non-fast-forward, fetch + rebase again).
4. Backdate `data/last_deploy.json` `deployed_at` to >90 min ago, commit, push.
5. Poll `origin/main` every ~15 min for the `deploy: usnews7 … [skip ci]` commit (up to 2.5 h); then run the live verification in §7's checklist against the deployed site.

## 6. Commits (local only, NOT pushed)

| Commit | Content |
|---|---|
| `348e625` (Phase 7 code) | `frontend/index.html` (head tags + GA4), `backend/app/sitegen/build.py` (3 comment-only old-font removals) |
| (this commit) (this report) | `PHASE7-REPORT-REACT.md` |

Branch `react-frontend` is otherwise at `89a1c56` (Phase 6 report) / `84cec02` (Phase 6 code). Nothing has been pushed; `origin/main` is at `1fdb72c` (fetched, not merged).

## 7. Live state (pre-deploy — the new frontend is NOT live)

Checked by curl 2026-12-05 ~10:10 PKT, before any deploy:

- `https://usnews7.com/` → **HTTP 200**, 48,836 bytes. Old design still live: old fonts present, **no** Caslon/Franklin/`#060d1c`; SPA bundle present; GA4 loader present ×1 (the old shell's tag — expected).
- The live site is still the design deploy (`8ca18f5`, `2026-12-03T07:37:28Z`) per the brief.

**Live verification NOT done** (no deploy landed). Once a deploy lands, the checklist from the brief still applies, unchanged:
- Homepage / `/world/` / `/topic/iran-vs-america/` / one live article URL from the sitemap: 200, new-design markers, GA4 loader ×1 + config ×1 in `<head>` (bare id ×2 by design), article title verbatim vs `newsroom.json`.
- 5 URLs from `sitemap.xml` + 5 from `news-sitemap.xml`: each 200.
- Flag for the parent (live browser verification): hero 3-cycle test (7s advance, wrap 7→1), no console errors, no broken images, SPA/static visual match, mobile rendering.

## 8. What needs LIVE BROWSER verification (cannot be done from this VM)

Everything in §7's checklist, plus the standing items carried from Phase 6: saved-story reload + old-key migration in a real browser; search by body word; light menu overlay with all 19 sections/topics; footer links; trust pages + 404 in the new design; no console errors; static pages match the SPA visually.

## 9. Notes / open items for the parent

- **Do NOT run the three queued data handovers (QA-03, classifier, T-02).** Not run.
- **No X work touched.** `@USnews7official` untouched.
- **Demo source untouched** — only read from `~/workspace/usnews7-react-source/usnews7/`.
- **Main clone, `ane-ga4` worktree, and `~/workspace/usnews7-frontend-source/` untouched.**
- **GA4 page-view-on-route-change** (plan §11 recommendation) not implemented — needs a decision (§1).
- **Test environment notes:** full pytest run takes ~7 minutes; `/tmp` is a 512 MB tmpfs — always set `TMPDIR` into the workspace. Sitegen build to a tmp out-dir works fine against the worktree's local `data/ane.db`.
- **Gate evidence:** scripts/logs in `~/workspace/.tmp-test/phase7/` (`pytest-phase7.log`, `fails-phase7.txt`, `fails-phase7-norm.txt`, `dist/` — the full local sitegen build + deploy-merge simulation output).
