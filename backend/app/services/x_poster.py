"""X (Twitter) auto-poster for USNews7 (Phase 39, 2026-12-02).

Posts every newly published article to the official account
``@USnews7official`` with the article's own title, its live link
and section/topic hashtags — one tweet per article, exactly once.

How it fits the pipeline
-------------------------
Collection (``collect.yml``) publishes articles and writes
``data/newsroom.json``; the Deploy workflow (``deploy.yml``) then
rebuilds ``dist/`` and uploads it to Cloudflare Pages. The poster
runs as a step in ``deploy.yml`` AFTER a successful deploy, so
every tweet links to a page that is already live on usnews7.com.
It can also run standalone (``scripts/post_to_x.py``) for manual
or local runs.

The poster lists published articles from the database in reverse
publish order (newest go-live first), derives each article's
section and war/conflict topics with the same classifier the site
generator uses (``backend.app.services.classifier.classify``), and
posts the ones it has never posted — freshest first, so each
deploy's newly live articles go out while they are still news
instead of waiting behind a queue that the spend guards can never
clear (see the cost math below). Posted and skipped articles are
recorded in ``data/x_posts.json`` (committed back by the deploy
workflow), so an article is posted exactly once even across
restarts, re-runs and re-deploys.

Pay-per-use reality — there is NO free tier any more (verified
live on the developer portal 2026-12-02, signed in as
@USnews7official: the portal offers only "Pay Per Use"; X's own
docs say the API is now pay-per-usage only). Every post costs
money, and every post this poster makes carries a link, which is
the expensive kind: the rate card reported from X's pricing page
(docs.x.com, as of 1 Dec 2026, cited by multiple independent
sources — the console is the final word) charges **$0.20 per post
that contains a URL** ($0.015 without one). The engine publishes
far more than any small budget covers — 365 articles went live on
2026-12-01 and 257 more by midday 2026-12-02 — so posting
everything costs real money:

* 70 articles/day x $0.20 = **$14/day, ~$420/month**
* 100 articles/day x $0.20 = **$20/day, ~$600/month**
* at the measured Dec 1-2 rate (~300/day) = **~$60/day**

Nothing is payable by the agent: the owner must add a payment
method and buy credits in the Developer Console before any key
can post. The poster therefore:

* stops cleanly at the monthly cap (and at a daily pacing cap),
  queues the rest for the next run, and never loses the queue —
  unposted articles simply stay candidates until they age out;
* only considers articles published in the last 48 hours
  (``X_FRESHNESS_HOURS``): a story older than that is stale news
  and is marked skipped, never posted late;
* never exceeds the caps: the count is tracked in the store, and
  a 403/429 from X stops the run immediately.

The caps are SPEND GUARDS, not an allowance: the defaults are
deliberately conservative (300/month, 10/day — about $60/month
maximum at $0.20/post) so a small credit purchase cannot be
burned in days. The owner raises them with ``X_MONTHLY_POST_CAP``
/ ``X_DAILY_POST_CAP`` to match the credits he buys; setting a
cap to 0 disables posting entirely. See ``docs/x-poster.md`` for
the cost table and the owner steps.

Tweet format (owner order)
---------------------------
The article's SAME title verbatim, then the article link, then
up to 4 hashtags: ``#USNews7`` + the section tag + up to two
topic tags. X counts every link as 23 characters (t.co), so the
length check counts the link as 23. If title + link + hashtags
exceed 280 characters, hashtags are dropped least-relevant-first
(topic tags, then the section tag). The title is never truncated
or rewritten: if it still does not fit with only ``#USNews7``,
the article is skipped and the reason is logged.

Authentication
--------------
Official X API v2 ``POST /2/tweets`` with OAuth 1.0a user
context. The signing is implemented here with the standard
library only (``hmac``/``hashlib``/``base64``) plus ``requests``
(already a runtime dependency) — no new dependency, and
``requests`` honours the proxy/CA environment where
``httplib2``/``googleapiclient`` do not. ``requests-oauthlib`` is
deliberately NOT used: it is not installed and not in
``backend/requirements.txt``.

Credentials come ONLY from the environment (in the Deploy
workflow they are GitHub repo secrets; locally they are shell
exports — see ``docs/x-poster.md``):

* ``X_API_KEY`` / ``X_API_SECRET`` — the app's consumer key/secret
* ``X_ACCESS_TOKEN`` / ``X_ACCESS_TOKEN_SECRET`` — the user
  access token/secret for @USnews7official (OAuth 1.0a, read+write)

Keys are never written to logs, to the store, or to any file.
When the keys are absent the poster exits cleanly with status
``no_credentials`` and never breaks the build or the deploy.

Rate safety
-----------
* At most one post per 2 seconds (``POST_SLEEP_SECONDS``).
* At most 50 posts per 15-minute window (a conservative guard,
  far under the 200-per-15-minutes per-user limit reported for
  ``POST /2/tweets``); the run stops when the window budget is
  spent.
* On HTTP 429 the run stops at once (the ``Retry-After`` /
  ``x-rate-limit-reset`` value is logged, never hammered).
* On HTTP 401/403 the run stops at once (bad credentials, or
  the monthly cap reached on X's side) and reports it plainly.
* A failed post is never silently retried inside the run: a
  retry could duplicate the tweet. The article stays unposted
  and is retried by the next run.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from backend.app.config import load_settings
from backend.app.database import get_engine, get_session
from backend.app.models import Article, ArticleMetadata, Source
from backend.app.services.classifier import classify
from backend.app.services.major import is_major

#: X API v2 tweet-creation endpoint (user context).
API_URL = "https://api.x.com/2/tweets"

#: X's 280-character tweet limit.
MAX_TWEET_CHARS = 280

#: X wraps every link in t.co and counts it as 23 characters,
#: whatever the real URL length is.
TCO_LINK_CHARS = 23

#: Hard spend guard: maximum posts per calendar month.
#: Default 300 (~10/day) — deliberately conservative: at the
#: reported $0.20 per link post that is about $60/month maximum,
#: so a small credit purchase cannot be burned in days. The owner
#: raises it with X_MONTHLY_POST_CAP to match the credits he buys;
#: 0 disables posting entirely. This is a SPEND GUARD, not an
#: allowance — there is no free tier any more (see module docstring).
MONTHLY_POST_CAP_DEFAULT = 300

#: Pacing guard: maximum posts per UTC day. Default 10 (about
#: $2/day at $0.20/link post). Override with X_DAILY_POST_CAP;
#: 0 disables posting entirely.
DAILY_POST_CAP_DEFAULT = 10

#: Conservative per-window guard for POST /2/tweets (the general
#: per-user rate limit reported for the endpoint is 200 requests
#: per 15 minutes; the poster stays far under it).
WINDOW_POST_CAP = 50
WINDOW_SECONDS = 15 * 60

#: Reported Dec 2026 rate-card price for a post containing a URL
#: (docs.x.com, as of 1 Dec 2026, cited by multiple independent
#: sources — the Developer Console is the final word). Used ONLY
#: for the estimated-spend fields in the run summary; the poster
#: never charges anything itself.
COST_PER_LINK_POST_USD = 0.20

#: Seconds between posts: polite pacing, far under any window cap.
POST_SLEEP_SECONDS = 2.0

#: An article older than this is stale news: it is marked skipped
#: and never posted late. Override with X_FRESHNESS_HOURS.
FRESHNESS_HOURS_DEFAULT = 48

#: Maximum hashtags per tweet (owner order: 3-4).
MAX_HASHTAGS = 4

#: Default store path, next to the database (committed by the
#: deploy workflow, like data/last_cycle.json).
DEFAULT_STORE_NAME = "x_posts.json"

#: Section -> hashtag (the site's own section ids).
SECTION_HASHTAGS = {
    "world": "World",
    "us": "US",
    "politics": "Politics",
    "business": "Business",
    "tech": "Tech",
    "ai": "AI",
    "science": "Science",
    "health": "Health",
    "sports": "Sports",
    "culture": "Culture",
    "opinion": "Opinion",
}


class XPosterError(Exception):
    """Base error for poster failures (never carries a credential)."""


class XAuthError(XPosterError):
    """HTTP 401/403: bad credentials, or the cap reached on X's side."""


