# USNews7 extraction worker

External extraction worker for [USNews7](https://usnews7.com). It runs on
GitHub Actions (free tier) every 15 minutes, pulls candidate rows from the
Catalyst `extractionIngest` endpoint, extracts the full article text and
the best original HD image from each canonical page, and posts the result
back to Catalyst — where editorial QC still decides what publishes.

**$0 budget: no paid service, no payment details, no signup requiring
payment.**

## How it extracts

Rung order (proven by the Test 1 20-URL ladder, 2026-11-29):

1. **trafilatura 2.4.0** — clean article text + page HTML.
2. **Mozilla Readability** (`readability-lxml`) on the same HTML — fallback
   when trafilatura returns < 200 words. No extra fetch.
3. **Jina Reader** (`https://r.jina.ai/<url>`) — text rung only, neutral
   User-Agent `curl/8.5.0`, ≥ 20 s pacing between calls, 90 s backoff on
   429. Jina's raw word counts include boilerplate and are **never** used
   for the 200-word gate: Jina markdown is cleaned first and only the
   cleaned text is counted and stored.

No browser, no Playwright/Crawl4AI browser mode, no managed lane
(Firecrawl/Bright Data). Forbes-class blocks stay link-outs.

## Images

Largest **measured** variant across JSON-LD image, `og:image`,
`twitter:image`, `srcset` (incl. `data-srcset` / lazy attrs) and the feed
`media:content` image. True pixels are measured with PIL after download;
claimed dimensions are never trusted. HD bar: ≥ 1,130 px wide. Never
upscaled. Logos/seals/avatars rejected.

## Lawfulness — hard rule

The worker enriches **only public-domain / government / CC sources**.
For publisher/commercial outlets (BBC, Guardian, NYT, Al Jazeera, SCMP,
Forbes, Time, Newsweek, NPR, WaPo, etc.) it must **not** return full
article bodies for republication — those rows stay link-outs. This is
enforced both here (client-side `source_type` check) and server-side in
`extractionIngest` (rejects any publisher/commercial row). The worker
identifies itself honestly (`USNews7-extraction-worker/1.0 (usnews7.com)`),
respects `robots.txt`, obeys rate limits, and never solves a CAPTCHA.

## Setup

Repository secrets / variables (repo → Settings → Secrets and variables →
Actions):

| Name | Kind | Value |
|---|---|---|
| `EXTRACTION_WORKER_SECRET` | Secret | Random 32+ char shared secret — **must match** the `EXTRACTION_WORKER_SECRET` env var set on the Catalyst `extractionIngest` function (console: Functions → extractionIngest → Configuration → Environment variables). Generate with `openssl rand -base64 32`. Never commit it. |
| `INGEST_BASE_URL` | Variable | `https://usnews7-948822962.development.catalystserverless.com/server/extractionIngest` |

Catalyst console steps (the CLI cannot create gateway routes or set
function env vars):

1. **Env var:** Catalyst console → project USNews7 → Functions →
   `extractionIngest` → Configuration → Environment variables → add
   `EXTRACTION_WORKER_SECRET` = the same secret as the GitHub secret above.
2. **Gateway route:** API Gateway → add route: name `extractionIngest`,
   method `ANY`, path `/server/extractionIngest/{path1:(.*)}`,
   Authentication: **No Authentication** (auth is the shared-secret
   header, not a gateway key). Do not touch the `adminArticles` route.

Until both exist, runs fail closed: `list` returns an error and nothing
is ingested. That is the expected state, not a bug.

## Local proof

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
python scripts/prove_20.py   # 20-URL set, same counting as Test 1
python worker/worker.py extract --url <article-url>
```

## Files

- `worker/extractor.py` — trafilatura / Readability / Jina rungs + image picker
- `worker/worker.py` — list → extract → ingest runner, lawfulness + robots
- `.github/workflows/extract.yml` — 15-minute cron
- `scripts/prove_20.py` — local 20-URL proof (Test 1 URL set)
