# X auto-poster (@USnews7official)

Every newly published article is shared on X as soon as it is live
on usnews7.com — same title, article link, section/topic hashtags.

## The one thing to know first: there is NO free X API any more

Verified live on the Developer Portal on 2026-12-02, signed in as
@USnews7official: the portal offers only **Pay Per Use**. X's own
docs say the API is now pay-per-usage only — no Free, Basic or Pro
tier for new developers. **Nothing can post until the owner adds a
payment method and buys credits.** Nothing is payable by the agent.

The rate card reported from X's pricing page (docs.x.com, as of
1 Dec 2026, cited by multiple independent sources — the Developer
Console is the final word, prices can change):

| Operation | Price |
| --- | --- |
| Post: Create (no URL) | $0.015 per request |
| **Post: Create (with URL)** | **$0.200 per request** |
| Posts: Read | $0.005 per post returned |

Every tweet this poster makes carries an article link, so **every
post costs $0.20**. Failed requests are not billed (only
successful responses are charged). New pay-per-use accounts were
reported (Oct 2026) to earn a one-time $20 credit after saving a
first payment card and making a first purchase, plus a match of
the first auto-recharge up to $50 — gradual rollout, it may or
may not appear for this account; check the console.

### What it costs

| Posts per day | Posts per month | Cost per month (@ $0.20) |
| --- | --- | --- |
| 10 (default daily cap) | ~300 | ~$60 |
| 50 | ~1,500 | ~$300 |
| 70 | ~2,100 | ~$420 |
| 100 | ~3,000 | ~$600 |
| ~300 (measured Dec 1–2 rate) | ~9,000 | ~$1,800 |

The engine published 365 articles on 2026-12-01 and 257 more by
midday 2026-12-02 — far above the 70–100/day planning figure.
Posting **everything** live costs roughly $420–$600/month at
70–100/day, and ~$1,800/month at the measured rate. There is no
way around that arithmetic on the official API: a link post is
$0.20. The poster therefore posts the freshest articles first
and lets the rest age out (see below) — it never spends more
than the caps allow.

## Current state (2026-12-02)

- X account: **@USnews7official** (name USNews7, bio, usnews7.com,
  United States, true logo). The poster posts ONLY to this
  account. It never touches @Kakkanadu0 or any other account.
- Developer account **"USNews7"** exists for @USnews7official.
  The console auto-created a default app (**App ID 33701293**)
  connected to Pay Per Use.
- **No keys were generated, nothing was paid, no "USNews7 Poster"
  app was created.** With no keys and no payment, the poster
  cannot post yet — it exits cleanly with `no_credentials` and
  the site is unaffected.
- Code: `backend/app/services/x_poster.py` + `scripts/post_to_x.py`
  + `backend/tests/test_x_poster.py` (15 tests, all passing).

## Owner steps (do these on your own device)

1. **Open the Developer Console** at https://developer.x.com and
   sign in as @USnews7official. Open the existing default app
   (**App ID 33701293**). You do not need to create a new app;
   if you prefer a separate app for posting, create one — the
   four keys below then come from that app instead.
2. **Add a payment method and buy credits** (Billing / Pay Per
   Use in the console). This is the step that costs money — buy
   only what you want the poster to spend. Set a spending limit
   in the console too if it offers one.
3. **Set the app's permissions.** In the app: User authentication
   settings → OAuth 1.0a → **Read and write** permissions.
   Save. (Generate the tokens in step 4 AFTER this, or
   regenerate them — tokens minted before the permission change
   stay read-only and posting fails with 403.)
4. **Generate the four keys** in the app (Keys and tokens):
   API Key + API Key Secret, then Access Token + Access Token
   Secret for @USnews7official (OAuth 1.0a user context).
5. **Add them as GitHub repo secrets** (repo → Settings →
   Secrets and variables → Actions → New repository secret),
   exactly these names:
   - `X_API_KEY`
   - `X_API_SECRET`
   - `X_ACCESS_TOKEN`
   - `X_ACCESS_TOKEN_SECRET`
6. **Set the spend guards (optional).** Defaults are
   deliberately low — 300 posts/month, 10/day (about $60/month
   maximum at $0.20/post). To post more, set repo variables
   (Settings → Secrets and variables → Actions → Variables) or
   edit the workflow env:
   - `X_MONTHLY_POST_CAP` (e.g. `2100` for ~70/day)
   - `X_DAILY_POST_CAP` (e.g. `70`)
   - `X_FRESHNESS_HOURS` (default `48`)
   Setting a cap to `0` disables posting entirely.
