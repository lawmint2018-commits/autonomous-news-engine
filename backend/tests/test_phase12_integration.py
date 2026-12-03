"""Phase 12 integration tests (spec section 28 integration points).

  T12.13 real feed connections (live subset of verified feeds)
  T12.14 DB persistence across a process restart (write, close,
         reopen, read back)
  T12.15 article extraction, live (2 public-domain URLs)
  T12.16 image metadata retrieval, live (2 images)
  T12.17 queue processing (real ``run_jobs`` on a scratch DB)
  T12.18 publishing integration (real ``publish_ready`` + sitegen on
         a scratch DB)
  T12.19 update synchronization (stub feed changes between two
         fetches — see the test docstring for what the system does
         and does not do today)
  T12.20 ``run_cycle`` dry-run against the LIVE database writes
         nothing (counts + sha256 unchanged)

T12.13 / T12.15 / T12.16 / T12.17 / T12.18 are LIVE: they fetch real
feeds and pages, so they only run when ``ANE_RUN_LIVE=1`` is set;
otherwise they skip (a skip is not a pass). T12.14 / T12.19 / T12.20
run offline except T12.20's single dry-run fetch, which is also
gated on ``ANE_RUN_LIVE=1``. All scratch databases live under
``tmp_path``; the live ``data/ane.db`` is only ever opened read-only
by T12.20's dry-run path (which writes nothing).
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from backend.app import migrate as migrate_mod
from backend.app.config import load_settings
from backend.app.database import get_engine, get_session
from backend.app.models import (
    Article,
    ArticleVersion,
    ProcessingJob,
    PublicationLog,
    Source,
)
from backend.app.services import article_extractor as extractor_svc
from backend.app.services.article_discovery import discover
from backend.app.services.extraction import extract_url
from backend.app.services.feed_fetcher import FeedFetcher
from backend.app.services.feed_monitor import run_cycle
from backend.app.services.feed_parser import parse_feed
from backend.app.services.image_validator import validate_image
from backend.app.services.source_manager import add_source
from backend.app.sitegen.build import build_site
from backend.app.workers import publish_ready as pr_mod
from backend.app.workers import run_jobs as rj_mod

PROJECT_ROOT = Path(__file__).resolve().parents[2]
LIVE_DB = PROJECT_ROOT / "data" / "ane.db"
LIVE = os.environ.get("ANE_RUN_LIVE") == "1"
SETTINGS = load_settings(env={})

#: Live feeds for T12.13 (subset of the Phase 3 verified feeds).
LIVE_FEEDS = [
    ("white-house", "https://www.whitehouse.gov/news/feed/"),
    ("nasa-breaking-news", "https://www.nasa.gov/rss/dyn/breaking_news.rss"),
    ("bbc-news", "https://feeds.bbci.co.uk/news/rss.xml"),
    ("guardian-world", "https://www.theguardian.com/world/rss"),
    ("npr-news", "https://feeds.npr.org/1001/rss.xml"),
]

#: Live public-domain article URLs for T12.15 (both verified live
#: 2026-11-29; the NASA one is the current APOD in the live feed).
PD_URLS = [
    ("white-house",
     "https://www.whitehouse.gov/releases/2026/11/"
     "president-trump-unleashes-whole-of-government-effort-to-protect-"
     "americas-critical-infrastructure/"),
    ("nasa-breaking-news",
     "https://science.nasa.gov/image-article/"
     "apod-2026-november-29-barnard-68-dark-molecular-cloud/"),
]

#: Live images for T12.16 (both validated live 2026-11-29).
LIVE_IMAGES = [
    ("white-house-og",
     "https://www.whitehouse.gov/wp-content/uploads/2025/03/"
     "WH47-Social-Share-Card.jpg", 1200, 628, "jpeg"),
    ("bbc-ichef",
     "https://ichef.bbci.co.uk/ace/standard/240/cpsprodpb/5225/live/"
     "e1674410-ebe7-11f1-8b3e-2f7fe53d3e04.png", 240, 134, "png"),
]


def _live_required():
    if not LIVE:
        pytest.skip("live test: set ANE_RUN_LIVE=1 to run against real feeds")


def _migrated_db(tmp_path, name="test.db"):
    db_path = tmp_path / name
    migrate_mod.migrate(db_path)
    return db_path


def _add_source(session, slug, feed_url, full_text=False):
    return add_source(
        session, name=slug.replace("-", " ").title(), slug=slug,
        feed_url=feed_url, site_url="https://example.com/",
        permission_full_text=full_text, permission_images=full_text,
        permission_basis="public_domain" if full_text else "terms",
        permission_notes="")


def _add_article(session, source, url, title="Test article",
                 status="discovered", mode="B"):
    from backend.app.services.article_discovery import make_slug
    from backend.app.services.fingerprints import exact_fingerprint
    from backend.app.services.url_normalizer import normalized_url
    canonical = normalized_url(url)
    article = Article(
        source_id=source.id, canonical_url=canonical,
        normalized_url=canonical, original_url=url,
        slug=make_slug(title, canonical), title=title,
        fingerprint=exact_fingerprint(canonical, title),
        processing_status=status, content_mode=mode,
        summary="A short excerpt for testing.")
    session.add(article)
    session.flush()
    return article


# ---------------------------------------------------------------------------
# T12.13 — real feed connections
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("slug,feed_url", LIVE_FEEDS)
def test_real_feed_connections(slug, feed_url):
    """T12.13 — each verified feed answers live (HTTP 200) with
    parseable items."""
    _live_required()
    with FeedFetcher(SETTINGS) as fetcher:
        result = fetcher.fetch(feed_url)
    assert result.http_status == 200, f"{slug}: {result.error}"
    assert result.content, f"{slug}: empty body"
    parsed = parse_feed(result.content)
    assert len(parsed.items) >= 1, f"{slug}: no items parsed"
    assert all(item.link for item in parsed.items), f"{slug}: item w/o link"
    print(f"{slug}: HTTP 200, {len(parsed.items)} items, "
          f"first={parsed.items[0].title[:80]!r}")


# ---------------------------------------------------------------------------
# T12.14 — DB persistence across a process restart
# ---------------------------------------------------------------------------

def test_db_persistence_across_restart(tmp_path):
    """T12.14 — write an article + job, close the engine (process
    restart), reopen with a fresh engine, read the same rows back;
    integrity check passes."""
    db_path = _migrated_db(tmp_path)
    engine = get_engine(SETTINGS, db_path=db_path)
    with get_session(engine) as session:
        source = _add_source(session, "persist-source",
                             "https://example.com/feed.xml")
        article = _add_article(session, source,
                               "https://example.com/persist")
        article.body_text = "Persistent body text."
        from backend.app.services.queue_manager import enqueue
        job = enqueue(session, article.id, source.id, "extract")
        article_id, job_id, source_id = article.id, job.id, source.id
        title = article.title
    engine.dispose()
    # Simulate the restart: a brand-new engine, new connections.
    engine2 = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine2) as session:
            article = session.get(Article, article_id)
            assert article is not None
            assert article.title == title
            assert article.body_text == "Persistent body text."
            assert article.processing_status == "discovered"
            job = session.get(ProcessingJob, job_id)
            assert job is not None and job.status == "pending"
            assert (job.payload or {}).get("article_id") == article_id
            assert session.get(Source, source_id) is not None
        import sqlite3
        raw = sqlite3.connect(str(db_path))
        try:
            assert raw.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert raw.execute(
                "PRAGMA foreign_key_check").fetchall() == []
        finally:
            raw.close()
    finally:
        engine2.dispose()


# ---------------------------------------------------------------------------
# T12.15 — article extraction, live (2 PD URLs)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("slug,url", PD_URLS)
def test_article_extraction_live(tmp_path, slug, url):
    """T12.15 — real extraction of a public-domain article through
    the full service (ladder + permission mode): body stored,
    >= 200 words, one version row."""
    _live_required()
    db_path = _migrated_db(tmp_path)
    settings = replace(SETTINGS, images_dir=tmp_path / "images")
    engine = get_engine(settings, db_path=db_path)
    with get_session(engine) as session:
        source = _add_source(session, slug, "https://example.com/feed.xml",
                             full_text=True)
        article = _add_article(session, source, url, title="Live PD article",
                               mode="A")
        article_id = article.id
    engine.dispose()
    extractor_svc.reset_jina_budget()
    engine = get_engine(settings, db_path=db_path)
    try:
        with get_session(engine) as session:
            article = session.get(Article, article_id)
            source = session.get(Source, article.source_id)
            result = extractor_svc.extract_article(
                article, source, session, settings=settings)
    finally:
        engine.dispose()
    assert result["status"] == "extracted", result
    assert result["words"] >= 200, result
    assert result["mode"] == "A"
    assert result["fetch_status"] == 200
    engine = get_engine(settings, db_path=db_path)
    try:
        with get_session(engine) as session:
            article = session.get(Article, article_id)
            assert article.processing_status == "extracted"
            assert article.body_text and len(article.body_text.split()) >= 200
            assert article.content_hash
            versions = session.query(ArticleVersion).filter(
                ArticleVersion.article_id == article_id).all()
            assert len(versions) == 1
            assert versions[0].version_number == 1
            assert versions[0].body_text == article.body_text
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T12.16 — image metadata retrieval, live (2 images)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name,url,width,height,fmt", LIVE_IMAGES)
def test_image_metadata_live(name, url, width, height, fmt):
    """T12.16 — real image fetch + measurement: dimensions are
    Pillow-measured (never trusted from the source), format and
    sha256 recorded."""
    _live_required()
    result = validate_image(url, settings=SETTINGS)
    assert result["ok"] is True, result
    assert result["width"] == width, result
    assert result["height"] == height, result
    assert result["format"] == fmt, result
    assert result["bytes"] > 0
    assert result["sha256"] and len(result["sha256"]) == 64


# ---------------------------------------------------------------------------
# T12.17 — queue processing (real run_jobs, scratch DB)
# ---------------------------------------------------------------------------

def test_queue_processing_real_run_jobs(tmp_path):
    """T12.17 — a real extract job for a live BBC article runs
    through the real worker: claimed, extracted (Mode B: excerpt
    only, no body), completed with an attempt row."""
    _live_required()
    db_path = _migrated_db(tmp_path)
    engine = get_engine(SETTINGS, db_path=db_path)
    with get_session(engine) as session:
        source = _add_source(session, "bbc-news",
                             "https://feeds.bbci.co.uk/news/rss.xml")
        source_id = source.id
    engine.dispose()
    # Discover one real BBC item live, then run the real worker.
    with FeedFetcher(SETTINGS) as fetcher:
        fetched = fetcher.fetch("https://feeds.bbci.co.uk/news/rss.xml")
    assert fetched.http_status == 200
    parsed = parse_feed(fetched.content)
    assert len(parsed.items) >= 1
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            source = session.get(Source, source_id)
            outcome = discover(parsed.items[0], source, session)
            assert outcome["outcome"] == "new", outcome
            article_id = outcome["article"].id
            job_id = outcome["job"].id
        summary = rj_mod.run_worker(engine, SETTINGS,
                                    worker_id="phase12-integration",
                                    max_jobs=5, max_seconds=120)
    finally:
        engine.dispose()
    assert summary["recovered"] == 0
    assert summary["claimed"] == 1, summary
    assert summary["completed"] == 1, summary
    assert summary["failed"] == 0, summary
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            job = session.get(ProcessingJob, job_id)
            assert job.status == "completed"
            assert job.attempts == 1
            assert (job.result or {}).get("mode") == "B"
            article = session.get(Article, article_id)
            assert article.processing_status == "extracted"
            assert article.body_text is None  # Mode B: no body stored
            assert article.summary  # excerpt kept
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T12.18 — publishing integration (real publish_ready + sitegen)
# ---------------------------------------------------------------------------

def test_publishing_integration(tmp_path):
    """T12.18 — a live-extracted White House article is published
    by the real ``publish_ready`` worker and rendered by the real
    site generator: page, sitemap entry, feed item and publication
    log all exist and agree."""
    _live_required()
    db_path = _migrated_db(tmp_path)
    settings = replace(SETTINGS, images_dir=tmp_path / "images")
    out_dir = tmp_path / "dist"
    engine = get_engine(settings, db_path=db_path)
    with get_session(engine) as session:
        source = _add_source(session, "white-house",
                             "https://www.whitehouse.gov/news/feed/",
                             full_text=True)
        article = _add_article(
            session, source, PD_URLS[0][1],
            title="President Trump Unleashes Whole-of-Government Effort "
                  "to Protect America's Critical Infrastructure",
            mode="A")
        article_id = article.id
    engine.dispose()
    extractor_svc.reset_jina_budget()
    engine = get_engine(settings, db_path=db_path)
    try:
        with get_session(engine) as session:
            article = session.get(Article, article_id)
            source = session.get(Source, article.source_id)
            result = extractor_svc.extract_article(
                article, source, session, settings=settings)
    finally:
        engine.dispose()
    assert result["status"] == "extracted", result
    summary = pr_mod.publish_ready(db_path, out_dir, limit=20,
                                   site_url="https://usnews7.com",
                                   settings=settings)
    assert summary["published"] == 1, summary
    assert summary["failed"] == 0
    stats = build_site(db_path, out_dir, site_url="https://usnews7.com",
                       brand="USNews7", settings=settings)
    assert stats["articles"] == 1
    assert stats["sitemap_entries"] >= 2
    assert stats["feed_items"] == 1
    url = summary["results"][0]["url"]
    slug = summary["results"][0]["slug"]
    # The article URL is a full static page (P0 indexing fix,
    # 2026-12-01): the full body + hero image + self-canonical live
    # on the page itself, and in newsroom.json for the SPA.
    page = out_dir / "article" / slug / "index.html"
    assert page.is_file()
    html = page.read_text(encoding="utf-8")
    assert "http-equiv=\"refresh\"" not in html
    assert (f'<link rel="canonical" href="https://usnews7.com/article/'
            f'{slug}/">') in html
    assert "<script type=\"application/ld+json\">" in html
    assert '"@type": "NewsArticle"' in html
    # Design/layout L-12: the reader dock is real client-side
    # tools now, not a link to the SPA story anchor.
    assert 'data-dock-action="share"' in html
    assert 'href="/#story-' not in html
    newsroom = json.loads((out_dir / "data" / "newsroom.json").read_text(
        encoding="utf-8"))
    assert len(newsroom["stories"]) == 1
    story = newsroom["stories"][0]
    assert "President Trump Unleashes" in story["title"]
    assert story["origin"]["source"] == "White House"
    assert story["origin"]["url"] == PD_URLS[0][1]
    assert story["image"] is not None
    assert story["image"].startswith("/images/")
    assert (out_dir / story["image"].lstrip("/")).is_file()
    sitemap = (out_dir / "sitemap.xml").read_text(encoding="utf-8")
    assert url in sitemap
    feed = (out_dir / "feed.xml").read_text(encoding="utf-8")
    assert "President Trump Unleashes" in feed
    engine = get_engine(settings, db_path=db_path)
    try:
        with get_session(engine) as session:
            article = session.get(Article, article_id)
            assert article.processing_status == "published"
            assert article.published_url == url
            logs = session.query(PublicationLog).filter(
                PublicationLog.article_id == article_id).all()
            assert len(logs) == 1
            assert logs[0].action == "published"
            assert logs[0].destination == url
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T12.19 — update synchronization (stub feed, two fetches)
# ---------------------------------------------------------------------------

def _stub_rss(title, body_hint, url="https://example.com/story-one"):
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Stub Feed</title>
<item><title>{title}</title>
<link>{url}</link><guid>{url}</guid>
<description>{body_hint}</description>
<pubDate>Sun, 29 Nov 2026 10:00:00 GMT</pubDate></item>
</channel></rss>""".encode()


