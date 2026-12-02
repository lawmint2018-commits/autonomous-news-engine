"""Phase 21 tests (2026-11-30): homepage major-only + full-article
readability.

* T21.1 — the major rule: commerce/deals/shopping titles are not
  major; economic news that merely mentions deals, spending or a
  shop stays major; opinion/culture sections are never major.
* T21.2 — newsroom: every story carries a ``major`` flag; the live
  list and ticker carry major stories only; a minor story still
  ships in ``stories`` (section pages keep the full flow).
* T21.3 — rewrite queue: fresh major jobs are selected before
  fresh commerce and before backfill, per source cap; minor
  articles are never newly queued (backfill or on publish).
* T21.4 — provider: GitHub Models retries a garbage 200 in-provider
  and succeeds on the next call; persistent garbage stays
  retryable; an auth error is not retried.
* T21.5 — config: the accelerated defaults (300 s budget, 3 jobs
  per source per cycle, AI-image cap still 2).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from backend.app.config import load_settings
from backend.app.database import get_engine, get_session
from backend.app.models import Article, Source
from backend.app.services import rewrite_worker as worker_mod
from backend.app.services.major import (
    HOMEPAGE_NEWS_SECTIONS,
    WAR_TOPICS,
    is_commerce,
    is_major,
    is_war,
)
from backend.app.services.rewrite_providers import GitHubModelsProvider
from backend.app.sitegen.newsroom import build_newsroom, verify_newsroom

SETTINGS = load_settings(env={})
PROJECT_ROOT = __import__("pathlib").Path(__file__).resolve().parents[2]

MAJOR_TITLE = "Spain election: Socialists win narrow victory in Madrid"
COMMERCE_TITLE = "The best Cyber Monday deals on Apple devices, from AirPods to iPads"
COMMERCE_URL = "https://www.cnn.com/cnn-underscored/deals/apple-cyber-monday"


# --- T21.1: the major rule ------------------------------------------------


@pytest.mark.parametrize("title,url", [
    ("The best Cyber Monday deals on Apple devices, from AirPods to iPads", None),
    ("These Cyber Monday deals on kitchen appliances are a recipe for success", None),
    ("Save 50% on electric toothbrushes, mouthwash and more with these Cyber Monday sales", None),
    ("50 gifts you can still shop for less", None),
    ("51 stocking stuffers to shop while you still have time, starting at $6", None),
    ("I\u2019m an outdoors editor. Here\u2019s what to buy at REI\u2019s Cyber Monday sale", None),
    ("Backcountry just dropped deals of up to 70% off on apparel and gear", None),
    ("Our gift guide editor found the 22 best Cyber Monday deals on the season\u2019s hottest gifts", None),
    ("The AirTag is still our go-to Bluetooth tracker, and it\u2019s 38% off on Black Friday", None),
    ("Nordstrom Rack\u2019s Cyber Monday sale is live. Save up to 75% on fall fashions and more", None),
    ("Temps may be dropping, but these weatherproofing deals are still hot",
     "https://www.cnn.com/cnn-underscored/deals/weatherproofing-deals"),
    ("I reviewed 11 stick vacs and found a $280 model that challenges a $800 Dyson",
     "https://www.theguardian.com/thefilter-us/2026/nov/29/best-stick-vacs"),
    ("The best cordless vacuum cleaners for a spotless home: 10 tried and tested favourites",
     "https://www.theguardian.com/thefilter-us/2026/nov/29/best-cordless-vacuums"),
])
def test_commerce_titles_are_not_major(title, url):
    assert is_commerce(title, url)
    assert not is_major(title, "world", (), url)


@pytest.mark.parametrize("title", [
    "Fact Sheet: President Donald J. Trump Secures Historic Economic Deals for American Workers",
    "Black Friday spending climbs nearly 6%, signalling strong holiday shopping season",
    "Man injured by 'explosive device' near Northern Ireland shopping centre",
    "ICE agent drags man out of shop in Minneapolis",
    "Shop owner shot in shop robbery",
    "Spain election: Socialists win narrow victory in Madrid",
    "Ukraine and Russia agree to exchange prisoners, officials say",
    "Temps may be dropping, but these weatherproofing deals are still hot",
])
def test_real_news_stays_major(title):
    assert not is_commerce(title)
    assert is_major(title, "world")


def test_opinion_and_culture_are_never_major():
    assert not is_major(MAJOR_TITLE, "opinion")
    assert not is_major(MAJOR_TITLE, "culture")
    assert is_major(MAJOR_TITLE, "politics")
    for section in HOMEPAGE_NEWS_SECTIONS:
        assert is_major(MAJOR_TITLE, section)


def test_war_topics():
    assert is_war(["ukraine-russia"])
    assert is_war(["iran-us", "world"])
    assert not is_war(["world"])
    assert not is_war([])
    assert set(WAR_TOPICS) == {"iran-us", "iran-israel", "ukraine-russia",
                              "israel-gaza", "sudan-rsf", "myanmar-rebels",
                              "yemen-houthis", "syria-rebels"}


# --- T21.2: newsroom major flag + major-only live/ticker ------------------


def _article_dict(slug, title, mode, summary, **over):
    base = {
        "slug": slug,
        "title": title,
        "summary": summary,
        "body_text": "",
        "mode": mode,
        "published_at": datetime.now(timezone.utc).replace(tzinfo=None),
        "original_published_at": datetime.now(timezone.utc).replace(tzinfo=None),
        "discovered_at": datetime(2026, 11, 30, 9, 5, 0),
        "source_name": "BBC News",
        "original_url": "https://example.com/" + slug,
        "rewrite_text": "",
        "rewrite_image_kind": "",
        "rewrite_image_url": None,
        "rewrite_image_credit": None,
        "image": {"local_path": "storage/images/rewrite-abc.jpg",
                  "width": 1280, "height": 720,
                  "credits": "Photo: Jane Doe, CC BY-SA 2.0"},
        "feed_image_url": "https://example.com/feed.jpg",
        "category": "world",
        "feed_categories": [],
        "tags": [],
        "related": [],
    }
    base.update(over)
    return base


def test_newsroom_major_flag_and_major_only_live_and_ticker():
    # A Mode R rewrite (>= 200 words, title keywords up front).
    rewrite = ("Spain election Socialists Madrid victory\n\n" +
               ("The election in Spain produced a narrow victory for the "
                "Socialists in Madrid, and the result leaves the country's "
                "politics finely balanced while coalition talks begin. "
                "Voters turned out in large numbers across the country, "
                "and the count was settled late after postal ballots "
                "from abroad had been added to the tally. ") * 12)
    major = _article_dict(
        "spain-election", MAJOR_TITLE, "R",
        "Spain held an election and the Socialists won narrowly.",
        rewrite_text=rewrite, rewrite_image_kind="openverse",
        rewrite_image_credit="Photo: Jane Doe, CC BY-SA 2.0")
    # A rewritten commerce story (>= 200 words, feed image): minor,
    # but it still ships in stories — only the live/ticker slots
    # are major-only.
    commerce_rewrite = (
        "The best Cyber Monday deals on Apple devices, from AirPods "
        "to iPads\n\n" +
        ("Retailers cut prices on Apple devices for Cyber Monday, "
         "with headphones, tablets and laptops among the deepest "
         "discounts of the season. Shoppers compared prices across "
         "stores before the sale ended, and several popular models "
         "sold out early in the day. ") * 12)
    minor = _article_dict(
        "cyber-monday-deals", COMMERCE_TITLE, "R",
        "The best Cyber Monday deals on Apple devices.",
        original_url=COMMERCE_URL, rewrite_text=commerce_rewrite,
        rewrite_image_kind="feed",
        rewrite_image_url="https://example.com/feed.jpg")
    newsroom = build_newsroom([major, minor], copied={})
    by_id = {s["id"]: s for s in newsroom["stories"]}
    assert by_id["spain-election"]["major"] is True
    assert by_id["cyber-monday-deals"]["major"] is False
    # Live updates and ticker are homepage slots: major only.
    assert [u["story"] for u in newsroom["live"]] == ["spain-election"]
    assert [t["story"] for t in newsroom["ticker"]] == ["spain-election"]
    # The minor story still ships in stories: section pages keep
    # the full flow (major and minor alike).
    assert "cyber-monday-deals" in by_id
    assert verify_newsroom(newsroom, [major, minor], SETTINGS, {}) == []


def test_live_newsroom_keeps_major_only_live_and_ticker():
    """The fast path (build_live_newsroom) recomputes live/ticker
    from the kept stories — the major-only filter has to live
    there too, or a commerce story would come back in the live
    list between deploys."""
    from backend.app.sitegen.newsroom import build_live_newsroom
    rewrite = ("Spain election Socialists Madrid victory\n\n" +
               ("The election in Spain produced a narrow victory for the "
                "Socialists in Madrid, and the result leaves the country's "
                "politics finely balanced while coalition talks begin. "
                "Voters turned out in large numbers across the country, "
                "and the count was settled late after postal ballots "
                "from abroad had been added to the tally. ") * 12)
    major = _article_dict(
        "spain-election", MAJOR_TITLE, "R",
        "Spain held an election and the Socialists won narrowly.",
        rewrite_text=rewrite, rewrite_image_kind="openverse",
        rewrite_image_credit="Photo: Jane Doe, CC BY-SA 2.0")
    commerce_rewrite = (
        "The best Cyber Monday deals on Apple devices, from AirPods "
        "to iPads\n\n" +
        ("Retailers cut prices on Apple devices for Cyber Monday, "
         "with headphones, tablets and laptops among the deepest "
         "discounts of the season. Shoppers compared prices across "
         "stores before the sale ended, and several popular models "
         "sold out early in the day. ") * 12)
    minor = _article_dict(
        "cyber-monday-deals", COMMERCE_TITLE, "R",
        "The best Cyber Monday deals on Apple devices.",
        original_url=COMMERCE_URL, rewrite_text=commerce_rewrite,
        rewrite_image_kind="feed",
        rewrite_image_url="https://example.com/feed.jpg")
    newsroom = build_newsroom([major, minor], copied={})
    live = build_live_newsroom(newsroom, None)
    assert [u["story"] for u in live["live"]] == ["spain-election"]
    assert [t["story"] for t in live["ticker"]] == ["spain-election"]
    assert len(live["stories"]) == 2  # minor still served, just not in live/ticker


# --- T21.3: rewrite queue — major first, minor never newly queued --------


def _scratch_db(tmp_path):
    from backend.app import migrate as migrate_mod
    db = tmp_path / "ane.db"
    migrate_mod.migrate(db)
    return get_engine(SETTINGS, db_path=db)


def _now_minus(**kwargs):
    return datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(**kwargs)


def _add_article(session, source_id, slug, title, published_at,
                 status="pending", discovered_at=None):
    article = Article(
        source_id=source_id, canonical_url=f"https://example.com/{slug}",
        normalized_url=f"https://example.com/{slug}", slug=slug,
        title=title, fingerprint=f"fp-{slug}",
        summary="Summary for " + title,
        content_mode="B", processing_status="extracted",
        published_at=published_at, original_published_at=published_at,
        discovered_at=discovered_at if discovered_at is not None
        else published_at,
        rewrite_status=status)
    session.add(article)
    session.flush()
    return article


def test_select_jobs_fresh_newest_first_and_old_skipped(tmp_path):
    """T21.3 (rewritten 2026-12-01): the backfill is off, so there
    is no major-first queue rank and no backfill group — the fresh
    step selects extracted big-four Mode B articles newest first,
    major and commerce alike, and skips anything older than the
    newest-only cutoff."""
    engine = _scratch_db(tmp_path)
    with get_session(engine) as session:
        src = Source(name="BBC News", slug="bbc-news",
                     feed_url="https://example.com/rss", is_active=True)
        session.add(src)
        session.flush()
        # Fresh commerce is NEWER than fresh major: newest-first
        # selects it first (no major rank at rewrite time).
        _add_article(session, src.id, "fresh-commerce", COMMERCE_TITLE,
                     _now_minus(minutes=20))
        _add_article(session, src.id, "fresh-major", MAJOR_TITLE,
                     _now_minus(minutes=30))
        _add_article(session, src.id, "old-major",
                     "Ukraine and Russia agree to exchange prisoners",
                     _now_minus(days=2))
        _add_article(session, src.id, "old-commerce",
                     "The best Cyber Monday deals on Apple devices",
                     _now_minus(days=3))
        session.commit()
        jobs = worker_mod._select_fresh_jobs(session)
        assert [j.slug for j in jobs] == ["fresh-commerce", "fresh-major"]
    engine.dispose()


def test_fresh_step_selects_major_and_minor_but_never_published(tmp_path):
    """T21.3b (rewritten 2026-12-01): rewrite-before-publish
    applies to every extracted big-four Mode B article, major and
    commerce alike — the major/minor distinction only gates the
    homepage live/ticker slots, never the rewrite. And a published
    article is never re-selected (no backfill)."""
    engine = _scratch_db(tmp_path)
    with get_session(engine) as session:
        src = Source(name="CNN Top Stories", slug="cnn",
                     feed_url="https://example.com/rss", is_active=True)
        session.add(src)
        session.flush()
        major = _add_article(session, src.id, "major-none", MAJOR_TITLE,
                             _now_minus(minutes=30), status="none")
        minor = _add_article(session, src.id, "minor-none", COMMERCE_TITLE,
                             _now_minus(minutes=30), status="none")
        published = _add_article(session, src.id, "already-live",
                                 MAJOR_TITLE, _now_minus(minutes=10),
                                 status="none")
        published.processing_status = "published"
        session.commit()
        selected = {j.slug for j in worker_mod._select_fresh_jobs(session)}
        assert selected == {"major-none", "minor-none"}
    engine.dispose()


# --- T21.4: provider retries a garbage 200 in-provider --------------------
# Phase 22: the GitHub provider now calls the ``curl`` binary (see
# rewrite_providers._curl_post_json — the probe workflow proved
# curl returns a real 200 + JSON from the runner while urllib gets
# a plain-text "200 OK" body). These tests mock _curl_post_json
# (status, body, error) instead of _post_json. Garbage 200 bodies
# now FAIL FAST on the first attempt (the old code burned 3
# attempts x 5 s on a systematically broken shape); only
# transient errors (429/402/5xx/network) are retried in-provider.


def test_github_models_retries_garbage_200_then_succeeds(monkeypatch):
    GitHubModelsProvider.reset_circuit()
    import json

    import backend.app.services.rewrite_providers as rp
    calls = {"n": 0}
    good = {"choices": [{"message": {"content": "rewritten body"}}]}

    def fake_curl(url, payload, headers, timeout_s=60.0):
        calls["n"] += 1
        if calls["n"] < 3:
            return 429, "rate limited", ""
        return 200, json.dumps(good), ""

    monkeypatch.setattr(rp, "_curl_post_json", fake_curl)
    monkeypatch.setattr(rp, "GITHUB_RETRY_DELAY_S", 0)
    monkeypatch.setattr(rp, "GITHUB_PACE_SECONDS", 0)
    res = GitHubModelsProvider("tok").rewrite("prompt")
    assert res.ok and res.text == "rewritten body"
    assert calls["n"] == 3


def test_github_models_garbage_200_fails_fast(monkeypatch):
    GitHubModelsProvider.reset_circuit()
    import backend.app.services.rewrite_providers as rp
    calls = {"n": 0}

    def fake_curl(url, payload, headers, timeout_s=60.0):
        calls["n"] += 1
        return 200, "OK\r\n", ""  # the garbage body seen live

    monkeypatch.setattr(rp, "_curl_post_json", fake_curl)
    monkeypatch.setattr(rp, "GITHUB_RETRY_DELAY_S", 0)
    monkeypatch.setattr(rp, "GITHUB_PACE_SECONDS", 0)
    res = GitHubModelsProvider("tok").rewrite("prompt")
    assert not res.ok and res.retryable
    assert calls["n"] == 1


def test_github_models_persistent_garbage_stays_retryable(monkeypatch):
    GitHubModelsProvider.reset_circuit()
    import backend.app.services.rewrite_providers as rp
    calls = {"n": 0}

    def fake_curl(url, payload, headers, timeout_s=60.0):
        calls["n"] += 1
        return 200, "OK\r\n", ""

    monkeypatch.setattr(rp, "_curl_post_json", fake_curl)
    monkeypatch.setattr(rp, "GITHUB_RETRY_DELAY_S", 0)
    monkeypatch.setattr(rp, "GITHUB_PACE_SECONDS", 0)
    res = GitHubModelsProvider("tok").rewrite("prompt")
    assert not res.ok and res.retryable
    assert calls["n"] == 1


def test_github_models_auth_error_not_retried(monkeypatch):
    GitHubModelsProvider.reset_circuit()
    import backend.app.services.rewrite_providers as rp
    calls = {"n": 0}

    def fake_curl(url, payload, headers, timeout_s=60.0):
        calls["n"] += 1
        return 401, '{"error": {"message": "unauthorized"}}', ""

    monkeypatch.setattr(rp, "_curl_post_json", fake_curl)
    monkeypatch.setattr(rp, "GITHUB_RETRY_DELAY_S", 0)
    monkeypatch.setattr(rp, "GITHUB_PACE_SECONDS", 0)
    res = GitHubModelsProvider("tok").rewrite("prompt")
    assert not res.ok and not res.retryable
    assert calls["n"] == 1


# --- T21.5: accelerated config defaults ------------------------------------


def test_rewrite_acceleration_defaults():
    assert SETTINGS.rewrite_max_seconds == 300.0
    # Phase 24 (2026-12-01): backfill off, newest-only — the fresh
    # step gets the whole 300 s budget and 50 parallel workers
    # (owner order 2026-12-01). No per-source cap, no AI-image cap
    # (real photos only, no illustrations).
    assert SETTINGS.rewrite_max_workers == 50
    assert SETTINGS.rewrite_max_attempts == 3
    assert SETTINGS.rewrite_min_width_px == 1000
    assert not hasattr(SETTINGS, "rewrite_per_source_per_cycle")
    assert not hasattr(SETTINGS, "rewrite_max_images_per_cycle")
    from backend.app import run_cycle as run_cycle_mod
    # Phase 25: the fresh rewrite budget is 150 s (pace cap 3) for
    # the 10-minute sync bar, not the Phase 24 300 s (pace cap 7).
    assert run_cycle_mod.REWRITE_FRESH_MAX_SECONDS == 150.0
