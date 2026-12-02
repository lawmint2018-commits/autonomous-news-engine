"""X auto-poster tests (2026-12-02).

All tests are local: tmp databases, stubbed HTTP (``requests.post``
monkeypatched), no network calls, no credentials. They cover the
tweet composition rules (same title verbatim, hashtag dropping,
never truncate the title), the OAuth 1.0a signing, the dedup
store, and the end-to-end poster run (dry-run, live, dedup,
caps, stale ageing-out).
"""

import base64
import hashlib
import hmac
import json
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.database import get_engine  # noqa: E402
from backend.app.models import Article, Base, Source  # noqa: E402
from backend.app.services import x_poster  # noqa: E402


# ---------------------------------------------------------------------------
# Hashtags and composition
# ---------------------------------------------------------------------------

def test_section_hashtags():
    assert x_poster.hashtag_for_section("us") == "US"
    assert x_poster.hashtag_for_section("ai") == "AI"
    assert x_poster.hashtag_for_section("politics") == "Politics"
    assert x_poster.hashtag_for_section("unknown") == "World"


def test_topic_hashtags():
    assert x_poster.hashtag_for_topic("iran-vs-america") == "IranVsAmerica"
    assert x_poster.hashtag_for_topic("israel-vs-gaza") == "IsraelVsGaza"
    assert x_poster.hashtag_for_topic("ukraine_vs_russia") == "UkraineVsRussia"


def test_build_hashtags_max_four_brand_first():
    tags = x_poster.build_hashtags(
        "politics", ["iran-vs-america", "israel-vs-gaza"])
    assert tags == ["USNews7", "Politics", "IranVsAmerica",
                    "IsraelVsGaza"]
    tags = x_poster.build_hashtags(
        "world", ["a-b", "c-d", "e-f", "g-h"])
    assert len(tags) == 4
    assert tags[0] == "USNews7"


def test_compose_exact_text():
    text, reason = x_poster.compose_tweet(
        "Premier League panel backs Yoro red despite FA overturning ban",
        "yoro-red-card-unanimously-backed-by-panel",
        "sports", [], "https://usnews7.com")
    assert reason is None
    assert text == (
        "Premier League panel backs Yoro red despite FA overturning ban"
        "\n\nhttps://usnews7.com/article/"
        "yoro-red-card-unanimously-backed-by-panel/"
        "\n\n#USNews7 #Sports")
    # Effective length counts the link as 23 (t.co).
    assert x_poster._tweet_length(
        "Premier League panel backs Yoro red despite FA overturning ban",
        ["USNews7", "Sports"]) <= 280


def test_compose_drops_hashtags_before_title():
    # A 230-char title fits with the brand + section tags, not with
    # all tags: the topic tag is dropped, the title stays verbatim.
    title = "T" * 230
    text, reason = x_poster.compose_tweet(
        title, "some-slug", "politics", ["iran-vs-america"],
        "https://usnews7.com")
    assert reason is None
    assert text.endswith("#USNews7 #Politics")
    assert "#IranVsAmerica" not in text
    assert title in text  # verbatim, never truncated


def test_compose_skips_title_that_cannot_fit():
    # 250 chars + link (23) + "#USNews7" (7) + newlines (4) > 280.
    title = "T" * 250
    text, reason = x_poster.compose_tweet(
        title, "some-slug", "world", [], "https://usnews7.com")
    assert text is None
    assert reason == "title_too_long"


def test_compose_rejects_empty_title_or_slug():
    assert x_poster.compose_tweet(
        "  ", "slug", "world", [], "https://usnews7.com")[1] == "empty_title"
    assert x_poster.compose_tweet(
        "Title", "", "world", [], "https://usnews7.com")[1] == "missing_slug"


# ---------------------------------------------------------------------------
# OAuth 1.0a signing (stdlib HMAC-SHA1)
# ---------------------------------------------------------------------------

