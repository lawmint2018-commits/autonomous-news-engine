"""Phase 18 tests (2026-11-30): Mode B real-time sync with BBC,
Guardian, CNN and Al Jazeera.

* T18.1 — discovery fast path: a Mode B feed item is complete from
  the feed (headline + capped excerpt + feed image URL), marked
  "extracted" at discovery, and enqueues NO extract job.
* T18.2 — feed_monitor counts no jobs for Mode B items (and still
  counts one for a Mode A item).
* T18.3 — publish gate: Mode B with an excerpt passes; without an
  excerpt it is refused with ``mode_b_missing_excerpt``.
* T18.4 — publish_article publishes Mode B (with a feed image the
  result carries it as the remote featured image; without one it
  still publishes with ``has_image`` False).
* T18.5 — publish_ready publishes Mode B candidates alongside
  Mode A within the run limit, and skips excerpt-less Mode B
  (``skipped_no_excerpt``) instead of spending a refusal on it.
* T18.6 — verify_published_articles: a Mode B article with an
  excerpt is clean with no image; without an excerpt it is an
  offender.
* T18.7 — sitegen: a published Mode B story carries the excerpt as
  its body, the publisher's remote feed image (or none), no key
  points, origin mode "B", and passes verify_newsroom.
* T18.8 — build_live_newsroom: Mode B is always live-safe; Mode A
  only when published before the last deploy; live/ticker are
  recomputed from the filtered stories.
* T18.9 — the classifier files a Mode B article from its title +
  excerpt alone (no body): section and war topic.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image as PILImage

from backend.app import migrate as migrate_mod
from backend.app.config import load_settings
from backend.app.database import get_engine, get_session
from backend.app.models import (
    Article, ArticleImage, ArticleMetadata, Image, ProcessingJob, Source)
from backend.app.services.article_discovery import discover, make_slug
from backend.app.services.classifier import classify
from backend.app.services.feed_monitor import _insert_new_items
from backend.app.services.feed_parser import FeedItem
from backend.app.services.fingerprints import exact_fingerprint
from backend.app.services.permission_manager import MAX_EXCERPT_CHARS
from backend.app.services.publishing_engine import (
    publish_article, publish_gate)
from backend.app.services.source_manager import add_source
from backend.app.sitegen.build import build_site, verify_published_articles
from backend.app.sitegen.newsroom import build_live_newsroom, verify_newsroom
from backend.app.workers import publish_ready as pr_mod

SETTINGS = load_settings(env={})
SITE_URL = "https://usnews7.com"
PROJECT_ROOT = Path(__file__).resolve().parents[2]

LONG_EXCERPT = (
    "Ministers say the new framework will reshape how the country "
    "handles energy security, with binding targets for renewables, "
    "a levy on imported gas, and a fast-track consent regime for "
    "offshore wind that officials claim could cut approval times "
    "from seven years to eighteen months."
)  # 300+ chars: the 200-char cap must bite.
FEED_IMAGE = "https://example.com/bbc/feed-image.jpg"


def _migrated_db(tmp_path, name="test.db"):
    db_path = tmp_path / name
    migrate_mod.migrate(db_path)
    return db_path


def _session(db_path):
    return get_session(get_engine(SETTINGS, db_path=db_path))


def _make_source(session, slug, full_text=False, images=False,
                 category="world"):
    return add_source(
        session, name=f"Source {slug}", slug=slug,
        feed_url=f"https://example.com/{slug}.xml",
        permission_full_text=full_text, permission_images=images,
        permission_basis="public_domain", category=category)


def _words(n):
    return ("word " * n).strip()


def _make_article(session, source, title, url, *, content_mode="B",
                  status="extracted", body=None, summary=None,
                  published_at=None):
    article = Article(
        source_id=source.id, canonical_url=url, normalized_url=url,
        original_url=url, slug=make_slug(title, url), title=title,
        fingerprint=exact_fingerprint(url, title),
        public_id=uuid.uuid4().hex,
        processing_status=status, content_mode=content_mode,
        summary=summary, body_text=body,
        word_count=len((body or "").split()),
        published_at=published_at,
        permission_full_text=bool(source.permission_full_text),
        permission_images=bool(source.permission_images))
    session.add(article)
    session.flush()
    session.add(ArticleMetadata(article_id=article.id))
    session.flush()
    return article


def _make_image(session, article, url, width, height, local_path=None):
    image = Image(url=url, width=width, height=height,
                  permission_status="public_domain",
                  local_path=local_path, source_id=article.source_id)
    session.add(image)
    session.flush()
    session.add(ArticleImage(article_id=article.id, image_id=image.id,
                             role="hero", position=0))
    session.flush()
    return image


def _make_jpeg(path, width, height):
    img = PILImage.new("RGB", (width, height), color=(200, 30, 30))
    img.save(path, format="JPEG")
    return path


def _publishable_mode_a(session, source, title, url, images_dir):
    """A Mode A article with a 300-word body and a stored HD image."""
    article = _make_article(session, source, title, url,
                            content_mode="A", body=_words(300))
    image_file = _make_jpeg(images_dir / f"{article.slug}.jpg", 1200, 675)
    _make_image(session, article, f"{url}.jpg", 1200, 675,
                local_path=str(image_file))
    return article


def _publish_committed(db_path, article_id, now=None,
                       site_root=SITE_URL):
    """Publish one article in a fresh (committed) session; returns
    (result, fresh-article-dict). Setup must already be committed."""
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            article = session.get(Article, article_id)
            source = session.get(Source, article.source_id)
            result = publish_article(article, source, session,
                                     site_root=site_root,
                                     settings=SETTINGS, now=now)
            return result
    finally:
        engine.dispose()


def _set_feed_image(session, article, image_url):
    """Store the feed image URL the way discovery does
    (metadata.extra['image_url'])."""
    metadata = session.query(ArticleMetadata).filter(
        ArticleMetadata.article_id == article.id).first()
    metadata.extra = dict(metadata.extra or {}, image_url=image_url)
    session.flush()


def _bbc_item(link, title="Energy framework reshapes security",
              description=LONG_EXCERPT, image_url=FEED_IMAGE,
              categories=("Technology",)):
    return {
        "guid": f"bbc-{abs(hash(link)) % 10 ** 8}",
        "title": title,
        "link": link,
        "description": description,
        "published_at": datetime(2026, 11, 30, 5, 0,
                                 tzinfo=timezone.utc),
        "categories": list(categories),
        "image_url": image_url,
    }


# ---------------------------------------------------------------------------
# T18.1 — discovery fast path
# ---------------------------------------------------------------------------

def test_t18_1_discovery_mode_b_fast_path(tmp_path):
    db_path = _migrated_db(tmp_path)
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            source = _make_source(session, "bbc-news", category="world")
            session.commit()
        with get_session(engine) as session:
            source = session.query(Source).filter_by(
                slug="bbc-news").one()
            result = discover(
                _bbc_item("https://example.com/bbc/energy"), source,
                session,
                now=datetime(2026, 11, 30, 5, 5, tzinfo=timezone.utc))
            assert result["outcome"] == "new", result
            assert result["is_new"] is True
            # No extract job: the article is complete from the feed.
            assert result["job"] is None, result
            article = result["article"]
            assert article.content_mode == "B"
            assert article.processing_status == "extracted"
            assert article.body_text is None
            assert article.word_count == 0
            # The excerpt is the feed description, capped at 200 chars
            # (199 chars + ellipsis).
            assert article.summary is not None
            assert len(article.summary) == MAX_EXCERPT_CHARS
            assert article.summary.endswith("…")
            assert article.summary.startswith(LONG_EXCERPT[:100])
            metadata = session.query(ArticleMetadata).filter(
                ArticleMetadata.article_id == article.id).one()
            assert (metadata.extra or {}).get("image_url") == FEED_IMAGE
            # No extract job row exists for this article.
            jobs = session.query(ProcessingJob).filter(
                ProcessingJob.job_type == "extract").all()
            assert jobs == []
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T18.2 — feed_monitor job counts
# ---------------------------------------------------------------------------

def test_t18_2_feed_monitor_no_jobs_for_mode_b(tmp_path):
    db_path = _migrated_db(tmp_path)
    now = datetime(2026, 11, 30, 5, 5, tzinfo=timezone.utc)
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            bbc = _make_source(session, "bbc-news", category="world")
            gov = _make_source(session, "gov-wire", full_text=True,
                               images=True, category="world")
            session.commit()
        with get_session(engine) as session:
            bbc = session.query(Source).filter_by(slug="bbc-news").one()
            gov = session.query(Source).filter_by(slug="gov-wire").one()
            item_b = FeedItem(
                guid="bbc-1", title="Energy framework reshapes security",
                link="https://example.com/bbc/energy",
                description=LONG_EXCERPT, published_at=now,
                categories=["Technology"], image_url=FEED_IMAGE)
            new_b, jobs_b, skipped_b = _insert_new_items(
                session, bbc, [item_b], now, dry_run=False,
                settings=SETTINGS)
            assert (new_b, jobs_b, skipped_b) == (1, 0, 0), (
                "Mode B inserts the article but enqueues no job")
            item_a = FeedItem(
                guid="gov-1", title="Agency publishes new guidance",
                link="https://example.com/gov/guidance",
                description="The agency published new guidance today.",
                published_at=now, categories=["Politics"])
            new_a, jobs_a, skipped_a = _insert_new_items(
                session, gov, [item_a], now, dry_run=False,
                settings=SETTINGS)
            assert (new_a, jobs_a, skipped_a) == (1, 1, 0), (
                "Mode A still enqueues its extract job")
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T18.3 — publish gate
# ---------------------------------------------------------------------------

def test_t18_3_publish_gate_mode_b(tmp_path):
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "bbc-news")
        with_excerpt = _make_article(
            session, source, "Story with excerpt",
            "https://example.com/bbc/one", summary="Feed excerpt here.")
        without = _make_article(
            session, source, "Story without excerpt",
            "https://example.com/bbc/two", summary=None)
        session.commit()
        assert publish_gate(with_excerpt, session, SETTINGS) is None
        refused = publish_gate(without, session, SETTINGS)
        assert refused is not None
        assert refused["status"] == "refused"
        assert refused["reason"] == "mode_b_missing_excerpt"


# ---------------------------------------------------------------------------
# T18.4 — publish_article
# ---------------------------------------------------------------------------

def test_t18_4_publish_article_mode_b(tmp_path):
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "bbc-news")
        with_image = _make_article(
            session, source, "Story with a feed image",
            "https://example.com/bbc/img", summary="Feed excerpt here.")
        _set_feed_image(session, with_image, FEED_IMAGE)
        without_image = _make_article(
            session, source, "Story without a feed image",
            "https://example.com/bbc/noimg",
            summary="Feed excerpt here.")
        session.commit()
    result = _publish_committed(db_path, with_image.id)
    assert result["status"] == "published", result
    assert result["mode"] == "B"
    assert result["has_image"] is True, result
    assert result["featured_image"] == FEED_IMAGE, result
    result = _publish_committed(db_path, without_image.id)
    assert result["status"] == "published", result
    assert result["has_image"] is False, result
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            for article_id in (with_image.id, without_image.id):
                article = session.get(Article, article_id)
                assert article.processing_status == "published"
                assert article.published_url is not None
                assert article.body_text is None
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T18.5 — publish_ready
# ---------------------------------------------------------------------------

def test_t18_5_publish_ready_mode_b_alongside_mode_a(tmp_path):
    db_path = _migrated_db(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    with _session(db_path) as session:
        source = _make_source(session, "gov", full_text=True, images=True)
        good_a = _publishable_mode_a(
            session, source, "Good story",
            "https://example.com/good", images_dir)
        good_b = _make_article(
            session, source, "Excerpt story",
            "https://example.com/b", summary="Feed excerpt here.")
        no_excerpt_b = _make_article(
            session, source, "No excerpt story",
            "https://example.com/noexcerpt", summary=None)
        session.commit()
    summary = pr_mod.publish_ready(db_path, tmp_path / "dist", limit=20,
                                   site_url=SITE_URL, settings=SETTINGS)
    assert summary["published"] == 2, summary
    assert summary["failed"] == 0, summary
    assert summary["refused"] == 0, summary
    assert summary["skipped_no_excerpt"] == 1, summary
    published_ids = {r["article_id"] for r in summary["results"]}
    assert published_ids == {good_a.id, good_b.id}, summary
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            assert session.get(Article, good_a.id).processing_status == "published"
            assert session.get(Article, good_b.id).processing_status == "published"
            assert session.get(Article, no_excerpt_b.id).processing_status == "extracted"
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T18.6 — verify_published_articles
# ---------------------------------------------------------------------------

def test_t18_6_verify_published_articles_mode_b(tmp_path):
    with_excerpt = {
        "slug": "with-excerpt", "mode": "B", "summary": "Feed excerpt.",
        "body_text": None, "image": None,
    }
    clean = verify_published_articles([with_excerpt], SETTINGS, {})
    assert clean == [], clean
    without = {
        "slug": "without-excerpt", "mode": "B", "summary": None,
        "body_text": None, "image": None,
    }
    offenders = verify_published_articles([without], SETTINGS, {})
    assert len(offenders) == 1
    assert offenders[0]["slug"] == "without-excerpt"
    assert offenders[0]["mode"] == "B"


# ---------------------------------------------------------------------------
# T18.7 — sitegen newsroom story
# ---------------------------------------------------------------------------

def test_t18_7_newsroom_mode_b_story(tmp_path):
    db_path = _migrated_db(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    with _session(db_path) as session:
        source = _make_source(session, "bbc-news")
        mode_b = _make_article(
            session, source, "Energy framework reshapes security",
            "https://example.com/bbc/energy",
            summary="Ministers say the new framework will reshape "
                    "energy security.")
        _set_feed_image(session, mode_b, FEED_IMAGE)
        gov = _make_source(session, "gov", full_text=True, images=True)
        mode_a = _publishable_mode_a(
            session, gov, "Agency publishes new guidance",
            "https://example.com/gov/guidance", images_dir)
        session.commit()
    _publish_committed(db_path, mode_b.id)
    _publish_committed(db_path, mode_a.id)
    out_dir = tmp_path / "dist"
    build_site(db_path, out_dir, site_url=SITE_URL, brand="USNews7",
               settings=SETTINGS)
    newsroom = json.loads(
        (out_dir / "data" / "newsroom.json").read_text(encoding="utf-8"))
    assert len(newsroom["stories"]) == 2, newsroom
    story_b = next(s for s in newsroom["stories"]
                   if s["mode"] == "B")
    assert story_b["title"] == "Energy framework reshapes security"
    # The body IS the excerpt — and nothing else.
    assert story_b["body"] == ["Ministers say the new framework will "
                               "reshape energy security."]
    assert story_b["dek"] == story_b["body"][0]
    assert story_b["summary"] == []
    assert story_b["image"] == FEED_IMAGE
    assert "origin" not in story_b
    assert story_b["author"] == "usnews7-newsroom"
    assert story_b["readMins"] == 1
    # build_site already ran verify_newsroom on the generated file
    # (it raises SiteGateError on any offender) — a successful
    # build IS the gate passing for both the Mode B story (remote
    # image) and the Mode A story (stored HD image). The direct
    # verify_newsroom cases (no image, local image, empty body)
    # are covered in test_t18_7b below.


def _mode_b_story(slug, body, image):
    return {
        "id": slug, "title": "Energy framework reshapes security",
        "dek": "Ministers say the new framework will reshape "
               "energy security.",
        "body": body, "summary": [], "image": image,
        "published": "2026-11-30T05:00:00+00:00", "topics": [],
        "mode": "B",
        "author": "usnews7-newsroom", "readMins": 1,
    }


def test_t18_7b_verify_newsroom_mode_b():
    """T18.7b: verify_newsroom passes a Mode B story with a remote
    feed image and one with no image; it flags a Mode B story whose
    image is a local /images/ path (a Mode B story borrowing a
    stored file) and one whose body (the excerpt) is empty."""
    articles = [{"slug": "b-story", "mode": "B"},
                {"slug": "b-noimg", "mode": "B"}]
    newsroom = {
        "stories": [_mode_b_story("b-story", ["Feed excerpt here."],
                                  FEED_IMAGE),
                    _mode_b_story("b-noimg", ["Feed excerpt here."],
                                  None)],
        "authors": {}, "live": [], "liveQueued": [], "ticker": [],
    }
    assert verify_newsroom(newsroom, articles, SETTINGS, {}) == []
    local_image = {
        "stories": [_mode_b_story("b-story", ["Feed excerpt here."],
                                  "/images/hero.jpg")],
        "authors": {}, "live": [], "liveQueued": [], "ticker": [],
    }
    offenders = verify_newsroom(local_image, articles[:1], SETTINGS, {})
    assert len(offenders) == 1
    assert "not a remote URL" in offenders[0]["missing"][0]
    empty_body = {
        "stories": [_mode_b_story("b-story", [], FEED_IMAGE)],
        "authors": {}, "live": [], "liveQueued": [], "ticker": [],
    }
    offenders = verify_newsroom(empty_body, articles[:1], SETTINGS, {})
    assert len(offenders) == 1
    assert "excerpt missing" in offenders[0]["missing"][0]


# ---------------------------------------------------------------------------
# T18.8 — build_live_newsroom filtering
# ---------------------------------------------------------------------------

def test_t18_8_build_live_newsroom_filtering(tmp_path):
    db_path = _migrated_db(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    deploy_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    before = datetime(2025, 12, 1, 12, 0, tzinfo=timezone.utc)
    after = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    with _session(db_path) as session:
        bbc = _make_source(session, "bbc-news")
        fresh_b = _make_article(
            session, bbc, "Fresh BBC story",
            "https://example.com/bbc/fresh",
            summary="Fresh excerpt from the BBC feed.")
        _set_feed_image(session, fresh_b, FEED_IMAGE)
        gov = _make_source(session, "gov", full_text=True, images=True)
        old_a = _publishable_mode_a(
            session, gov, "Old agency story",
            "https://example.com/gov/old", images_dir)
        fresh_a = _publishable_mode_a(
            session, gov, "Fresh agency story",
            "https://example.com/gov/fresh", images_dir)
        session.commit()
    _publish_committed(db_path, fresh_b.id, now=after)
    _publish_committed(db_path, old_a.id, now=before)
    _publish_committed(db_path, fresh_a.id, now=after)
    # The last deploy ran between the two Mode A publishes.
    (tmp_path / "last_deploy.json").write_text(
        json.dumps({"deployed_at": deploy_at.isoformat()}),
        encoding="utf-8")
    out_dir = tmp_path / "dist"
    live_path = tmp_path / "live_newsroom.json"
    stats = build_site(db_path, out_dir, site_url=SITE_URL,
                       brand="USNews7", settings=SETTINGS,
                       live_json_path=live_path)
    assert stats["articles"] == 3, stats
    dist = json.loads(
        (out_dir / "data" / "newsroom.json").read_text(encoding="utf-8"))
    assert len(dist["stories"]) == 3
    live = json.loads(live_path.read_text(encoding="utf-8"))
    kept_titles = {s["title"] for s in live["stories"]}
    # Mode B is always live-safe (even published after the deploy);
    # Mode A only when published before the last deploy.
    assert kept_titles == {"Fresh BBC story", "Old agency story"}, live
    assert "Fresh agency story" not in kept_titles
    assert {item["text"] for item in live["live"]} == kept_titles
    assert {item["text"] for item in live["ticker"]} == kept_titles
    # Live updates carry their article id so the frontend can link
    # each item to its article page (owner order 2026-11-30).
    assert {item["story"] for item in live["live"]} == {
        s["id"] for s in live["stories"]}
    # The same filter, called directly: with no deploy at all, only
    # Mode B is live-safe.
    assert {s["title"] for s in
            build_live_newsroom(dist, None)["stories"]} == {
        "Fresh BBC story"}


# ---------------------------------------------------------------------------
# T18.9 — classifier from title + excerpt (no body)
# ---------------------------------------------------------------------------

def test_t18_9_classifier_mode_b_title_and_excerpt():
    tech = classify({
        "title": "New AI chip promises faster phones",
        "summary": "The chipmaker says its latest processor doubles "
                   "on-device AI speed while using less power.",
        "body_text": None, "feed_categories": ["Technology"],
        "category": "world"})
    assert tech["section"] == "tech", tech
    conflict = classify({
        "title": "Iran and US hold indirect nuclear talks",
        "summary": "Iran and the United States resumed indirect "
                   "talks over the nuclear programme in Geneva.",
        "body_text": None, "feed_categories": [],
        "category": "world"})
    assert "iran-us" in conflict["topics"], conflict