7. **Wait for the next deploy.** The poster runs automatically
   after each successful deploy and posts the freshest unposted
   articles up to the caps. Check the Deploy workflow logs and
   `data/x_posts.json` (the posted record, committed back by the
   workflow).

**Never paste the four keys in chat, in a file, or in an issue.**
They live only as GitHub secrets (the runner) or shell exports
(local runs). The poster never prints them.

## How it works

- **Hook:** a step in `.github/workflows/deploy.yml` runs
  `scripts/post_to_x.py` right after a successful Cloudflare
  Pages deploy (only when the site actually changed). Articles
  are therefore always linked after they are live. The step has
  `continue-on-error: true`: a posting failure never fails the
  deploy.
- **Candidates:** published articles with a live URL
  (`published_url` set), newest go-live first. Section and
  war/conflict topics come from the same classifier the site
  generator uses. Newest-first is deliberate: with the caps
  covering only a fraction of output, oldest-first would leave
  the X feed trailing the site by days.
- **Tweet format:** the article's SAME title verbatim, blank
  line, `https://usnews7.com/article/<slug>/`, blank line, up to
  4 hashtags: `#USNews7` + section tag (`#Politics`, `#US`,
  `#AI`, …) + up to two topic tags (`#IranVsAmerica`,
  `#IsraelVsGaza`, …). X counts the link as 23 characters
  (t.co). If title + link + hashtags exceed 280 characters,
  hashtags are dropped least-relevant-first. The title is never
  truncated or rewritten — if it still does not fit with only
  `#USNews7`, the article is skipped and the reason is logged.
- **Dedup:** `data/x_posts.json` records every posted slug
  (article id, tweet id, posted time, tweet text) and every
  skipped slug (reason, time). An article is posted exactly
  once, even across restarts and re-deploys. The file is
  committed back by the deploy workflow.
- **Freshness:** only articles published in the last 48 hours
  are eligible. Older unposted articles are marked `stale` and
  never posted late.
- **Spend guards (hard):** monthly cap (default 300) and daily
  cap (default 10), tracked in the store from the posted
  timestamps. When a cap is reached the run stops cleanly with
  `cap_reached` and the rest stay queued. The summary prints an
  estimated spend (`posted x $0.20`) so the running cost is
  visible in the logs.
- **Rate safety:** one post per 2 seconds; at most 50 posts per
  15-minute window; on HTTP 429 the run stops at once (the
  `Retry-After` value is logged, never hammered); on 401/403 it
  stops at once (bad keys, or credits exhausted on X's side).
  A failed post is never retried inside the run — a retry could
  duplicate the tweet. The article stays unposted for the next
  run.
- **No credentials, no problem:** with no keys the poster exits
  with `no_credentials`, posts nothing, and never breaks the
  build or deploy. `--dry-run` needs no keys at all.

## Testing

```bash
# Preview the 5 newest articles as exact tweet texts (no keys,
# no posting, no store writes):
python3 scripts/post_to_x.py --db data/ane.db --dry-run --limit 5

# Post for real (needs the four X_* env vars):
X_API_KEY=... X_API_SECRET=... X_ACCESS_TOKEN=... \
X_ACCESS_TOKEN_SECRET=... \
  python3 scripts/post_to_x.py --db data/ane.db --limit 10

# Unit tests (no network, no credentials):
python -m pytest backend/tests/test_x_poster.py -v
```

## Files

| File | What it is |
| --- | --- |
| `backend/app/services/x_poster.py` | The poster: OAuth 1.0a signing (stdlib + `requests`, no new dependency), tweet composition, dedup store, caps, the run |
| `scripts/post_to_x.py` | Thin CLI (`--db`, `--store`, `--dry-run`, `--limit N`, `--site-url`) |
| `backend/tests/test_x_poster.py` | 15 unit tests (composition, signing, store, end-to-end run, caps) |
| `data/x_posts.json` | The posted/skipped record (created on the first live run; committed by deploy.yml) |
| `.github/workflows/deploy.yml` | Poster step after a successful deploy + `x_posts.json` in the commit-back |