def test_update_synchronization(tmp_path, monkeypatch):
    """T12.19 — a feed item re-fetched with a changed headline and
    body.

    ACTUAL BEHAVIOUR (asserted, not assumed): re-discovery of the
    same canonical URL with a changed headline returns
    ``updated_headline`` (Phase 12 fix F1 — this test documented the
    gap before the fix, when discovery returned ``exact_duplicate``
    and changed nothing): the stored headline IS updated, the change
    is versioned (version 1, extractor ``headline_update``), and no
    new job is enqueued.

    What also works, and is asserted here: re-extracting the article
    with changed page content stores the new body as a later version
    while the original body is preserved, and the content hash
    changes. The version sequence is [1 headline_update, 2 body v1,
    3 body v2].
    """
    db_path = _migrated_db(tmp_path)
    engine = get_engine(SETTINGS, db_path=db_path)
    with get_session(engine) as session:
        source = _add_source(session, "update-source",
                             "https://example.com/feed.xml",
                             full_text=True)
        source_id = source.id
    engine.dispose()

    # Fetch 1: discover the original item.
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            source = session.get(Source, source_id)
            first = parse_feed(_stub_rss(
                "Original headline", "Original description.")).items[0]
            outcome = discover(first, source, session)
            assert outcome["outcome"] == "new"
            article_id = outcome["article"].id
            assert session.query(ProcessingJob).count() == 1
    finally:
        engine.dispose()

    # Fetch 2 (changed headline + body): discovery updates the
    # headline with a version row (Phase 12 fix F1) and enqueues no
    # new job.
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            source = session.get(Source, source_id)
            changed = parse_feed(_stub_rss(
                "UPDATED headline: story develops",
                "Updated description with new facts.")).items[0]
            outcome2 = discover(changed, source, session)
            assert outcome2["outcome"] == "updated_headline", outcome2
            assert outcome2["article"].id == article_id
            assert outcome2["job"] is None
            article = session.get(Article, article_id)
            assert article.title == "UPDATED headline: story develops"
            assert session.query(Article).count() == 1
            assert session.query(ProcessingJob).count() == 1
            versions = session.query(ArticleVersion).filter(
                ArticleVersion.article_id == article_id).all()
            assert len(versions) == 1
            assert versions[0].version_number == 1
            assert versions[0].extractor == "headline_update"
            assert versions[0].extraction_evidence == {
                "headline_update": True,
                "old_headline": "Original headline",
                "new_headline": "UPDATED headline: story develops",
            }
    finally:
        engine.dispose()

    # Re-extraction with changed page content: versioned body update.
    body_v1 = " ".join("Version one body sentence %d." % i
                       for i in range(1, 80))
    body_v2 = " ".join("Version two body sentence %d." % i
                       for i in range(1, 80))
    assert len(body_v1.split()) >= 200 and len(body_v2.split()) >= 200
    assert body_v1 != body_v2

    def _extract_v1(url, **kwargs):
        return {"text": body_v1, "words": len(body_v1.split()),
                "extractor": "trafilatura", "fetch_status": 200,
                "error": None, "image": None,
                "html": "<html><head></head><body></body></html>"}

    def _extract_v2(url, **kwargs):
        return {"text": body_v2, "words": len(body_v2.split()),
                "extractor": "trafilatura", "fetch_status": 200,
                "error": None, "image": None,
                "html": "<html><head></head><body></body></html>"}

    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        monkeypatch.setattr(extractor_svc, "extract_url", _extract_v1)
        extractor_svc.reset_jina_budget()
        with get_session(engine) as session:
            article = session.get(Article, article_id)
            source = session.get(Source, article.source_id)
            r1 = extractor_svc.extract_article(article, source, session,
                                               settings=SETTINGS)
            assert r1["status"] == "extracted", r1
            hash_v1 = article.content_hash
        monkeypatch.setattr(extractor_svc, "extract_url", _extract_v2)
        with get_session(engine) as session:
            article = session.get(Article, article_id)
            source = session.get(Source, article.source_id)
            r2 = extractor_svc.extract_article(article, source, session,
                                               settings=SETTINGS)
            assert r2["status"] == "extracted", r2
            hash_v2 = article.content_hash
        assert hash_v1 != hash_v2
        with get_session(engine) as session:
            article = session.get(Article, article_id)
            assert article.body_text == body_v2  # updated
            versions = session.query(ArticleVersion).filter(
                ArticleVersion.article_id == article_id).order_by(
                ArticleVersion.version_number).all()
            assert [v.version_number for v in versions] == [1, 2, 3]
            assert versions[0].extractor == "headline_update"
            assert versions[0].body_text is None  # not yet extracted
            assert versions[1].body_text == body_v1  # original preserved
            assert versions[2].body_text == body_v2
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T12.20 — run_cycle dry-run against the LIVE database
# ---------------------------------------------------------------------------

