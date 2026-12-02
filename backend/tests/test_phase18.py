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
* T18.7 — sitegen: a published Mode B story ships only as its
  rewritten full form (Mode R) — the excerpt alone no longer
  ships — with the stored feed image (Phase 26: no hotlink
  ships, ever), no key points, and passes verify_newsroom.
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


def _stored_feed_image(name, width=1200, height=675):
    """Write a real JPEG into the repo's storage/images (Phase 26:
    a Mode R feed image is stored, never hotlinked) and return its
    repo-relative local_path. Also writes the ``-thumb`` sibling
    (Phase 26b: the lists pick the 400w thumb variant). The caller
    must delete BOTH files (``Path.unlink(missing_ok=True)``) when
    the test finishes."""
    path = PROJECT_ROOT / "storage" / "images" / name
    _make_jpeg(path, width, height)
    _make_jpeg(path.with_name(path.stem + "-thumb" + path.suffix),
               400, int(height * 400 / width))
    return f"storage/images/{name}"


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
    """T18.6 (rewritten 2026-12-01): a Mode B excerpt is NOT a body
    (owner order 2026-12-01), so a Mode B dict fails the gate
    whether or not it carries an excerpt — it ships only as its
    rewritten full form (Mode R)."""
    with_excerpt = {
        "slug": "with-excerpt", "mode": "B", "summary": "Feed excerpt.",
        "body_text": None, "image": None,
    }
    offenders = verify_published_articles([with_excerpt], SETTINGS, {})
    assert len(offenders) == 1
    assert offenders[0]["slug"] == "with-excerpt"
    assert "rewrite required" in offenders[0]["missing"][0]
    without = {
        "slug": "without-excerpt", "mode": "B", "summary": None,
        "body_text": None, "image": None,
    }
    offenders = verify_published_articles([without], SETTINGS, {})
    assert len(offenders) == 1
    assert offenders[0]["slug"] == "without-excerpt"
    assert offenders[0]["mode"] == "B"
    # The rewritten form passes: a 250-word rewrite with a stored
    # real photo (measured width >= 1000px, copied into dist/).
    rewritten = {
        "slug": "rewritten", "mode": "R",
        "rewrite_text": "First paragraph of the rewrite. " + _words(250),
        "image": {"local_path": "storage/images/r.jpg",
                  "width": 1200, "height": 675},
    }
    clean = verify_published_articles(
        [rewritten], SETTINGS, {"storage/images/r.jpg": "images/r.jpg"})
    assert clean == [], clean


# ---------------------------------------------------------------------------
# T18.7 — sitegen newsroom story
# ---------------------------------------------------------------------------

def test_t18_7_newsroom_mode_b_story(tmp_path):
    """T18.7 (rewritten 2026-12-01): a Mode B article ships only as
    its rewritten full form (Mode R) — the excerpt alone no longer
    ships. The story's body is the rewrite, its image the stored
    feed image (Phase 26: no hotlink ships, ever), and its dek is
    our own words (the first sentence of the rewrite)."""
    db_path = _migrated_db(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    feed_path = _stored_feed_image("rewrite-feed-test18.jpg")
    try:
        with _session(db_path) as session:
            source = _make_source(session, "bbc-news")
            mode_b = _make_article(
                session, source, "Energy framework reshapes security",
                "https://example.com/bbc/energy",
                summary="Ministers say the new framework will reshape "
                        "energy security.")
            _set_feed_image(session, mode_b, FEED_IMAGE)
            mode_b.rewrite_status = "done"
            mode_b.rewrite_text = (
                "Energy framework reshapes security\n\n"
                "Ministers say the new framework will reshape energy "
                "security. " + _words(250))
            mode_b.rewrite_image_kind = "feed"
            mode_b.rewrite_image_local_path = feed_path
            mode_b.rewrite_image_url = None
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
                       if s["mode"] == "R")
        assert story_b["title"] == "Energy framework reshapes security"
        # The body IS the rewrite — and nothing else.
        assert any("Ministers say the new framework will reshape "
                   "energy security." in block for block in story_b["body"])
        assert story_b["dek"].startswith(
            "Ministers say the new framework will reshape "
            "energy security.")
        assert isinstance(story_b["summary"], list)  # key points, if any,
        # are drawn from the rewrite (filler text yields none)
        assert story_b["image"].startswith(
            "https://raw.githubusercontent.com/")
        assert "rewrite-feed-test18.jpg" in story_b["image"]
        # Phase 26b: the list thumbnail is the raw-host thumb, not
        # a relative /images/ URL (a relative thumb only resolves
        # after the next deploy, so the lists showed grey boxes).
        assert story_b["imageThumb"].startswith(
            "https://raw.githubusercontent.com/")
        assert "rewrite-feed-test18-thumb.jpg" in story_b["imageThumb"]
        assert story_b["thumbWidth"] == 400
        assert "origin" not in story_b
        assert story_b["author"] == "usnews7-newsroom"
        assert story_b["readMins"] >= 1
        # build_site already ran verify_newsroom on the generated file
        # (it raises SiteGateError on any offender) — a successful
        # build IS the gate passing for both the Mode R story (stored
        # feed image) and the Mode A story (stored HD image). The
        # direct verify_newsroom cases (no image, local image,
        # excerpt body) are covered in test_t18_7b below.
    finally:
        for suffix in ("", "-thumb"):
            (PROJECT_ROOT / "storage" / "images"
             / f"rewrite-feed-test18{suffix}.jpg").unlink(missing_ok=True)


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


