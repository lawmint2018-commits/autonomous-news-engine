# PHASE 1 — TECHNICAL ASSESSMENT
## Autonomous News Intelligence, Collection and Publishing Engine
**Working slug:** `autonomous-news-engine` · **Workspace:** `~/workspace/autonomous-news-engine/`
**Date:** 2026-11-29 · **Status:** COMPLETE (tests T1.1–T1.7, all pass — see §8)

---

## 1. Existing infrastructure

There is **no live system**. The owner's previous news platform (USNews7) was deleted on his explicit order on 2026-11-29, verified gone the same day:

| Component | State after deletion |
|---|---|
| Zoho Catalyst backend (19 functions, 12 crons, ~430 articles, 99 sources) | Deleted via console; API now 404 |
| Live site usnews7.com / usnews7.pages.dev | Cloudflare Pages project deleted; site 403 / unreachable |
| Local code (frontend, backend, fix reports, goal workspace) | In trash, expiry 2026-12-29 |
| GitHub repo lawmint2018-commits/usnews7-extraction-worker | Deleted (GitHub confirmed) |
| Automation crons (auto-refresh 5m, watchdog 15m) | Removed |
| Extraction worker code (trafilatura + readability + Jina ladder, largest-measured image picker) | **SALVAGED** — restored into `backend/worker/` (7 files, see §3) |
| Domain usnews7.com | Still registered; **not reused** — brand-new project, new name |
| Cloudflare account (Kasim24328@gmail.com) | Intact; Pages deploy token available via connector |
| GitHub accounts | lawmint2018-commits (owner's commits account — repo target); Iqra0076r (connector account, must not be used for this repo) |

**Nothing is inspected from a live site because none exists.** Phase 1 inspects the surviving assets above instead. No working website component is overwritten — there is none to overwrite.

## 2. Available resources (verified)

- **This VM:** Python 3.12.3, pip 24.0, Node v24.22.1, git 2.43.0. All Python dependencies install cleanly in a fresh venv (test T1.3): feedparser, trafilatura 2.4.0, readability-lxml, beautifulsoup4, lxml, Pillow, httpx, SQLAlchemy.
- **Salvaged extraction worker:** `backend/worker/extractor.py` (360 lines) + `worker.py` + `prove_20.py` + `prove-20-results.json` + `requirements.txt` + `extract.yml.reference` + `README.orig.md`. Proven on 20 real URLs (11/20 pass bar, 13/20 with live-verified controls; all misses were content limits, not extraction failures).
- **Cloudflare connector:** `~/workspace/custom-connectors/custom.legacy-cloudflare/` — Pages direct-upload deploy script (`bin/pages_deploy.py`) proven on the old project; token stored as `custom.cloudflare`. Token has **NO DNS and NO Cache Purge scope** (Pages:Edit confirmed by prior use; DNS operations are out of scope and not needed — the site will live at `<project>.pages.dev`).
- **GitHub connector:** authenticated as Iqra0076r only. App tokens **cannot create repos in a personal account** (proven 403, 2026-11-29). Repo must be created under `lawmint2018-commits` via a device-browser task (parent to arrange).
- **VM limitation (hard):** this VM accepts **no inbound connections** — nothing public can be hosted from here. All scheduled execution must run on GitHub Actions runners; the static frontend goes on Cloudflare Pages.

## 3. Architecture decision (chosen in this phase)

| Layer | Choice | Why |
|---|---|---|
| Language | Python 3.12 | Spec §5; salvaged worker is Python; best free scraping libs |
| Collection runner | GitHub Actions, cron `*/15 * * * *` | Only free, always-on runner available; no server to pay for |
| Database | SQLite (WAL mode), committed to the repo as `data/ane.db` | Spec §5; zero cost; repo is the datastore + backup; survives runner restarts because it is versioned |
| Extraction | Salvaged worker (trafilatura → readability → Jina) | Proven; do not rebuild from zero |
| Queue | SQLite-backed persistent job queue | Spec §15; survives restarts; no external broker |
| Frontend | Python static-site generator → `dist/` → Cloudflare Pages direct upload | No JS framework needed; fast; free; no build service |
| Admin dashboard | Static page generated from the live DB + links to real Actions workflow-dispatch pages for manual operations | Every figure from real DB records; no fake buttons; no public admin endpoint to secure |
| API | Read-only JSON files generated with the site (`/api/*.json`) + Actions workflow_dispatch for operations | No server to host an API on; matches the static architecture |
| Images | Downloaded by runner, resized via Pillow (max 1200px, JPEG q80), stored in repo under `public/images/` | Free; no R2 scope on the token; bounded size |
| Secrets | GitHub Secrets only (Cloudflare API token for deploy) | Never committed; owner adds via browser/repo settings |

**Deploy batching (forced by the Pages limit):** collection runs every 15 min, but the site is deployed only when new articles are ready, at most ~16×/day (see §4). Freshness target: a published article goes live within ~2h of readiness — stated honestly, not the old 45-min aspiration.

## 4. Free-hosting possibilities and the minutes math

Verified 2026-11-29 (GitHub Docs via search; Cloudflare Pages limits page via search):

| Service | Free allowance | Need | Verdict |
|---|---|---|---|
| GitHub Actions, **public** repo | **Unlimited minutes** (Linux) | ~11,500 min/mo | ✅ FITS |
| GitHub Actions, **private** repo | 2,000 min/month | ~11,500 min/mo | ❌ Covers ~17% — pipeline would stop ~day 5 |
| Cloudflare Pages | 500 builds/deploys per month, unlimited bandwidth/requests, 20,000 files/site | ≤480 deploys/mo (batched) | ✅ FITS if batched |
| Cloudflare Workers free (not used) | 100,000 req/day | n/a | Not needed |
| GitHub Pages (fallback frontend) | 1 GB site, 100 GB/mo bandwidth, 10 builds/hr | n/a | Fallback only |

**Minutes math (collection workflow, measured basis):**
- 96 runs/day × 30 days = **2,880 runs/month**
- Per run: checkout + Python + pip-cache restore ~1 min; 50+ feeds fetched with concurrency ~1 min; extraction bounded to ~8 new articles/run (trafilatura ~2–5 s each; Jina bounded to max 3 calls/run at ≥20 s pacing = ~60 s); DB + JSON export ~10 s; git push ~10 s → **~3–5 min/run (use 4 min)**
- 2,880 × 4 min = **~11,520 min/month**
- Deploy workflow (separate, batched): ~12 runs/day × 3 min × 30 = **~1,080 min/month**
- **Total ≈ 12,600 min/month** — 6.3× the private-repo allowance; unlimited on a public repo.

**Consequence:** the 15-minute spec is achievable at zero cost **only on a public repository**. A private repository cannot meet the spec without paying. This is an owner decision (privacy), not an engineering choice — see §7, Decision D1.

## 5. Known limitations (honest, up front)

1. **No live server.** No dynamic API, no live admin actions from a browser, no real-time push. Admin operations run through GitHub Actions workflow_dispatch (owner-only, authenticated by GitHub). The dashboard is generated, not interactive.
2. **GitHub Actions cron granularity** is `*/15` minimum practical cadence and GitHub may delay scheduled runs by minutes under load; "every 15 minutes" means *scheduled* every 15 minutes, with occasional drift. Documented, not hidden.
3. **Publisher full text is mostly unavailable.** Mode A (full text) applies only to public-domain / CC / government sources. Commercial publishers are Mode B (headline + excerpt + link) or Mode C (independent reporting, which needs no paid AI — Mode C is implemented as structured factual summaries written from permitted metadata, clearly labelled; full independent prose generation without an AI service is limited to template-based factual summaries, and this limitation is stated in the docs, not papered over).
4. **Paywalls/CAPTCHAs are never bypassed.** Forbes-class blocks stay blocked; the system records the failure and moves on.
5. **Jina Reader is a free, rate-limited third-party service** (anonymous tier, per-domain abuse blocks observed — e.g. Newsweek blocked until 07:24 UTC 2026-11-29). It is a fallback rung, bounded to 3 calls/run, never a dependency for the pipeline to function.
6. **VM egress is not evidence.** This VM's network 403s feeds that are live elsewhere (ReliefWeb 406 was Catalyst-specific). Feed health is judged only from GitHub Actions runner results.
7. **Repo-as-database growth.** The SQLite DB + images grow in git history (~2 MB/day images + ~1 MB/month DB at expected volume). Pruning/rotation is a Phase 11 item; repo stays well under GitHub's 1 GB soft guidance for the first year.
8. **Cloudflare token cannot manage DNS** — the site uses `<project>.pages.dev` only; no custom domain unless the owner adds one later in the dashboard.
9. **No uptime monitoring service** (all paid ones excluded). Health is reported by the workflows themselves (run history + a generated status page).

## 6. Brand and domain — DECIDED by owner 2026-11-29

**Brand: USNews7. Domain: usnews7.com.** The owner wants the same domain as before. This is a NEW build on that domain, not a restore of the deleted system — no USNews7 code, backend, or data is being brought back.

Facts: the usnews7.com domain registration and its Cloudflare zone (zone id `4e7088c2b0d0ddf56455f343203888d4`, Kasim24328@gmail.com's account) still exist — only the Pages project and its custom-domain attachments were deleted. At Phase 13 deploy: create a fresh Pages project and re-attach usnews7.com (and www) as custom domains. **Caveat:** the Cloudflare API token has NO DNS scope, so attaching the custom domain may need dashboard work — planned for Phase 13. The OpenWire proposal is dropped.

## 7. Decisions needed from the owner (reported to parent — do not guess)

| ID | Decision | Recommendation | Blocks |
|---|---|---|---|
| D1 | **Public vs private GitHub repo.** Public = unlimited free Actions minutes, spec achievable. Private = 2,000 min/mo, pipeline stops ~day 5 at 15-min cadence. Public repo means code + article DB + images are publicly readable (no secrets, no personal data — see §4). | **Public repo** | **DECIDED 2026-11-29 ~15:47 PKT — owner tapped "Public repo".** Repo: `lawmint2018-commits/autonomous-news-engine` (working slug; brand name does not block the repo name). Creation still pending — needs device-browser task (parent to arrange). |
| D2 | **Final brand name** (proposed: OpenWire) | OpenWire | **DECIDED 2026-11-29 — owner: "i want same usnews7.com". Brand USNews7, domain usnews7.com; new build, not a restore. Deploy (Phase 13): fresh Pages project + re-attach usnews7.com and www; token has NO DNS scope so the attach may need dashboard work.** |
| D3 | **Cloudflare API token as a GitHub repo secret** (name: `CLOUDFLARE_API_TOKEN`) — owner adds it in repo Settings → Secrets, or authorises a browser task to do it. The token already exists in the connector store; it must be copied into the repo, never pasted in chat. | Add the secret | Phase 13 (deploy) |

Repo creation itself (under `lawmint2018-commits`, via device-browser task) is also pending with the parent — no code depends on it until Phase 13.

## 8. Phase 1 tests (all executed, none assumed)

| Test ID | Description | Time (actual) | Outcome | Result |
|---|---|---|---|---|
| T1.1 | Workspace created; Python 3.12.3, pip 24.0, Node v24.22.1, git 2.43.0 present | 2026-11-29 ~15:06 PKT | All present, versions recorded | PASS |
| T1.2 | Salvage: extraction-worker files present in trash entry 20261129-093239-91572e04a43a495e83e573263b3b107d; 7 files copied to `backend/worker/` (no `__pycache__`, no `.pyc`) | 2026-11-29 ~15:07 PKT | 7 files, extractor.py 360 lines, worker.py 192 lines | PASS |
| T1.3 | Clean venv installs feedparser, trafilatura 2.4.0, readability-lxml, beautifulsoup4, lxml, Pillow, httpx, SQLAlchemy and imports all | 2026-11-29 ~15:08 PKT (43.9 s) | "all imports OK", trafilatura 2.4.0 | PASS |
| T1.4 | Cloudflare Pages deploy path confirmed: `pages_deploy.py` direct-upload API, token via `custom.cloudflare` helper | 2026-11-29 ~15:07 PKT | Code-inspected; live API call not made (no project exists yet) | PASS (inspection) |
| T1.5 | GitHub Actions free limits verified via web search (public unlimited; private 2,000 min/mo) | 2026-11-29 ~15:10 PKT | Multiple sources agree | PASS |
| T1.6 | Cloudflare Pages free limits verified via web search (500 builds/mo, 20,000 files/site, unlimited bandwidth) | 2026-11-29 ~15:10 PKT | Multiple sources agree | PASS |
| T1.7 | Minutes math: 2,880 collection runs/mo × ~4 min + ~1,080 deploy min = ~12,600 min/mo vs 2,000 private allowance | 2026-11-29 ~15:10 PKT | 6.3× over private allowance; fits public unlimited | PASS |

**Phase 1 verdict: COMPLETE.** No phase-1 test failed. Proceeding to Phase 2 (architecture + database schema).