def test_run_cycle_dry_run_live_db_writes_nothing():
    """T12.20 — the real ``run_cycle`` dry-run path against the live
    ``data/ane.db``: it fetches one due feed live and writes nothing
    (article/job/check counts and the file sha256 are identical
    before and after)."""
    _live_required()
    assert LIVE_DB.is_file(), "live DB missing"
    before_sha = hashlib.sha256(LIVE_DB.read_bytes()).hexdigest()
    settings = load_settings(env={})
    from backend.app.models import SourceCheck
    engine = get_engine(settings, db_path=LIVE_DB)
    try:
        with get_session(engine) as session:
            counts_before = {
                "articles": session.query(Article).count(),
                "jobs": session.query(ProcessingJob).count(),
                "checks": session.query(SourceCheck).count(),
            }
    finally:
        engine.dispose()
    engine = get_engine(settings, db_path=LIVE_DB)
    try:
        summary = run_cycle(engine=engine, settings=settings,
                            dry_run=True)
    finally:
        engine.dispose()
    assert summary["dry_run"] is True
    assert summary["sources_checked"] >= 1
    after_sha = hashlib.sha256(LIVE_DB.read_bytes()).hexdigest()
    assert after_sha == before_sha, "dry-run changed the live DB file"
    engine = get_engine(settings, db_path=LIVE_DB)
    try:
        with get_session(engine) as session:
            from backend.app.models import SourceCheck
            assert session.query(Article).count() == counts_before["articles"]
            assert session.query(ProcessingJob).count() == counts_before["jobs"]
            assert session.query(SourceCheck).count() == counts_before["checks"]
    finally:
        engine.dispose()