def _mode_r_story(slug, body, image, width=0):
    """A Mode R story: the rewritten full form of a Mode B article."""
    return {
        "id": slug, "title": "Energy framework reshapes security",
        "dek": "Ministers say the new framework will reshape "
               "energy security.",
        "body": body, "summary": ["Ministers say the new framework "
                                  "will reshape energy security."],
        "image": image, "imageWidth": width,
        "published": "2026-11-30T05:00:00+00:00", "topics": [],
        "mode": "R",
        "author": "usnews7-newsroom", "readMins": 2,
    }


def test_t18_7b_verify_newsroom_mode_b():
    """T18.7b (rewritten 2026-12-01): verify_newsroom passes a
    Mode R story with a stored feed image (Phase 26: no hotlink
    ships); it flags a Mode R story with a remote image, one with
    no image, and a Mode B story whose body is only the excerpt
    (an excerpt is not a body — the rewrite is required)."""
    stored = ("https://raw.githubusercontent.com/"
              "lawmint2018-commits/autonomous-news-engine/main/"
              "storage/images/rewrite-feed-test18.jpg")
    articles = [{"slug": "b-story", "mode": "R",
                 "image": {"local_path":
                           "storage/images/rewrite-feed-test18.jpg",
                           "width": 1200, "height": 675}},
                {"slug": "b-second", "mode": "R",
                 "image": {"local_path":
                           "storage/images/rewrite-feed-test18.jpg",
                           "width": 1200, "height": 675}}]
    newsroom = {
        "stories": [_mode_r_story("b-story", [_words(250)], stored, 1200),
                    _mode_r_story("b-second", [_words(250)], stored, 1200)],
        "authors": {}, "live": [], "liveQueued": [], "ticker": [],
    }
    assert verify_newsroom(newsroom, articles, SETTINGS, {}) == []
    remote = {
        "stories": [_mode_r_story("b-story", [_words(250)], FEED_IMAGE)],
        "authors": {}, "live": [], "liveQueued": [], "ticker": [],
    }
    offenders = verify_newsroom(remote, articles[:1], SETTINGS, {})
    assert len(offenders) == 1
    assert "not stored" in offenders[0]["missing"][0]
    no_image = {
        "stories": [_mode_r_story("b-story", [_words(250)], None)],
        "authors": {}, "live": [], "liveQueued": [], "ticker": [],
    }
    offenders = verify_newsroom(no_image, articles[:1], SETTINGS, {})
    assert len(offenders) == 1
    assert "no image URL" in offenders[0]["missing"][0]
    excerpt_body = {
        "stories": [_mode_b_story("b-story", ["Feed excerpt here."],
                                  FEED_IMAGE)],
        "authors": {}, "live": [], "liveQueued": [], "ticker": [],
    }
    offenders = verify_newsroom(
        excerpt_body, [{"slug": "b-story", "mode": "B"}], SETTINGS, {})
    assert len(offenders) == 1
    assert "rewrite required" in offenders[0]["missing"][0]
    empty_body = {
        "stories": [_mode_b_story("b-story", [], FEED_IMAGE)],
        "authors": {}, "live": [], "liveQueued": [], "ticker": [],
    }
    offenders = verify_newsroom(
        empty_body, [{"slug": "b-story", "mode": "B"}], SETTINGS, {})
    assert len(offenders) == 1
    assert "rewrite required" in offenders[0]["missing"][0]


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
    feed_path = _stored_feed_image("rewrite-feed-test18-live.jpg")
    try:
        with _session(db_path) as session:
            bbc = _make_source(session, "bbc-news")
            fresh_b = _make_article(
                session, bbc, "Fresh BBC story",
                "https://example.com/bbc/fresh",
                summary="Fresh excerpt from the BBC feed.")
            _set_feed_image(session, fresh_b, FEED_IMAGE)
            # Rewritten before publish (owner order 2026-12-01: the
            # excerpt alone no longer ships) — Mode R with the
            # stored feed image (Phase 26: no hotlink ships).
            fresh_b.rewrite_status = "done"
            fresh_b.rewrite_text = (
                "Fresh BBC story\n\n"
                "Fresh excerpt from the BBC feed. " + _words(250))
            fresh_b.rewrite_image_kind = "feed"
            fresh_b.rewrite_image_local_path = feed_path
            fresh_b.rewrite_image_url = None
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
        # Mode R is always live-safe (even published after the deploy);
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
        # Mode R (and Mode B, which no longer ships) is live-safe.
        assert {s["title"] for s in
                build_live_newsroom(dist, None)["stories"]} == {
            "Fresh BBC story"}
    finally:
        for suffix in ("", "-thumb"):
            (PROJECT_ROOT / "storage" / "images"
             / f"rewrite-feed-test18-live{suffix}.jpg"
             ).unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# T18.9 — classifier from title + excerpt (no body)
# ---------------------------------------------------------------------------

def test_t18_9_classifier_mode_b_title_and_excerpt():
    # Phase 31b: AI is its own section now, so an "AI chip" headline
    # files under AI (the title carries the bare word "AI" — the AI
    # beat override), not Tech. The test's intent is unchanged:
    # classification works from title + excerpt with no body.
    ai = classify({
        "title": "New AI chip promises faster phones",
        "summary": "The chipmaker says its latest processor doubles "
                   "on-device AI speed while using less power.",
        "body_text": None, "feed_categories": ["Technology"],
        "category": "world"})
    assert ai["section"] == "ai", ai
    conflict = classify({
        "title": "Iran and US hold indirect nuclear talks",
        "summary": "Iran and the United States resumed indirect "
                   "talks over the nuclear programme in Geneva.",
        "body_text": None, "feed_categories": [],
        "category": "world"})
    assert "iran-us" in conflict["topics"], conflict