def test_oauth1_signature_matches_manual_hmac(monkeypatch):
    monkeypatch.setattr(x_poster.secrets, "token_hex",
                        lambda n: "a" * (2 * n))
    monkeypatch.setattr(x_poster.time, "time", lambda: 1700000000)
    header = x_poster._oauth1_header(
        "POST", "https://api.x.com/2/tweets",
        "ck", "cs", "at", "ats")
    assert header.startswith("OAuth ")
    assert 'oauth_signature_method="HMAC-SHA1"' in header
    assert 'oauth_nonce="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"' in header
    assert 'oauth_timestamp="1700000000"' in header
    # Recompute the signature independently and compare.
    params = {
        "oauth_consumer_key": "ck",
        "oauth_nonce": "a" * 32,
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": "1700000000",
        "oauth_token": "at",
        "oauth_version": "1.0",
    }
    encoded = sorted(
        (urllib.parse.quote(k, safe=""), urllib.parse.quote(v, safe=""))
        for k, v in params.items())
    param_string = "&".join(f"{k}={v}" for k, v in encoded)
    base = "&".join(["POST",
                     urllib.parse.quote("https://api.x.com/2/tweets",
                                        safe=""),
                     urllib.parse.quote(param_string, safe="")])
    digest = hmac.new(b"cs&ats", base.encode(), hashlib.sha1).digest()
    expected = base64.b64encode(digest).decode()
    assert (f'oauth_signature="{urllib.parse.quote(expected, safe="")}"'
            in header)


# ---------------------------------------------------------------------------
# HTTP posting (stubbed requests.post)
# ---------------------------------------------------------------------------