class XRateLimitedError(XPosterError):
    """HTTP 429: the window cap was hit. ``retry_after`` may be set."""

    def __init__(self, message: str, retry_after: int | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class XApiError(XPosterError):
    """Any other non-2xx response from the X API."""


# ---------------------------------------------------------------------------
# Credentials (environment only, never logged, never stored)
# ---------------------------------------------------------------------------

def load_credentials(env: dict | None = None) -> dict | None:
    """Read the four X keys from the environment.

    Returns ``None`` when any key is missing or blank — the caller
    then exits cleanly with status ``no_credentials``. The returned
    dict holds the values; callers must never print or log it.
    """
    env = os.environ if env is None else env
    creds = {
        "api_key": (env.get("X_API_KEY") or "").strip(),
        "api_secret": (env.get("X_API_SECRET") or "").strip(),
        "access_token": (env.get("X_ACCESS_TOKEN") or "").strip(),
        "access_token_secret": (
            env.get("X_ACCESS_TOKEN_SECRET") or "").strip(),
    }
    if not all(creds.values()):
        return None
    return creds


def _int_env(env: dict, name: str, default: int) -> int:
    try:
        return int((env.get(name) or "").strip() or default)
    except (TypeError, ValueError):
        return default


def load_limits(env: dict | None = None) -> dict:
    """Monthly / daily caps and the freshness window from the env."""
    env = os.environ if env is None else env
    return {
        "monthly_cap": _int_env(env, "X_MONTHLY_POST_CAP",
                                MONTHLY_POST_CAP_DEFAULT),
        "daily_cap": _int_env(env, "X_DAILY_POST_CAP",
                              DAILY_POST_CAP_DEFAULT),
        "freshness_hours": _int_env(env, "X_FRESHNESS_HOURS",
                                    FRESHNESS_HOURS_DEFAULT),
    }


# ---------------------------------------------------------------------------
# OAuth 1.0a signing (stdlib only, no requests-oauthlib)
# ---------------------------------------------------------------------------

def _oauth1_header(method: str, url: str, consumer_key: str,
                   consumer_secret: str, token: str,
                   token_secret: str) -> str:
    """Build the OAuth 1.0a ``Authorization`` header for a request.

    The POST body is JSON, so it is NOT part of the signature base
    string (only the OAuth parameters and any query parameters are
    signed, per RFC 5849 / X's docs).
    """
    params = {
        "oauth_consumer_key": consumer_key,
        "oauth_nonce": secrets.token_hex(16),
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": str(int(time.time())),
        "oauth_token": token,
        "oauth_version": "1.0",
    }
    encoded = sorted(
        (urllib.parse.quote(k, safe=""),
         urllib.parse.quote(v, safe=""))
        for k, v in params.items())
    param_string = "&".join(f"{k}={v}" for k, v in encoded)
    base = "&".join([
        method.upper(),
        urllib.parse.quote(url, safe=""),
        urllib.parse.quote(param_string, safe=""),
    ])
    signing_key = "&".join([
        urllib.parse.quote(consumer_secret, safe=""),
        urllib.parse.quote(token_secret, safe=""),
    ])
    digest = hmac.new(signing_key.encode("utf-8"),
                      base.encode("utf-8"),
                      hashlib.sha1).digest()
    params["oauth_signature"] = base64.b64encode(digest).decode("ascii")
    header_params = ", ".join(
        f'{urllib.parse.quote(k, safe="")}="{urllib.parse.quote(v, safe="")}"'
        for k, v in sorted(params.items()))
    return f"OAuth {header_params}"


def post_tweet(text: str, creds: dict, timeout: float = 30.0) -> str:
    """Post one tweet. Returns the tweet id on success.

    Raises :class:`XRateLimitedError` on 429, :class:`XAuthError`
    on 401/403, :class:`XApiError` on any other failure. Never
    retries: a retry could duplicate the tweet.
    """
    header = _oauth1_header(
        "POST", API_URL, creds["api_key"], creds["api_secret"],
        creds["access_token"], creds["access_token_secret"])
    try:
        resp = requests.post(
            API_URL, json={"text": text},
            headers={"Authorization": header,
                     "Content-Type": "application/json"},
            timeout=timeout)
    except requests.RequestException as exc:
        raise XApiError(f"network error posting tweet: {exc!r}") from exc
    if resp.status_code == 201:
        try:
            return str(resp.json()["data"]["id"])
        except (ValueError, KeyError, TypeError) as exc:
            raise XApiError("201 response had no tweet id") from exc
    if resp.status_code == 429:
        retry_after = resp.headers.get("Retry-After")
        try:
            retry_after_s = int(retry_after) if retry_after else None
        except ValueError:
            retry_after_s = None
        raise XRateLimitedError(
            "X rate limit hit (HTTP 429)", retry_after=retry_after_s)
    if resp.status_code in (401, 403):
        detail = _error_detail(resp)
        raise XAuthError(
            f"X rejected the request (HTTP {resp.status_code})"
            + (f": {detail}" if detail else ""))
    raise XApiError(
        f"X API error (HTTP {resp.status_code})"
        + (_error_detail(resp) or ""))


def _error_detail(resp: requests.Response) -> str:
    """Short error text from an X error payload (no credentials)."""
    try:
        errors = resp.json().get("errors") or []
        return "; ".join(str(e.get("detail") or e.get("message") or e)
                         for e in errors[:2])[:200]
    except (ValueError, AttributeError):
        return (resp.text or "")[:200]


# ---------------------------------------------------------------------------
# Tweet composition (owner order: same title, link, hashtags)
# ---------------------------------------------------------------------------

def hashtag_for_section(section: str) -> str:
    """``world`` -> ``World``, ``us`` -> ``US``, ``ai`` -> ``AI``."""
    return SECTION_HASHTAGS.get((section or "").strip().lower(),
                                "World")


def hashtag_for_topic(topic: str) -> str:
    """``iran-vs-america`` -> ``IranVsAmerica`` (hashtag-safe)."""
    parts = [p for p in (topic or "").replace("_", "-").split("-") if p]
    tag = "".join(p[:1].upper() + p[1:] for p in parts)
    tag = "".join(ch for ch in tag if ch.isalnum())
    return tag or "News"


def build_hashtags(section: str, topics: list[str]) -> list[str]:
    """Hashtags in keep order: brand, section, then topic tags.

    At most ``MAX_HASHTAGS`` (4). Dropping starts from the end, so
    the brand and section tags are the last to go.
    """
    tags = ["USNews7", hashtag_for_section(section)]
    for topic in topics or []:
        tag = hashtag_for_topic(topic)
        if tag not in tags:
            tags.append(tag)
    return tags[:MAX_HASHTAGS]


def article_url(site_url: str, slug: str) -> str:
    """``https://usnews7.com/article/<slug>/``."""
    return f"{site_url.rstrip('/')}/article/{slug}/"


def _tweet_length(title: str, tags: list[str]) -> int:
    """Effective tweet length with the link counted as 23 (t.co)."""
    tags_text = " ".join(f"#{t}" for t in tags)
    return len(title) + 2 + TCO_LINK_CHARS + 2 + len(tags_text)


def compose_tweet(title: str, slug: str, section: str,
                  topics: list[str], site_url: str,
                  ) -> tuple[str | None, str | None]:
    """Build the tweet text for one article.

    Returns ``(text, None)`` on success, or ``(None, reason)``
    when the article cannot be tweeted. The title is used verbatim
    (leading/trailing whitespace stripped only) and is never
    truncated or rewritten: when it does not fit even with just
    ``#USNews7``, the article is skipped.
    """
    title = (title or "").strip()
    if not title:
        return None, "empty_title"
    if not slug:
        return None, "missing_slug"
    tags = build_hashtags(section, topics)
    while len(tags) > 1 and _tweet_length(title, tags) > MAX_TWEET_CHARS:
        tags.pop()
    if _tweet_length(title, tags) > MAX_TWEET_CHARS:
        return None, "title_too_long"
    text = (f"{title}\n\n{article_url(site_url, slug)}\n\n"
            + " ".join(f"#{t}" for t in tags))
    return text, None


# ---------------------------------------------------------------------------
# Dedup store: data/x_posts.json (committed by the deploy workflow)
# ---------------------------------------------------------------------------

def empty_store() -> dict:
    return {"version": 1, "posted": {}, "skipped": {}}


def load_store(path: str | Path) -> dict:
    """Load the store; a missing or corrupt file starts empty.

    A corrupt file is not deleted: it is renamed to
    ``<path>.corrupt-<timestamp>`` so nothing is silently lost.
    """
    path = Path(path)
    if not path.is_file():
        return empty_store()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        backup = path.with_name(
            f"{path.name}.corrupt-{int(time.time())}")
        try:
            path.rename(backup)
        except OSError:
            pass
        return empty_store()
    if not isinstance(data, dict):
        return empty_store()
    data.setdefault("posted", {})
    data.setdefault("skipped", {})
    return data


def save_store(path: str | Path, store: dict) -> None:
    """Atomic store write (tmp file + replace)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(store, indent=2, sort_keys=True) + "\n",
                   encoding="utf-8")
    os.replace(tmp, path)


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def month_count(store: dict, now: datetime | None = None) -> int:
    """Posts already made in the current UTC calendar month."""
    now = now or datetime.now(timezone.utc)
    prefix = now.strftime("%Y-%m")
    return sum(1 for row in store.get("posted", {}).values()
               if str(row.get("posted_at") or "").startswith(prefix))


def day_count(store: dict, now: datetime | None = None) -> int:
    """Posts already made today (UTC)."""
    now = now or datetime.now(timezone.utc)
    prefix = now.strftime("%Y-%m-%d")
    return sum(1 for row in store.get("posted", {}).values()
               if str(row.get("posted_at") or "").startswith(prefix))


# ---------------------------------------------------------------------------
# Candidates: published articles, in publish order
# ---------------------------------------------------------------------------

def _go_live_at(article: Article) -> datetime | None:
    """When the article went live on this site (naive UTC)."""
    return (article.published_at or article.original_published_at
            or article.discovered_at)


def list_candidates(session, store: dict, *,
                    freshness_hours: int = FRESHNESS_HOURS_DEFAULT,
                    now: datetime | None = None) -> tuple[list[dict],
                                                          list[dict]]:
    """Unposted published articles, newest go-live first.

    Only articles with a live URL (``published_url`` set by the
    publisher) are candidates: the tweet must link to a page that
    exists. Section and topics come from the same classifier the
    site generator uses, fed with the same fields
    (``_load_published`` in ``sitegen/build.py``). Newest first is
    deliberate: with the spend guards covering only a fraction of
    what the engine publishes, oldest-first would leave the X feed
    trailing the site by days, posting stale stories while today's
    majors wait. Freshest first keeps the feed current; unposted
    articles stay candidates until they age out of the freshness
    window.

    Returns ``(candidates, stale)``: ``stale`` holds unposted
    articles older than the freshness window — the caller marks
    them skipped so they are never posted late. Both lists carry
    ``article_id``, ``slug``, ``title``, ``section``, ``topics``,
    ``major`` and ``go_live_at``.
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    cutoff = now - timedelta(hours=freshness_hours)
    posted = store.get("posted", {})
    skipped = store.get("skipped", {})
    rows = (session.query(Article)
            .filter(Article.processing_status == "published",
                    Article.published_url.is_not(None))
            .order_by(Article.published_at.desc(),
                      Article.id.desc()).all())
    candidates: list[dict] = []
    stale: list[dict] = []
    for article in rows:
        if article.slug in posted or article.slug in skipped:
            continue
        go_live = _go_live_at(article)
        go_live_utc = None
        if go_live is not None:
            go_live_utc = (go_live.replace(tzinfo=timezone.utc)
                           if go_live.tzinfo is None else go_live)
        source = session.get(Source, article.source_id)
        metadata = (session.query(ArticleMetadata)
                    .filter(ArticleMetadata.article_id == article.id)
                    .first())
        extra = (metadata.extra or {}) if metadata is not None else {}
        classify_dict = {
            "title": article.title or "",
            "body_text": article.body_text or "",
            "rewrite_text": article.rewrite_text or "",
            "summary": article.summary or "",
            "independent_summary": extra.get("independent_summary") or "",
            "category": (source.category or "general")
                        if source else "general",
            "feed_categories": extra.get("categories") or [],
            "section_override": extra.get("section_override"),
        }
        # Mode R ships the rewrite as the live body; classify on it.
        if article.rewrite_text:
            classify_dict["body_text"] = article.rewrite_text
        classified = classify(classify_dict)
        record = {
            "article_id": article.id,
            "slug": article.slug,
            "title": article.title or "",
            "section": classified["section"],
            "topics": classified["topics"],
            "major": is_major(article.title or "",
                              classified["section"],
                              classified["topics"]),
            "go_live_at": (go_live_utc.isoformat()
                           if go_live_utc else None),
        }
        if go_live_utc is not None and go_live_utc < cutoff:
            stale.append(record)
        else:
            candidates.append(record)
    return candidates, stale


# ---------------------------------------------------------------------------
# The poster run
# ---------------------------------------------------------------------------

def run_poster(db_path: str | Path, store_path: str | Path, *,
               dry_run: bool = False, limit: int | None = None,
               site_url: str | None = None,
               env: dict | None = None,
               now: datetime | None = None) -> dict:
    """Post newly published articles to X. Returns a summary dict.

    The summary always carries ``status`` — one of ``ok`` (ran to
    completion), ``dry_run``, ``no_credentials``, ``cap_reached``,
    ``rate_limited``, ``auth_error`` or ``api_error`` — plus counts
    and a per-article ``results`` list. A missing credential, a
    reached cap or an X API error never raises and never breaks the
    caller: the deploy workflow treats any non-``ok`` status as
    "posting skipped this run" and the queue survives for the next
    run. Only an unusable database raises.
    """
    now = now or datetime.now(timezone.utc)
    env = os.environ if env is None else env
    settings = load_settings()
    site_url = (site_url or settings.site_url).rstrip("/")
    limits = load_limits(env)
    summary: dict = {
        "status": "ok",
        "dry_run": dry_run,
        "posted": 0,
        "would_post": 0,
        "skipped": 0,
        "stale": 0,
        "cap_reached": False,
        "month_used": 0,
        "month_cap": limits["monthly_cap"],
        "day_used": 0,
        "day_cap": limits["daily_cap"],
        # Cost estimate at the reported $0.20/link-post rate (see
        # COST_PER_LINK_POST_USD): informational only, the console
        # is the final word on the bill.
        "estimated_spend_usd": 0.0,
        "estimated_spend_this_run_usd": 0.0,
        "results": [],
    }

    creds = None if dry_run else load_credentials(env)
    if not dry_run and creds is None:
        summary["status"] = "no_credentials"
        summary["error"] = (
            "X credentials missing: set X_API_KEY, X_API_SECRET, "
            "X_ACCESS_TOKEN and X_ACCESS_TOKEN_SECRET (GitHub repo "
            "secrets in the Deploy workflow); posting skipped, "
            "nothing was posted and the site is unaffected.")
        return summary

    store = load_store(store_path)
    summary["month_used"] = month_count(store, now)
    summary["day_used"] = day_count(store, now)
    summary["estimated_spend_usd"] = round(
        summary["month_used"] * COST_PER_LINK_POST_USD, 2)
    if summary["month_used"] >= limits["monthly_cap"]:
        summary["status"] = "cap_reached"
        summary["cap_reached"] = True
        summary["error"] = (
            f"monthly cap reached: {summary['month_used']}/"
            f"{limits['monthly_cap']} posts this month; posting "
            "resumes next month.")
        return summary
    if summary["day_used"] >= limits["daily_cap"]:
        summary["status"] = "cap_reached"
        summary["cap_reached"] = True
        summary["error"] = (
            f"daily pacing cap reached: {summary['day_used']}/"
            f"{limits['daily_cap']} posts today; posting resumes "
            "tomorrow.")
        return summary

    engine = get_engine(settings, db_path=db_path)
    try:
        with get_session(engine) as session:
            candidates, stale = list_candidates(
                session, store,
                freshness_hours=limits["freshness_hours"], now=now)
    finally:
        engine.dispose()

    # Stale articles are recorded as skipped (never posted late),
    # in both live and dry-run mode — dry-run only avoids posting
    # and avoids writing the store, so stale marking waits for a
    # live run. In dry-run they are reported, not recorded.
    for record in stale:
        summary["stale"] += 1
        summary["results"].append({
            "slug": record["slug"], "status": "stale",
            "title": record["title"]})
        if not dry_run:
            store["skipped"][record["slug"]] = {
                "reason": "stale", "skipped_at": _utcnow_iso()}
            summary["skipped"] += 1

    month_remaining = limits["monthly_cap"] - summary["month_used"]
    day_remaining = limits["daily_cap"] - summary["day_used"]
    budget = min(month_remaining, day_remaining)
    if limit is not None:
        budget = min(budget, limit)
    window_used = 0

    for record in candidates:
        if budget <= 0:
            summary["cap_reached"] = True
            summary["status"] = ("cap_reached"
                                 if summary["status"] == "ok"
                                 else summary["status"])
            summary.setdefault(
                "error",
                "post budget spent for this run; the remaining "
                "articles stay queued for the next run.")
            break
        if window_used >= WINDOW_POST_CAP:
            summary["cap_reached"] = True
            summary.setdefault(
                "error",
                f"15-minute window budget spent ({WINDOW_POST_CAP} "
                "posts); the remaining articles stay queued for the "
                "next run.")
            break
        text, reason = compose_tweet(
            record["title"], record["slug"], record["section"],
            record["topics"], site_url)
        if text is None:
            summary["skipped"] += 1
            summary["results"].append({
                "slug": record["slug"], "status": "skipped",
                "reason": reason, "title": record["title"]})
            if not dry_run:
                store["skipped"][record["slug"]] = {
                    "reason": reason, "skipped_at": _utcnow_iso()}
            continue
        if dry_run:
            summary["would_post"] += 1
            summary["results"].append({
                "slug": record["slug"], "status": "would_post",
                "title": record["title"], "text": text})
            budget -= 1
            continue
        try:
            tweet_id = post_tweet(text, creds)
        except XRateLimitedError as exc:
            summary["status"] = "rate_limited"
            summary["error"] = (
                f"X rate limit hit (HTTP 429)"
                + (f"; retry after {exc.retry_after}s"
                   if exc.retry_after else "")
                + "; stopping this run, the queue survives for the "
                  "next run.")
            break
        except XAuthError as exc:
            summary["status"] = "auth_error"
            summary["error"] = (
                f"X rejected the request: {exc}; check the four "
                "keys / the app's tier in the developer portal. "
                "Stopping this run, the queue survives.")
            break
        except XApiError as exc:
            summary["status"] = "api_error"
            summary["error"] = f"X API error: {exc}; stopping this run."
            break
        store["posted"][record["slug"]] = {
            "article_id": record["article_id"],
            "title": record["title"],
            "tweet_id": tweet_id,
            "posted_at": _utcnow_iso(),
            "text": text,
        }
        summary["posted"] += 1
        summary["month_used"] += 1
        summary["day_used"] += 1
        summary["results"].append({
            "slug": record["slug"], "status": "posted",
            "tweet_id": tweet_id, "title": record["title"]})
        budget -= 1
        window_used += 1
        time.sleep(POST_SLEEP_SECONDS)

    if dry_run:
        summary["status"] = "dry_run"
    summary["estimated_spend_usd"] = round(
        summary["month_used"] * COST_PER_LINK_POST_USD, 2)
    summary["estimated_spend_this_run_usd"] = round(
        summary["posted"] * COST_PER_LINK_POST_USD, 2)
    if not dry_run:
        save_store(store_path, store)
    return summary