class _FakeResp:
    def __init__(self, status_code, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload or {}
        self.headers = headers or {}

    def json(self):
        return self._payload

    @property
    def text(self):
        return json.dumps(self._payload)


def test_post_tweet_success(monkeypatch):
    seen = {}

    def fake_post(url, json=None, headers=None, timeout=None):
        seen["url"] = url
        seen["auth"] = headers["Authorization"]
        seen["text"] = json["text"]
        return _FakeResp(201, {"data": {"id": "123", "text": json["text"]}})

    monkeypatch.setattr(x_poster.requests, "post", fake_post)
    tweet_id = x_poster.post_tweet("Hello", {
        "api_key": "ck", "api_secret": "cs",
        "access_token": "at", "access_token_secret": "ats"})
    assert tweet_id == "123"
    assert seen["url"] == "https://api.x.com/2/tweets"
    assert seen["auth"].startswith("OAuth ")
    assert seen["text"] == "Hello"


def test_post_tweet_rate_limited_and_auth(monkeypatch):
    monkeypatch.setattr(
        x_poster.requests, "post",
        lambda *a, **k: _FakeResp(429, {}, {"Retry-After": "60"}))
    with pytest.raises(x_poster.XRateLimitedError) as exc:
        x_poster.post_tweet("Hello", {
            "api_key": "ck", "api_secret": "cs",
            "access_token": "at", "access_token_secret": "ats"})
    assert exc.value.retry_after == 60
    monkeypatch.setattr(
        x_poster.requests, "post",
        lambda *a, **k: _FakeResp(403, {"errors": [{"detail": "nope"}]}))
    with pytest.raises(x_poster.XAuthError):
        x_poster.post_tweet("Hello", {
            "api_key": "ck", "api_secret": "cs",
            "access_token": "at", "access_token_secret": "ats"})


# ---------------------------------------------------------------------------
# Dedup store
# ---------------------------------------------------------------------------

def test_store_round_trip_and_counts(tmp_path):
    path = tmp_path / "x_posts.json"
    store = x_poster.load_store(path)
    assert store == {"version": 1, "posted": {}, "skipped": {}}
    now = datetime(2026, 12, 2, 12, 0, 0, tzinfo=timezone.utc)
    store["posted"]["a"] = {"posted_at": "2026-12-02T10:00:00+00:00"}
    store["posted"]["b"] = {"posted_at": "2026-12-01T10:00:00+00:00"}
    store["posted"]["c"] = {"posted_at": "2026-11-15T10:00:00+00:00"}
    x_poster.save_store(path, store)
    loaded = x_poster.load_store(path)
    assert loaded["posted"]["a"]["posted_at"].startswith("2026-12-02")
    assert x_poster.month_count(loaded, now) == 2
    assert x_poster.day_count(loaded, now) == 1


def test_store_corrupt_file_starts_empty_and_is_kept(tmp_path):
    path = tmp_path / "x_posts.json"
    path.write_text("{not json", encoding="utf-8")
    store = x_poster.load_store(path)
    assert store == {"version": 1, "posted": {}, "skipped": {}}
    backups = list(tmp_path.glob("x_posts.json.corrupt-*"))
    assert len(backups) == 1


# ---------------------------------------------------------------------------
# End-to-end poster run on a tmp database
# ---------------------------------------------------------------------------

def _make_db(tmp_path):
    db_path = tmp_path / "ane.db"
    engine = get_engine(db_path=db_path)
    Base.metadata.create_all(engine)
    from backend.app.database import get_session
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with get_session(engine) as session:
        source = Source(name="BBC", slug="bbc",
                        feed_url="https://example.com/rss",
                        category="world")
        session.add(source)
        session.flush()
        rows = []
        for i, (slug, title, hours_ago) in enumerate([
                ("old-sport-story", "Old sport story wins", 72),
                ("fresh-politics-story", "Fresh politics story breaks", 2),
                ("fresh-world-story", "Fresh world story unfolds", 1),
                ("no-url-story", "No live URL yet", 1)]):
            row = Article(
                source_id=source.id,
                canonical_url=f"https://example.com/{slug}",
                normalized_url=f"https://example.com/{slug}",
                slug=slug, title=title, fingerprint=f"fp{i}",
                processing_status="published",
                published_at=now - timedelta(hours=hours_ago),
                published_url=(f"https://usnews7.com/article/{slug}/"
                               if slug != "no-url-story" else None))
            session.add(row)
            rows.append(row)
        session.flush()
    engine.dispose()
    return db_path


CREDS = {"X_API_KEY": "ck", "X_API_SECRET": "cs",
         "X_ACCESS_TOKEN": "at", "X_ACCESS_TOKEN_SECRET": "ats"}


def test_run_poster_dry_run_live_and_dedup(tmp_path, monkeypatch):
    monkeypatch.setattr(x_poster, "POST_SLEEP_SECONDS", 0)
    db_path = _make_db(tmp_path)
    store_path = tmp_path / "x_posts.json"
    env = dict(CREDS)
    now = datetime.now(timezone.utc)

    # Dry run: prints candidates, posts nothing, writes no store.
    summary = x_poster.run_poster(db_path, store_path, dry_run=True,
                                  env=env, now=now)
    assert summary["status"] == "dry_run"
    assert summary["would_post"] == 2  # fresh two; old one is stale
    assert summary["stale"] == 1
    assert not store_path.is_file()

    # Live run with a stubbed post: posts the two fresh articles,
    # freshest first.
    posted_ids = []

    def fake_post(text, creds):
        posted_ids.append(text)
        return f"tweet-{len(posted_ids)}"

    monkeypatch.setattr(x_poster, "post_tweet", fake_post)
    summary = x_poster.run_poster(db_path, store_path, env=env, now=now)
    assert summary["status"] == "ok"
    assert summary["posted"] == 2
    assert summary["stale"] == 1
    assert len(posted_ids) == 2
    assert "Fresh world story unfolds" in posted_ids[0]
    assert "https://usnews7.com/article/fresh-world-story/" \
        in posted_ids[0]
    assert "Fresh politics story breaks" in posted_ids[1]
    assert "https://usnews7.com/article/fresh-politics-story/" \
        in posted_ids[1]
    store = x_poster.load_store(store_path)
    assert set(store["posted"]) == {"fresh-politics-story",
                                    "fresh-world-story"}
    assert store["posted"]["fresh-world-story"]["tweet_id"] == "tweet-1"
    assert set(store["skipped"]) == {"old-sport-story"}

    # Second run: everything already posted or skipped — nothing new.
    summary = x_poster.run_poster(db_path, store_path, env=env, now=now)
    assert summary["posted"] == 0
    assert summary["would_post"] == 0


def test_run_poster_no_credentials(tmp_path, monkeypatch):
    monkeypatch.setattr(x_poster, "POST_SLEEP_SECONDS", 0)
    db_path = _make_db(tmp_path)
    summary = x_poster.run_poster(db_path, tmp_path / "x_posts.json",
                                  env={})
    assert summary["status"] == "no_credentials"
    assert summary["posted"] == 0


def test_run_poster_monthly_cap_stops_cleanly(tmp_path, monkeypatch):
    monkeypatch.setattr(x_poster, "POST_SLEEP_SECONDS", 0)
    db_path = _make_db(tmp_path)
    store_path = tmp_path / "x_posts.json"
    store = x_poster.empty_store()
    now = datetime.now(timezone.utc)
    for i in range(3):
        store["posted"][f"old-{i}"] = {
            "posted_at": now.isoformat(timespec="seconds")}
    x_poster.save_store(store_path, store)
    env = dict(CREDS, X_MONTHLY_POST_CAP="3")
    summary = x_poster.run_poster(db_path, store_path, env=env, now=now)
    assert summary["status"] == "cap_reached"
    assert summary["posted"] == 0
    assert "monthly cap" in summary["error"]
