"""Phase 8 tests — automatic publishing (spec 18 + 19 + 20).

Test IDs (T8.x) match the Phase 8 report table. All tests are local:
no network calls; every database is a tmp file (migrated with
0001–0004); image files are Pillow-generated fixtures. The only use
of the production database is T8.25, which builds a site from a
COPY of ``data/ane.db`` (never the live file) and asserts only
counts read back from that copy.
"""

import json
import shutil
import subprocess
import sys
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PIL import Image as PILImage

from backend.app import migrate as migrate_mod
from backend.app.config import load_settings
from backend.app.database import get_engine, get_session
from backend.app.models import (
    Article,
    ArticleImage,
    ArticleMetadata,
    Image,
    PublicationLog,
    Source,
    Story,
    StoryArticle,
    SystemLog,
    Tag,
    ArticleTag,
)
from backend.app.services import publishing_engine as pub
from backend.app.services.article_discovery import make_slug
from backend.app.services.fingerprints import exact_fingerprint
from backend.app.services.slugify import MAX_SLUG_LENGTH, slugify, unique_slug
from backend.app.services.source_manager import add_source
from backend.app.sitegen.build import (
    SiteGateError,
    build_site,
    verify_published_articles,
)
from backend.app.sitegen.newsroom import verify_newsroom
from backend.app.workers import publish_ready as pr_mod

SETTINGS = load_settings(env={})
SITE_URL = "https://usnews7.com"
PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _migrated_db(tmp_path, name="test.db"):
    db_path = tmp_path / name
    migrate_mod.migrate(db_path)
    return db_path


def _session(db_path):
    return get_session(get_engine(SETTINGS, db_path=db_path))


def _make_source(session, slug, full_text=False, images=False,
                 basis="public_domain", publication_rules=None,
                 category="world"):
    return add_source(
        session, name=f"Source {slug}", slug=slug,
        feed_url=f"https://example.com/{slug}.xml",
        permission_full_text=full_text, permission_images=images,
        permission_basis=basis, publication_rules=publication_rules,
        category=category)


def _words(n):
    """Exactly n words of plain text."""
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


def _set_mode_c(session, article, status, summary_text=None):
    """Mark a Mode C article's summary pending/ready (both places
    Phase 5 writes the status)."""
    article.extraction_evidence = {"summary_status": status}
    metadata = session.query(ArticleMetadata).filter(
        ArticleMetadata.article_id == article.id).first()
    extra = dict(metadata.extra or {})
    extra["summary_status"] = status
    if summary_text is not None:
        extra["independent_summary"] = summary_text
    metadata.extra = extra
    session.flush()


def _make_image(session, article, url, width, height,
                local_path=None, credits=None):
    image = Image(url=url, width=width, height=height,
                  permission_status="public_domain",
                  local_path=local_path, credits=credits,
                  source_id=article.source_id)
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


def _publish_committed(db_path, article_id, site_root=SITE_URL):
    """Publish one article in a fresh (committed) session; returns
    (result, fresh-article-dict). Setup must already be committed."""
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            article = session.get(Article, article_id)
            source = session.get(Source, article.source_id)
            result = pub.publish_article(article, source, session,
                                         site_root=site_root,
                                         settings=SETTINGS)
            return result
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T8.1–T8.4 — slugify / unique_slug
# ---------------------------------------------------------------------------

def test_t8_1_slugify_basic_cases():
    assert slugify("Hello, World!") == "hello-world"
    assert slugify("Café au lait — résumé") == "cafe-au-lait-resume"
    assert slugify("  Spaces   and---dashes___here  ") == "spaces-and-dashes-here"
    assert slugify("UPPER case 123") == "upper-case-123"
    assert slugify("news: what happened? (update)") == "news-what-happened-update"
    assert slugify("naïve façade über") == "naive-facade-uber"


def test_t8_2_slugify_long_headline_cut_at_word_boundary():
    title = ("This is a very long headline that keeps going and going "
             "and going past eighty characters without stopping at all")
    slug = slugify(title)
    assert len(slug) <= MAX_SLUG_LENGTH == 80
    assert not slug.endswith("-")
    assert slug == "this-is-a-very-long-headline-that-keeps-going-and-going-and-going-past-eighty"
    assert len(slug) == 77
    # No word boundary in the first 80 chars: hard cut at 80.
    assert slugify("a" * 120) == "a" * 80


def test_t8_3_slugify_never_empty_fallback():
    pid = "abcdef1234567890abcdef1234567890"
    assert slugify("!!! ??? ...", pid) == "article-abcdef12"
    assert slugify("", pid) == "article-abcdef12"
    assert slugify("!!!") == "article"
    assert slugify("—", None) == "article"


def test_t8_4_unique_slug_appends_suffix(tmp_path):
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "src")
        a1 = _make_article(session, source, "Same Title",
                           "https://example.com/1", content_mode="B")
        a1.slug = "same-title"
        a2 = _make_article(session, source, "Same Title",
                           "https://example.com/2", content_mode="B")
        assert unique_slug(session, "same-title") == "same-title-2"
        a2.slug = "same-title-2"
        session.flush()
        assert unique_slug(session, "same-title") == "same-title-3"
        # Excluding the owner keeps its own slug.
        assert unique_slug(session, "same-title",
                           exclude_id=a1.id) == "same-title"
        # Suffix keeps the total at most 80 chars.
        long_base = "x" * 80
        a3 = _make_article(session, source, "Long",
                           "https://example.com/3", content_mode="B")
        a3.slug = long_base
        session.flush()
        suffixed = unique_slug(session, long_base)
        assert len(suffixed) <= 80
        assert suffixed.endswith("-2")


# ---------------------------------------------------------------------------
# T8.5–T8.9 — publish gates
# ---------------------------------------------------------------------------

def test_t8_5_publish_mode_a_happy_path(tmp_path):
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "gov", full_text=True, images=True)
        orig = datetime(2026, 12, 1, 9, 0, 0)
        article = _make_article(
            session, source, "Government announces new climate plan",
            "https://example.com/gov/climate", content_mode="A",
            body=_words(300), summary="A short dek for the story.",
            published_at=orig)
        _make_image(session, article, "https://example.com/img.jpg",
                    1200, 675, local_path="storage/images/abc123.jpg",
                    credits="Government Photo Service")
    result = _publish_committed(db_path, article.id)
    assert result["status"] == "published"
    assert result["url"] == f"{SITE_URL}/article/government-announces-new-climate-plan/"
    assert result["slug"] == "government-announces-new-climate-plan"
    assert result["has_image"] is True
    assert result["featured_image"] == "storage/images/abc123.jpg"
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            fresh = session.get(Article, article.id)
            assert fresh.processing_status == "published"
            assert fresh.published_url == result["url"]
            assert fresh.published_at is not None
            # Source date preserved, not overwritten by go-live time.
            assert fresh.original_published_at == orig
            assert fresh.published_at != orig
            metadata = session.query(ArticleMetadata).filter(
                ArticleMetadata.article_id == article.id).first()
            assert metadata.seo_title is not None
            # Phase 30 (E4): the stored seo_title is the FULL
            # headline + brand — never truncated to 60 chars.
            assert metadata.seo_title == (
                "Government announces new climate plan | USNews7")
            assert metadata.seo_description is not None
            assert len(metadata.seo_description) <= 160
            logs = session.query(PublicationLog).filter(
                PublicationLog.article_id == article.id).all()
            assert len(logs) == 1
            assert logs[0].action == "published"
            assert logs[0].destination == result["url"]
    finally:
        engine.dispose()


def test_t8_6_publish_mode_a_too_short_refused(tmp_path):
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "gov", full_text=True, images=True)
        article = _make_article(
            session, source, "Short government note",
            "https://example.com/gov/short", content_mode="A",
            body=_words(150))
    result = _publish_committed(db_path, article.id)
    assert result == {"status": "refused", "reason": "too_short",
                      "words": 150, "min_words": 200,
                      "article_id": article.id}
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            fresh = session.get(Article, article.id)
            assert fresh.processing_status == "extracted"
            assert fresh.published_url is None
            assert session.query(PublicationLog).filter(
                PublicationLog.article_id == article.id).count() == 0
    finally:
        engine.dispose()


def test_t8_7_publish_mode_a_no_hd_image_refused(tmp_path):
    """T8.7: Mode A without a stored HD featured image is refused
    with missing_featured_image — the publish gate (owner order
    2026-11-29) requires a full body AND a stored HD image. A
    sub-HD photo and no photo at all are both refused, and the
    articles stay in review."""
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "gov", full_text=True, images=True)
        small = _make_article(
            session, source, "Story with a small photo",
            "https://example.com/gov/small", content_mode="A",
            body=_words(250))
        _make_image(session, small, "https://example.com/small.jpg",
                    800, 450, local_path="storage/images/small.jpg")
        none = _make_article(
            session, source, "Story with no photo at all",
            "https://example.com/gov/none", content_mode="A",
            body=_words(250))
    for article_id in (small.id, none.id):
        result = _publish_committed(db_path, article_id)
        assert result["status"] == "refused", result
        assert result["reason"] == "missing_featured_image"
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            for article_id in (small.id, none.id):
                assert session.get(Article, article_id).processing_status == "extracted"
    finally:
        engine.dispose()


def test_t8_8_publish_mode_b(tmp_path):
    """T8.8: Mode B publishes headline + feed excerpt + link-out
    (2026-11-30 real-time sync). The gate requires a non-empty
    excerpt; the image is optional and there is no word floor. A
    Mode B article without an excerpt is refused with
    ``mode_b_missing_excerpt`` — it never publishes excerpt-less."""
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "bbc")
        with_body = _make_article(
            session, source, "Commercial story with a body",
            "https://example.com/bbc/bad", content_mode="B",
            body=_words(300), summary="Feed excerpt here.")
        excerpt_only = _make_article(
            session, source, "Commercial story excerpt only",
            "https://example.com/bbc/good", content_mode="B",
            summary="Feed excerpt here.")
        no_excerpt = _make_article(
            session, source, "Commercial story no excerpt",
            "https://example.com/bbc/none", content_mode="B",
            summary=None)
    for article_id in (with_body.id, excerpt_only.id):
        result = _publish_committed(db_path, article_id)
        assert result["status"] == "published", result
        assert result["mode"] == "B", result
    result = _publish_committed(db_path, no_excerpt.id)
    assert result["status"] == "refused", result
    assert result["reason"] == "mode_b_missing_excerpt"


def test_t8_9_publish_mode_c_gate(tmp_path):
    """T8.9: the Mode C publish gate — owner decision 2026-11-30:
    summaries are dropped, so EVERY Mode C article is refused with
    ``mode_c_summary_not_publishable``, whatever its summary status
    (pending, short, ready, with or without a stored HD image). A
    retired summary re-entering review as ``extracted`` can never be
    re-published through this gate."""
    db_path = _migrated_db(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    image_file = _make_jpeg(images_dir / "wire-hero.jpg", 1200, 675)
    with _session(db_path) as session:
        source = _make_source(session, "wire")
        pending = _make_article(
            session, source, "Wire story awaiting summary",
            "https://example.com/wire/pending", content_mode="C",
            summary="Feed description.")
        _set_mode_c(session, pending, "pending")
        short = _make_article(
            session, source, "Wire story with a short summary",
            "https://example.com/wire/short", content_mode="C",
            summary="Feed description.")
        _set_mode_c(session, short, "ready",
                    summary_text="Independent summary of the wire story, "
                    "written from the facts.")
        no_image = _make_article(
            session, source, "Wire story with summary but no image",
            "https://example.com/wire/noimage", content_mode="C",
            summary="Feed description.")
        _set_mode_c(session, no_image, "ready",
                    summary_text="Independent summary of the wire story. "
                    + _words(250))
        ready = _make_article(
            session, source, "Wire story with summary ready",
            "https://example.com/wire/ready", content_mode="C",
            summary="Feed description.")
        _set_mode_c(session, ready, "ready",
                    summary_text="Independent summary of the wire story. "
                    + _words(250))
        _make_image(session, ready, "https://example.com/wire/ready.jpg",
                    1200, 675, local_path=str(image_file))
    for article_id in (pending.id, short.id, no_image.id, ready.id):
        result = _publish_committed(db_path, article_id)
        assert result["status"] == "refused"
        assert result["reason"] == "mode_c_summary_not_publishable"
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            for article_id in (pending.id, short.id, no_image.id, ready.id):
                assert session.get(Article, article_id).processing_status == "extracted"
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T8.10–T8.11 — idempotency, duplicate re-check, failure path
# ---------------------------------------------------------------------------

def test_t8_10_publish_twice_is_idempotent(tmp_path):
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "gov", full_text=True, images=True)
        article = _make_article(
            session, source, "Idempotent story",
            "https://example.com/gov/idem", content_mode="A",
            body=_words(300))
        # The publish gate needs a stored HD image.
        _make_image(session, article, "https://example.com/img.jpg",
                    1200, 675, local_path="storage/images/idem.jpg")
    first = _publish_committed(db_path, article.id)
    second = _publish_committed(db_path, article.id)
    assert first["status"] == "published"
    assert second["status"] == "published"
    assert second["url"] == first["url"]
    assert second["slug"] == first["slug"]
    assert second.get("already_published") is True
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            assert session.query(PublicationLog).filter(
                PublicationLog.article_id == article.id).count() == 1
            assert session.get(Article, article.id).slug == first["slug"]
    finally:
        engine.dispose()


def test_t8_11_duplicate_of_published_refused(tmp_path):
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "gov", full_text=True, images=True)
        first = _make_article(
            session, source, "Original story",
            "https://example.com/gov/orig", content_mode="A",
            body=_words(300))
        # The publish gate needs a stored HD image on the article
        # that is about to publish (the duplicate is refused at the
        # dedup step, before the gate, so it needs none).
        _make_image(session, first, "https://example.com/img.jpg",
                    1200, 675, local_path="storage/images/dup-first.jpg")
        # Same canonical URL carried by a DIFFERENT source (a wire
        # story under two outlets): allowed by the (source_id,
        # canonical_url) key, caught by the publish dedup re-check.
        other = _make_source(session, "gov2", full_text=True, images=True)
        dup = _make_article(
            session, other, "Same story, different headline",
            "https://example.com/gov/orig", content_mode="A",
            body=_words(300))
        # Same normalised URL, different fingerprint/title: a
        # re-discovered copy of the same article.
        assert dup.normalized_url == first.normalized_url
        assert dup.fingerprint != first.fingerprint
    first_result = _publish_committed(db_path, first.id)
    assert first_result["status"] == "published"
    result = _publish_committed(db_path, dup.id)
    assert result["status"] == "refused"
    assert result["reason"] == "duplicate_of_published"
    assert result["existing_url"] == first_result["url"]
    assert result["existing_article_id"] == first.id


def test_t8_12_failure_preserves_unpublished_state(tmp_path, monkeypatch):
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "gov", full_text=True, images=True)
        article = _make_article(
            session, source, "Story that will fail mid-publish",
            "https://example.com/gov/fail", content_mode="A",
            body=_words(300))
        # The publish gate needs a stored HD image, so the article
        # reaches the slug step (where unique_slug raises).
        _make_image(session, article, "https://example.com/slug.jpg",
                    1200, 675, local_path="storage/images/slug.jpg")

    def _boom(*args, **kwargs):
        raise RuntimeError("boom: simulated slug failure")

    monkeypatch.setattr(pub, "unique_slug", _boom)
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            row = session.get(Article, article.id)
            source = session.get(Source, row.source_id)
            result = pub.publish_article(row, source, session,
                                         site_root=SITE_URL,
                                         settings=SETTINGS)
        assert result["status"] == "failed"
        assert "boom" in result["error"]
        with get_session(engine) as session:
            fresh = session.get(Article, article.id)
            assert fresh.processing_status == "extracted"
            assert fresh.published_url is None
            assert fresh.body_text == _words(300)  # body preserved
            assert session.query(PublicationLog).filter(
                PublicationLog.article_id == article.id).count() == 0
            errors = session.query(SystemLog).filter(
                SystemLog.component == "publisher",
                SystemLog.level == "ERROR").all()
            assert len(errors) >= 1
            assert "boom" in errors[0].message
    finally:
        engine.dispose()


def test_t8_13_validation_refusals(tmp_path):
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "gov", full_text=True, images=True)
        discovered = _make_article(
            session, source, "Not extracted yet",
            "https://example.com/gov/disc", content_mode="A",
            status="discovered", body=_words(300))
        no_headline = _make_article(
            session, source, " ",
            "https://example.com/gov/nohead", content_mode="A",
            body=_words(300))
        no_excerpt = _make_article(
            session, source, "Mode B without excerpt",
            "https://example.com/gov/noexc", content_mode="B",
            summary=None)
    assert _publish_committed(db_path, discovered.id)["reason"] == "wrong_status"
    assert _publish_committed(db_path, no_headline.id)["reason"] == "missing_headline"
    # Mode B without an excerpt is refused by the publish gate
    # (mode_b_missing_excerpt); with an excerpt it publishes (T8.8).
    assert _publish_committed(db_path, no_excerpt.id)["reason"] == "mode_b_missing_excerpt"
    # None article: failed, not a crash.
    assert pub.publish_article(None, None, session=None)["status"] == "failed"


# ---------------------------------------------------------------------------
# T8.14–T8.19 — site generator
# ---------------------------------------------------------------------------

def _publish_two(db_path, tmp_path):
    """Two Mode A articles, each with a real HD image file; returns
    (stats, out_dir, first, second). Both articles must pass the
    deploy-time gate (full body + stored HD image) for build_site
    to succeed."""
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    image_file = _make_jpeg(images_dir / "hero1234.jpg", 1200, 675)
    image_file2 = _make_jpeg(images_dir / "hero5678.jpg", 1200, 675)
    with _session(db_path) as session:
        gov = _make_source(session, "gov", full_text=True, images=True)
        mode_a = _make_article(
            session, gov, "Government announces new climate plan",
            "https://example.com/gov/climate", content_mode="A",
            body="First paragraph of the climate story.\n\n"
                 "Second paragraph with more detail. " + _words(250),
            summary="A short dek for the story.",
            published_at=datetime(2026, 12, 1, 8, 0, 0))
        _make_image(session, mode_a, "https://example.com/img.jpg",
                    1200, 675, local_path=str(image_file),
                    credits="Government Photo Service")
        session.query(ArticleMetadata).filter(
            ArticleMetadata.article_id == mode_a.id).first().author = "Jane Reporter"
        bbc = _make_source(session, "bbc", full_text=True, images=True,
                           category="world")
        second = _make_article(
            session, bbc, "Markets rally after rate decision",
            "https://example.com/bbc/markets", content_mode="A",
            body="Stocks rose sharply after the central bank held "
                 "rates.\n\n" + _words(250),
            summary="Stocks rose sharply after the central bank held rates.",
            published_at=datetime(2026, 12, 1, 9, 0, 0))
        _make_image(session, second, "https://example.com/bbc-markets.jpg",
                    1200, 675, local_path=str(image_file2),
                    credits="Market Photo Service")
    assert _publish_committed(db_path, mode_a.id)["status"] == "published"
    assert _publish_committed(db_path, second.id)["status"] == "published"
    out_dir = tmp_path / "dist"
    stats = build_site(db_path, out_dir, site_url=SITE_URL, brand="USNews7",
                       settings=SETTINGS)
    return stats, out_dir, mode_a, second


def _read(out_dir, rel):
    return (out_dir / rel).read_text(encoding="utf-8")


def test_t8_14_newsroom_newest_first_and_redirect_pages(tmp_path):
    db_path = _migrated_db(tmp_path)
    stats, out_dir, mode_a, second = _publish_two(db_path, tmp_path)
    assert stats["articles"] == 2
    assert stats["newsroom_stories"] == 2
    newsroom = json.loads(_read(out_dir, "data/newsroom.json"))
    # Newest first: the markets story (1 Dec 09:00) leads; the climate
    # story (1 Dec 08:00) follows once.
    assert [s["id"] for s in newsroom["stories"]] == [
        "markets-rally-after-rate-decision",
        "government-announces-new-climate-plan"]
    lead = newsroom["stories"][0]
    assert lead["image"] == "/images/hero5678.jpg"
    assert lead["imageWidth"] == 1200
    assert lead["imageThumb"] is None  # fixture has no thumbnail file
    # Every published article has a full static article page (P0
    # indexing fix, 2026-12-01): full body, self-canonical, no
    # meta-refresh — the old redirect stubs are gone.
    for slug in ("government-announces-new-climate-plan",
                 "markets-rally-after-rate-decision"):
        page = _read(out_dir, f"article/{slug}/index.html")
        assert "http-equiv=\"refresh\"" not in page
        assert (f'<link rel="canonical" href="{SITE_URL}/article/{slug}/">'
                in page)
        # Design/layout L-12: the reader dock is real
        # client-side tools now, not a link to the SPA anchor.
        assert 'data-dock-action="share"' in page
        assert 'href="/#story-' not in page
    assert "First paragraph of the climate story." in _read(
        out_dir, "article/government-announces-new-climate-plan/index.html")
    # Phase 40 (E3): sitegen DOES write the pre-rendered homepage
    # now — both stories, titles + links in the raw HTML — while the
    # stylesheet still comes from the SPA build (deploy workflow
    # merges frontend/dist/ into dist/).
    home = _read(out_dir, "index.html")
    assert "Government announces new climate plan" in home
    # Design/layout L-13: the homepage carries major Politics /
    # US / war news only. The markets story is major but none of
    # those, so it leaves the homepage — it still lives on its
    # section page.
    assert "Markets rally after rate decision" not in home
    markets_section = next(
        s["section"] for s in newsroom["stories"]
        if s["id"] == "markets-rally-after-rate-decision")
    assert "Markets rally after rate decision" in _read(
        out_dir, f"{markets_section}/index.html")
    assert "/article/government-announces-new-climate-plan/" in home
    assert "/article/markets-rally-after-rate-decision/" not in home
    assert not (out_dir / "styles.css").is_file()


def test_t8_15_newsroom_attribution_origin_and_redirect(tmp_path):
    db_path = _migrated_db(tmp_path)
    _, out_dir, mode_a, second = _publish_two(db_path, tmp_path)
    newsroom = json.loads(_read(out_dir, "data/newsroom.json"))
    story = next(s for s in newsroom["stories"]
                 if s["id"] == "government-announces-new-climate-plan")
    assert story["title"] == "Government announces new climate plan"
    # No-source-mention rule (owner, 2026-11-30): no publisher name,
    # link or byline anywhere in the shipped JSON; every story is by
    # the USNews7 newsroom.
    assert "origin" not in story
    assert story["mode"] == "A"
    assert story["author"] == "usnews7-newsroom"
    assert newsroom["authors"] == {
        "usnews7-newsroom": {"name": "USNews7 Newsroom",
                             "role": "Newsroom",
                             "bio": "Written by the USNews7 newsroom."}}
    assert "Source gov" not in json.dumps(newsroom)
    assert "Jane Reporter" not in json.dumps(newsroom)
    assert story["published"] == "2026-12-01T08:00:00Z"
    assert story["image"] == "/images/hero1234.jpg"
    assert story["imageCredit"] == "Government Photo Service"
    assert story["dek"] == "A short dek for the story."
    assert "First paragraph of the climate story." in story["body"]
    assert story["summary"]  # key points drawn from the real text
    # The article URL is a full static page (P0 indexing fix,
    # 2026-12-01): self-canonical, full body, no meta-refresh.
    page = _read(out_dir, "article/government-announces-new-climate-plan/index.html")
    assert "http-equiv=\"refresh\"" not in page
    assert ('<link rel="canonical" href="'
            'https://usnews7.com/article/'
            'government-announces-new-climate-plan/">') in page
    # Design/layout L-12: the reader dock is real client-side
    # tools now, not a link to the SPA story anchor.
    assert 'data-dock-action="share"' in page
    assert 'href="/#story-' not in page
    assert "First paragraph of the climate story." in page


def test_t8_16_mode_b_has_newsroom_story(tmp_path):
    """T8.16 (rewritten 2026-12-01): a Mode B excerpt is NOT a body
    (owner order 2026-12-01: nothing short stays on the site), so a
    published Mode B article with only an excerpt is EXCLUDED from
    the build — it ships only once its rewrite is done, as Mode R
    with the rewritten full text and a real photo (here the
    publisher's remote feed image). A published article missing
    from the newsroom is still an offender."""
    offenders = verify_newsroom(
        {"authors": {}, "stories": [], "live": [], "liveQueued": [],
         "ticker": []},
        [{"slug": "excerpt-only-story", "mode": "B"}],
        SETTINGS, {})
    assert len(offenders) == 1
    assert offenders[0]["slug"] == "excerpt-only-story"
    assert any("not in newsroom.json" in m
               for m in offenders[0]["missing"])
    # A real build containing a published Mode B article with only
    # an excerpt writes NO story for it (the deploy-time gate
    # refuses excerpts).
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "bbc", category="world")
        mode_b = _make_article(
            session, source, "Markets rally after rate decision",
            "https://example.com/bbc/markets", content_mode="B",
            status="published",
            summary="Stocks rose sharply after the central bank held rates.")
        mode_b.published_url = (f"{SITE_URL}/article/"
                                "markets-rally-after-rate-decision/")
        session.flush()
    out_dir = tmp_path / "dist"
    build_site(db_path, out_dir, site_url=SITE_URL, brand="USNews7",
               settings=SETTINGS)
    newsroom = json.loads(
        (out_dir / "data" / "newsroom.json").read_text(encoding="utf-8"))
    assert len(newsroom["stories"]) == 0
    # The same article, once rewritten with a real photo, ships as
    # Mode R with the rewritten full text. Phase 26: the feed image
    # is stored, never hotlinked.
    feed_path = _stored_feed_image("rewrite-feed-test8.jpg")
    try:
        with _session(db_path) as session:
            article = session.query(Article).filter(
                Article.slug == "markets-rally-after-rate-decision").one()
            article.rewrite_status = "done"
            article.rewrite_text = (
                "Markets rally after rate decision\n\n"
                + "Stocks rose sharply after the central bank held rates. "
                + _words(250))
            article.rewrite_image_kind = "feed"
            article.rewrite_image_local_path = feed_path
            article.rewrite_image_url = None
            session.flush()
        build_site(db_path, out_dir, site_url=SITE_URL, brand="USNews7",
                   settings=SETTINGS)
        newsroom = json.loads(
            (out_dir / "data" / "newsroom.json").read_text(encoding="utf-8"))
        assert len(newsroom["stories"]) == 1
        story = newsroom["stories"][0]
        assert story["mode"] == "R"
        assert any("Stocks rose sharply after the central bank held rates."
                   in block for block in story["body"])
        # Fix #37 (IMG-MIGRATE, site-seo): stored images are
        # served from usnews7.com itself — the deployed newsroom
        # points at the /images/ copies, not the repo's raw host.
        # (The live fast-path file is the exception: it is built
        # before the rehost and keeps raw-host URLs so fresh
        # stories render before the next deploy.)
        assert story["image"] == "/images/rewrite-feed-test8.jpg"
        assert story["imageThumb"] == (
            "/images/rewrite-feed-test8-thumb.jpg")
        assert story["thumbWidth"] == 400
        assert "origin" not in story
        assert (out_dir / "article").exists()
    finally:
        for suffix in ("", "-thumb"):
            (PROJECT_ROOT / "storage" / "images"
             / f"rewrite-feed-test8{suffix}.jpg").unlink(missing_ok=True)


def test_t8_17_sitemap_feed_robots_status(tmp_path):
    db_path = _migrated_db(tmp_path)
    stats, out_dir, _, _ = _publish_two(db_path, tmp_path)
    # sitemap.xml: valid XML, homepage + all published article URLs
    # + the non-empty section pages (Phase 30, E6). (No /category/
    # entries: sections live inside the SPA now.)
    sitemap = ET.parse(str(out_dir / "sitemap.xml"))
    locs = [el.text for el in sitemap.getroot().iter(
        "{http://www.sitemaps.org/schemas/sitemap/0.9}loc")]
    assert f"{SITE_URL}/" in locs
    assert f"{SITE_URL}/article/government-announces-new-climate-plan/" in locs
    assert f"{SITE_URL}/article/markets-rally-after-rate-decision/" in locs
    # The climate story files under Politics; the markets story
    # files under Business (its body scores business keywords) —
    # both section pages are in the sitemap.
    assert f"{SITE_URL}/politics/" in locs
    assert f"{SITE_URL}/business/" in locs
    assert f"{SITE_URL}/category/world/" not in locs
    # Homepage + 2 articles + politics + business + the 5 trust
    # pages (Fix #60: /about/, /newsroom/, /contact/,
    # /corrections/, /privacy/ are in the sitemap too).
    for slug in ("about", "newsroom", "contact", "corrections",
                 "privacy"):
        assert f"{SITE_URL}/{slug}/" in locs
    assert len(locs) == 10
    assert stats["sitemap_entries"] == len(locs)
    # feed.xml: valid RSS, newest first, <= 50 items.
    feed = ET.parse(str(out_dir / "feed.xml"))
    assert feed.getroot().tag == "rss"
    items = feed.getroot().findall("./channel/item")
    assert len(items) == 2
    assert items[0].find("title").text == "Markets rally after rate decision"
    # robots.txt references the sitemap.
    robots = _read(out_dir, "robots.txt")
    assert f"Sitemap: {SITE_URL}/sitemap.xml" in robots
    assert "User-agent: *" in robots
    # status.json counts match the DB exactly.
    status = json.loads(_read(out_dir, "api/status.json"))
    assert status["total_sources"] == 2
    assert status["active_sources"] == 2
    assert status["published_articles"] == 2
    assert status["brand"] == "USNews7"
    assert status["site_url"] == SITE_URL
    assert status["last_collection_time"] is None  # no fetch yet: honest null


def test_t8_18_feed_capped_at_50_and_sitemap_complete(tmp_path):
    db_path = _migrated_db(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    image_file = _make_jpeg(images_dir / "bulk-hero.jpg", 1200, 675)
    with _session(db_path) as session:
        source = _make_source(session, "gov", full_text=True, images=True)
        for i in range(55):
            article = _make_article(
                session, source, f"Bulk story number {i}",
                f"https://example.com/gov/bulk-{i}", content_mode="A",
                status="published", body=_words(250),
                published_at=datetime(2026, 11, 29, 10, i % 60, 0))
            article.slug = f"bulk-story-number-{i}"
            article.published_url = f"{SITE_URL}/article/bulk-story-number-{i}/"
            _make_image(session, article,
                        f"https://example.com/gov/bulk-{i}.jpg",
                        1200, 675, local_path=str(image_file))
            session.flush()
    out_dir = tmp_path / "dist"
    stats = build_site(db_path, out_dir, site_url=SITE_URL, brand="USNews7",
                       settings=SETTINGS)
    assert stats["articles"] == 55
    feed = ET.parse(str(out_dir / "feed.xml"))
    assert len(feed.getroot().findall("./channel/item")) == 50
    sitemap = ET.parse(str(out_dir / "sitemap.xml"))
    locs = [el.text for el in sitemap.getroot().iter(
        "{http://www.sitemaps.org/schemas/sitemap/0.9}loc")]
    # 55 world stories paginate the hub (site-links #5): page 2 is a
    # real indexable page and belongs in the sitemap; the 5 trust
    # pages (site-seo #60) are indexable too. Design/layout L-07:
    # the homepage paginates as well — 55 major stories (the L-13
    # pool falls back to major-only here: no Politics/US/war story
    # qualifies) spill onto /page/2/ and /page/3/, both sitemapped.
    assert len(locs) == 1 + 55 + 1 + 1 + 5 + 2  # homepage + 55 articles
    #   + world section + world page 2 + 5 trust pages
    #   + 2 homepage pagination pages
    assert "https://usnews7.com/world/page/2/" in locs
    assert "https://usnews7.com/page/2/" in locs
    assert "https://usnews7.com/page/3/" in locs
    assert stats["sitemap_entries"] == 65


def test_t8_19_empty_db_honest_empty_newsroom(tmp_path):
    db_path = _migrated_db(tmp_path)
    out_dir = tmp_path / "dist"
    stats = build_site(db_path, out_dir, site_url=SITE_URL, brand="USNews7",
                       settings=SETTINGS)
    assert stats["articles"] == 0
    # An empty newsroom (the SPA renders its honest empty state from
    # this); the pre-rendered homepage exists too, with its own
    # honest empty state (Phase 40, E3) — no article redirects.
    newsroom = json.loads(_read(out_dir, "data/newsroom.json"))
    assert newsroom["stories"] == []
    assert newsroom["live"] == []
    assert newsroom["ticker"] == []
    assert set(newsroom["authors"]) == {"usnews7-newsroom"}
    assert "No stories yet." in _read(out_dir, "index.html")
    assert not (out_dir / "article").exists()
    assert "<article" not in json.dumps(newsroom)
    sitemap = ET.parse(str(out_dir / "sitemap.xml"))
    locs = [el.text for el in sitemap.getroot().iter(
        "{http://www.sitemaps.org/schemas/sitemap/0.9}loc")]
    # The sitemap carries the homepage plus the 5 trust pages
    # (Fix #60) even when there are no articles at all.
    assert locs == [f"{SITE_URL}/"] + [
        f"{SITE_URL}/{slug}/" for slug in
        ("about", "newsroom", "contact", "corrections", "privacy")]
    feed = ET.parse(str(out_dir / "feed.xml"))
    assert feed.getroot().findall("./channel/item") == []
    status = json.loads(_read(out_dir, "api/status.json"))
    assert status["published_articles"] == 0
    assert status["total_sources"] == 0
    assert status["last_collection_time"] is None


def test_t8_20_xss_body_never_reaches_json_as_markup(tmp_path):
    db_path = _migrated_db(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    image_file = _make_jpeg(images_dir / "xss-hero.jpg", 1200, 675)
    with _session(db_path) as session:
        source = _make_source(session, "gov", full_text=True, images=True)
        article = _make_article(
            session, source, "Story with hostile body",
            "https://example.com/gov/xss", content_mode="A",
            body='Normal text. <script>alert("pwned")</script> '
                 '<img src=x onerror="alert(2)"> More text. ' + _words(250))
        _make_image(session, article, "https://example.com/gov/xss.jpg",
                    1200, 675, local_path=str(image_file))
    assert _publish_committed(db_path, article.id)["status"] == "published"
    out_dir = tmp_path / "dist"
    build_site(db_path, out_dir, site_url=SITE_URL, brand="USNews7",
               settings=SETTINGS)
    # The newsroom JSON is plain text: tags are stripped, so no
    # markup can ever reach the frontend from a hostile body.
    newsroom = json.loads(_read(out_dir, "data/newsroom.json"))
    assert len(newsroom["stories"]) == 1
    body_text = " ".join(b for b in newsroom["stories"][0]["body"]
                         if isinstance(b, str))
    assert "<script>alert" not in body_text
    assert "<script>" not in body_text
    assert "<img" not in body_text
    assert 'onerror="alert(2)"' not in body_text
    assert "Normal text." in body_text
    assert "More text." in body_text
    # The static article page carries the body as escaped text —
    # the hostile markup never reaches it as markup (only the
    # JSON-LD <script type="..."> blocks may contain "<script").
    # The two bare <script> blocks on the page are the GA4 config
    # (2026-12-03) and the design/layout L-12 reader-dock script
    # (Listen/Save/Share) — our own code, never body content.
    page = _read(out_dir, "article/story-with-hostile-body/index.html")
    assert page.count("<script>") == 2
    assert "gtag('config', 'G-L5SN3RPDP7')" in page
    assert "<script>alert" not in page
    assert 'onerror="alert(2)"' not in page
    assert "data-dock-action" in page
    # Tag-stripped in the newsroom, the script's text survives only
    # as harmless escaped text — never as live markup.
    assert "alert(&quot;pwned&quot;)" in page
    assert "Story with hostile body" in page
    assert "Normal text." in page


def test_t8_21_mode_c_newsroom_carries_independent_summary(tmp_path):
    """T8.21 (owner decision 2026-11-30): a Mode C summary article
    can never publish, so it never reaches the newsroom — the
    newsroom carries full exact articles only, and no story in it
    has mode \"C\". The independent summary stays in the article
    record (review), it is just never published or rendered."""
    db_path = _migrated_db(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    image_file = _make_jpeg(images_dir / "wire-hero.jpg", 1200, 675)
    with _session(db_path) as session:
        source = _make_source(session, "wire")
        article = _make_article(
            session, source, "Wire story with summary ready",
            "https://example.com/wire/ready", content_mode="C",
            summary="Feed description.")
        # Even a ready >= 200-word summary with a stored HD image
        # is refused now: summaries are dropped, never published.
        _set_mode_c(session, article, "ready",
                    summary_text="Independent summary of the wire story. "
                    + _words(250))
        _make_image(session, article, "https://example.com/wire/ready.jpg",
                    1200, 675, local_path=str(image_file))
    result = _publish_committed(db_path, article.id)
    assert result["status"] == "refused"
    assert result["reason"] == "mode_c_summary_not_publishable"
    out_dir = tmp_path / "dist"
    build_site(db_path, out_dir, site_url=SITE_URL, brand="USNews7",
               settings=SETTINGS)
    newsroom = json.loads(_read(out_dir, "data/newsroom.json"))
    assert newsroom["stories"] == []
    assert "Independent summary of the wire story." not in json.dumps(newsroom)


def test_t8_22_category_redirects_and_section_mapping(tmp_path):
    db_path = _migrated_db(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    image_file = _make_jpeg(images_dir / "pol-hero.jpg", 1200, 675)
    with _session(db_path) as session:
        gov = _make_source(session, "gov", full_text=True, images=True,
                           category="politics")
        a1 = _make_article(session, gov, "First politics story",
                           "https://example.com/gov/p1", content_mode="A",
                           body=_words(250))
        _make_image(session, a1, "https://example.com/gov/p1.jpg",
                    1200, 675, local_path=str(image_file))
        a2 = _make_article(session, gov, "Second politics story",
                           "https://example.com/gov/p2", content_mode="A",
                           body=_words(250))
        _make_image(session, a2, "https://example.com/gov/p2.jpg",
                    1200, 675, local_path=str(image_file))
        story = Story(slug="politics-story", title="Politics story")
        session.add(story)
        session.flush()
        session.add(StoryArticle(story_id=story.id, article_id=a1.id,
                                 position=0, is_primary=True))
        session.add(StoryArticle(story_id=story.id, article_id=a2.id,
                                 position=1, is_primary=False))
        session.flush()
    assert _publish_committed(db_path, a1.id)["status"] == "published"
    assert _publish_committed(db_path, a2.id)["status"] == "published"
    out_dir = tmp_path / "dist"
    build_site(db_path, out_dir, site_url=SITE_URL, brand="USNews7",
               settings=SETTINGS)
    # The old category page is gone (Fix #63, CANON-301): the
    # legacy /category/<slug>/ URL is a real HTTP 301 in
    # _redirects to the real section page — not a meta-refresh
    # page pointing at a SPA hash fragment. The classifier files
    # these stories under Politics (the word "politics" in the
    # headline is a strong politics signal), so the legacy
    # "politics" category slug 301s to /politics/ and both
    # stories are section "politics" in the newsroom — the old
    # politics->us mapping is gone. (The old "Related coverage"
    # block is gone: the SPA's article page shows "More in this
    # section" from the same section instead.)
    redirects = _read(out_dir, "_redirects")
    assert "/category/politics /politics/ 301" in redirects
    assert "/category/politics/ /politics/ 301" in redirects
    assert "http-equiv" not in redirects
    assert not (out_dir / "category").exists()
    newsroom = json.loads(_read(out_dir, "data/newsroom.json"))
    assert len(newsroom["stories"]) == 2
    assert {s["section"] for s in newsroom["stories"]} == {"politics"}
    assert {s["id"] for s in newsroom["stories"]} == {
        "first-politics-story", "second-politics-story"}


def test_t8_23_sitegen_is_deterministic(tmp_path):
    db_path = _migrated_db(tmp_path)
    _, out1, _, _ = _publish_two(db_path, tmp_path)
    out2 = tmp_path / "dist2"
    build_site(db_path, out2, site_url=SITE_URL, brand="USNews7",
               settings=SETTINGS)
    files1 = sorted(p.relative_to(out1) for p in out1.rglob("*") if p.is_file())
    files2 = sorted(p.relative_to(out2) for p in out2.rglob("*") if p.is_file())
    assert files1 == files2
    for rel in files1:
        assert (out1 / rel).read_bytes() == (out2 / rel).read_bytes(), rel


def test_t8_24_sitegen_cli_subprocess(tmp_path):
    db_path = _migrated_db(tmp_path)
    out_dir = tmp_path / "dist"
    result = subprocess.run(
        [sys.executable, "-m", "backend.app.sitegen.build",
         "--db", str(db_path), "--out", str(out_dir),
         "--site-url", SITE_URL, "--brand", "USNews7"],
        cwd=str(PROJECT_ROOT), capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    stats = json.loads(result.stdout)
    assert stats["articles"] == 0
    assert (out_dir / "data" / "newsroom.json").is_file()
    assert (out_dir / "sitemap.xml").is_file()
    assert not (out_dir / "styles.css").is_file()  # no stylesheet anymore


# ---------------------------------------------------------------------------
# T8.25 — integration: build from a COPY of the real data/ane.db
# ---------------------------------------------------------------------------

def test_t8_25_integration_build_from_real_db_copy(tmp_path):
    real_db = PROJECT_ROOT / "data" / "ane.db"
    if not real_db.is_file():
        pytest.skip("no real data/ane.db in this checkout")
    before = real_db.stat().st_mtime_ns
    db_copy = tmp_path / "ane-copy.db"
    shutil.copyfile(real_db, db_copy)
    # Also copy the WAL sidecar when present, so the copy is complete.
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(real_db) + suffix)
        if sidecar.is_file():
            shutil.copyfile(sidecar, Path(str(db_copy) + suffix))
    out_dir = tmp_path / "dist"
    # Since 2026-11-30 the gate EXCLUDES non-compliant published
    # articles and builds the rest, instead of failing the whole
    # build (three short Mode R rewrites used to freeze the live
    # newsroom for hours). The build must succeed on a copy of the
    # live DB however dirty it is, with every excluded slug absent
    # from the newsroom — so this test stays green in both worlds.
    stats = build_site(db_copy, out_dir, site_url=SITE_URL,
                       brand="USNews7", settings=SETTINGS)
    assert (out_dir / "data" / "newsroom.json").is_file()
    assert (out_dir / "sitemap.xml").is_file()
    assert (out_dir / "feed.xml").is_file()
    assert (out_dir / "robots.txt").is_file()
    assert (out_dir / "api" / "status.json").is_file()
    # Phase 40 (E3): sitegen DOES write the pre-rendered homepage
    # now (the SPA build still provides the stylesheet). With
    # articles it carries their links; with none it carries the
    # honest empty state.
    home = _read(out_dir, "index.html")
    if stats["articles"]:
        assert "/article/" in home
        assert '<div id="root"></div>' not in home
    else:
        assert "No stories yet." in home
    assert not (out_dir / "styles.css").is_file()
    ET.parse(str(out_dir / "sitemap.xml"))
    ET.parse(str(out_dir / "feed.xml"))
    status = json.loads(_read(out_dir, "api/status.json"))
    assert status["published_articles"] == stats["articles"]
    # The live file was never opened for writing.
    assert real_db.stat().st_mtime_ns == before
    # Every published article in the copy has a static article page
    # on disk, and the newsroom covers exactly the same articles.
    article_slugs = {p.parent.name
                     for p in (out_dir / "article").glob("*/index.html")}
    if stats["articles"]:
        assert article_slugs
    newsroom = json.loads(_read(out_dir, "data/newsroom.json"))
    assert {s["id"] for s in newsroom["stories"]} == article_slugs
    assert len(newsroom["stories"]) == stats["articles"]
    # Excluded articles ship nowhere.
    assert not ({s["id"] for s in newsroom["stories"]}
                & set(stats["gate_excluded"]))
    assert not (set(stats["gate_excluded"]) & article_slugs)


# ---------------------------------------------------------------------------
# T8.26–T8.28 — worker, config, migration
# ---------------------------------------------------------------------------

def test_t8_26_publish_ready_worker_publishes_and_regenerates(tmp_path):
    db_path = _migrated_db(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    image_file = _make_jpeg(images_dir / "worker-hero.jpg", 1200, 675)
    with _session(db_path) as session:
        source = _make_source(session, "gov", full_text=True, images=True)
        good = _make_article(session, source, "Worker good story",
                             "https://example.com/gov/wgood",
                             content_mode="A", body=_words(300))
        _make_image(session, good, "https://example.com/gov/wgood.jpg",
                    1200, 675, local_path=str(image_file))
        short = _make_article(session, source, "Worker short story",
                              "https://example.com/gov/wshort",
                              content_mode="A", body=_words(100))
    out_dir = tmp_path / "dist"
    summary = pr_mod.publish_ready(db_path, out_dir, limit=20,
                                   site_url=SITE_URL, settings=SETTINGS)
    assert summary["published"] == 1
    assert summary["refused"] == 0
    # The short-bodied article never reaches the gate: candidate
    # selection skips it (skipped_short_body), so the run's limit is
    # not spent on an article that cannot publish — the head-of-line
    # block is gone.
    assert summary["skipped_short_body"] == 1
    stats = build_site(db_path, out_dir, site_url=SITE_URL, brand="USNews7",
                       settings=SETTINGS)
    assert stats["articles"] == 1
    newsroom = json.loads(_read(out_dir, "data/newsroom.json"))
    assert [s["title"] for s in newsroom["stories"]] == ["Worker good story"]
    assert "Worker short story" not in json.dumps(newsroom)  # skipped, not published
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            assert session.get(Article, good.id).processing_status == "published"
            assert session.get(Article, short.id).processing_status == "extracted"
    finally:
        engine.dispose()


def test_t8_27_publish_ready_limit_is_respected(tmp_path):
    db_path = _migrated_db(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    image_file = _make_jpeg(images_dir / "limit-hero.jpg", 1200, 675)
    with _session(db_path) as session:
        source = _make_source(session, "gov", full_text=True, images=True)
        for i in range(3):
            article = _make_article(session, source, f"Limit story {i}",
                                    f"https://example.com/gov/limit-{i}",
                                    content_mode="A", body=_words(300))
            _make_image(session, article,
                        f"https://example.com/gov/limit-{i}.jpg",
                        1200, 675, local_path=str(image_file))
    out_dir = tmp_path / "dist"
    code = pr_mod.main(["--db", str(db_path), "--out", str(out_dir),
                        "--limit", "1", "--site-url", SITE_URL])
    assert code == 0
    status = json.loads(_read(out_dir, "api/status.json"))
    assert status["published_articles"] == 1


def test_t8_34_publish_ready_skips_imageless_mode_a(tmp_path):
    # 2026-11-30: an imageless Mode A article with a full body used
    # to take every publish slot and then be refused by the gate
    # (826 refusals in four hours), while fresh Mode B major news
    # behind it in the queue never published. The pre-check now
    # mirrors the FULL gate: the imageless article is skipped before
    # the limit is spent, and the fresh Mode B article publishes.
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "gov", full_text=True, images=True)
        imageless = _make_article(session, source, "Imageless gov story",
                                  "https://example.com/gov/noimg",
                                  content_mode="A", body=_words(300))
        fresh = _make_article(session, source, "Fresh major story",
                              "https://example.com/gov/fresh",
                              content_mode="B",
                              summary="Major news just happened.")
        # The fresh story is an hour old; the imageless one is the
        # newest, so it is evaluated first — and skipped, not
        # published, leaving the one slot for the fresh story.
        fresh.discovered_at = (datetime.now(timezone.utc)
                               .replace(tzinfo=None) - timedelta(hours=1))
        session.flush()
    out_dir = tmp_path / "dist"
    summary = pr_mod.publish_ready(db_path, out_dir, limit=1,
                                   site_url=SITE_URL, settings=SETTINGS)
    assert summary["published"] == 1
    assert summary["refused"] == 0
    assert summary["skipped_no_image"] == 1
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            assert (session.get(Article, imageless.id).processing_status
                    == "extracted")
            assert (session.get(Article, fresh.id).processing_status
                    == "published")
    finally:
        engine.dispose()


def test_t8_35_published_order_is_source_date_not_ingest_time(tmp_path):
    # 2026-11-30: the homepage top was an old item re-discovered
    # late (a 2025 Guardian newsletter sign-up, days-old CNN deals
    # pages still in the sitemap) because stories were ordered by
    # ingest/publish time. Ordering is by the source's publication
    # date; the ingest time is only a fallback for dateless items.
    from backend.app.sitegen.build import _load_published
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "bbc", category="world")
        ancient = _make_article(
            session, source, "Sign up for our newsletter",
            "https://example.com/bbc/old", content_mode="B",
            status="published", summary="Sign up today.",
            published_at=datetime(2026, 11, 30, 12, 51))
        ancient.original_published_at = datetime(2025, 1, 24, 15, 29)
        deals = _make_article(
            session, source, "Cyber Monday deals",
            "https://example.com/bbc/deals", content_mode="B",
            status="published", summary="Deals inside.",
            published_at=datetime(2026, 11, 30, 12, 0))
        deals.original_published_at = datetime(2026, 11, 29, 14, 32)
        major = _make_article(
            session, source, "Major news today",
            "https://example.com/bbc/major", content_mode="B",
            status="published", summary="Major news.",
            published_at=datetime(2026, 11, 30, 11, 5))
        major.original_published_at = datetime(2026, 11, 30, 11, 0)
        session.flush()
        loaded = _load_published(session, SETTINGS)
    assert [a["slug"] for a in loaded] == [
        major.slug, deals.slug, ancient.slug]


def test_t8_36_publish_ready_fresh_jumps_backlog(tmp_path):
    # 2026-11-30: fresh major news waited ~4 cycles behind a
    # backlog of old extracted rows under oldest-first ordering.
    # Fresh (last 2 h, newest first) now goes first; the backlog
    # fills whatever slots remain.
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "gov", full_text=True, images=True)
        old = _make_article(session, source, "Old backlog story",
                            "https://example.com/gov/old",
                            content_mode="B", summary="Old news.")
        old.discovered_at = (datetime.now(timezone.utc).replace(tzinfo=None)
                             - timedelta(hours=5))
        fresh = _make_article(session, source, "Fresh major story",
                              "https://example.com/gov/fresh2",
                              content_mode="B", summary="Major news now.")
        session.flush()
    out_dir = tmp_path / "dist"
    summary = pr_mod.publish_ready(db_path, out_dir, limit=1,
                                   site_url=SITE_URL, settings=SETTINGS)
    assert summary["published"] == 1
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            assert (session.get(Article, fresh.id).processing_status
                    == "published")
            assert (session.get(Article, old.id).processing_status
                    == "extracted")
    finally:
        engine.dispose()


def test_t8_28_config_defaults_and_migration_0004(tmp_path):
    settings = load_settings(env={})
    assert settings.site_url == "https://usnews7.com"
    assert settings.max_publish_per_run == 48
    assert load_settings(
        env={"ANE_SITE_URL": "https://example.org",
             "ANE_MAX_PUBLISH_PER_RUN": "5"}).site_url == "https://example.org"
    assert load_settings(
        env={"ANE_MAX_PUBLISH_PER_RUN": "5"}).max_publish_per_run == 5
    db_path = _migrated_db(tmp_path)
    assert migrate_mod.status(db_path)["current_version"] == "0010"  # source repair added 0005-0007; Mode C flip added 0008; Mode R added 0009; big-four 5-min poll added 0010
    assert migrate_mod.status(db_path)["pending"] == []
    import sqlite3
    conn = sqlite3.connect(str(db_path))
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(articles)")]
    finally:
        conn.close()
    assert "published_url" in cols
    assert "original_published_at" in cols


# ---------------------------------------------------------------------------
# T8.29–T8.33 — deploy-time gate (owner order 2026-11-29): a published
# article without a full body or a stored HD image fails the build
# loudly; a clean DB builds, including a real 404.html.
# ---------------------------------------------------------------------------

def _make_clean_db(tmp_path, name="test.db"):
    """Scratch DB with two compliant Mode A published articles (full
    body + stored HD image each). Mode C has no place in a clean DB
    since the owner decision of 2026-11-30: summaries are dropped and
    can never publish. Returns the db path."""
    db_path = _migrated_db(tmp_path, name=name)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    image_file = _make_jpeg(images_dir / "clean-hero.jpg", 1200, 675)
    with _session(db_path) as session:
        gov = _make_source(session, "gov", full_text=True, images=True)
        mode_a = _make_article(session, gov, "Clean government story",
                               "https://example.com/gov/clean",
                               content_mode="A", body=_words(300))
        _make_image(session, mode_a, "https://example.com/gov/clean.jpg",
                    1200, 675, local_path=str(image_file))
        wire = _make_source(session, "wire", full_text=True, images=True)
        second = _make_article(session, wire, "Clean wire story",
                               "https://example.com/wire/clean",
                               content_mode="A", body=_words(300))
        _make_image(session, second, "https://example.com/wire/clean.jpg",
                    1200, 675, local_path=str(image_file))
    assert _publish_committed(db_path, mode_a.id)["status"] == "published"
    assert _publish_committed(db_path, second.id)["status"] == "published"
    return db_path


def test_t8_29_gate_excludes_body_less_article(tmp_path):
    # Pure-function check on fabricated loaded dicts: a 100-word
    # Mode A body fails on body only (its image is fine).
    offenders = verify_published_articles(
        [{"slug": "short-story", "mode": "A", "body_text": _words(100),
          "independent_summary": None,
          "image": {"local_path": "storage/images/x.jpg", "width": 1200}}],
        SETTINGS, {"storage/images/x.jpg": "images/x.jpg"})
    assert len(offenders) == 1
    assert offenders[0]["slug"] == "short-story"
    assert any("body" in m for m in offenders[0]["missing"])
    assert not any("image" in m for m in offenders[0]["missing"])
    # And a real build excludes it the same way (short body slipped
    # into published directly, bypassing the publish gate): since
    # 2026-11-30 the gate EXCLUDES the offender and builds the rest
    # of the site instead of failing the whole build — one bad
    # article used to freeze the live newsroom for hours.
    db_path = _migrated_db(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    image_file = _make_jpeg(images_dir / "short-hero.jpg", 1200, 675)
    with _session(db_path) as session:
        source = _make_source(session, "gov", full_text=True, images=True)
        article = _make_article(session, source, "Short story slipped in",
                                "https://example.com/gov/short",
                                content_mode="A", status="published",
                                body=_words(100))
        _make_image(session, article, "https://example.com/gov/short.jpg",
                    1200, 675, local_path=str(image_file))
    out_dir = tmp_path / "dist"
    stats = build_site(db_path, out_dir, site_url=SITE_URL, brand="USNews7",
                       settings=SETTINGS)
    assert stats["gate_excluded"] == ["short-story-slipped-in"]
    # The excluded article ships nowhere: no newsroom story, no
    # redirect page, no sitemap entry.
    newsroom = json.loads(_read(out_dir, "data/newsroom.json"))
    assert newsroom["stories"] == []
    assert not (out_dir / "article" / "short-story-slipped-in").exists()
    assert "short-story-slipped-in" not in _read(out_dir, "sitemap.xml")


def test_t8_30_gate_excludes_mode_b_published_article(tmp_path):
    """T8.30 (rewritten 2026-11-30): a published Mode B row WITHOUT
    an excerpt is still caught by the deploy-time gate (the excerpt
    IS the shipped text for Mode B) — since 2026-11-30 the build
    excludes it and builds the rest instead of failing. A Mode B row
    with an excerpt builds fine (T8.16)."""
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "bbc", category="world")
        mode_b = _make_article(
            session, source, "Excerpt-only story",
            "https://example.com/bbc/excerpt", content_mode="B",
            status="published", summary=None)
        mode_b.published_url = f"{SITE_URL}/article/excerpt-only-story/"
        session.flush()
    out_dir = tmp_path / "dist"
    stats = build_site(db_path, out_dir, site_url=SITE_URL, brand="USNews7",
                       settings=SETTINGS)
    assert stats["gate_excluded"] == ["excerpt-only-story"]
    newsroom = json.loads(_read(out_dir, "data/newsroom.json"))
    assert newsroom["stories"] == []
    assert not (out_dir / "article").exists()


def test_t8_31_gate_excludes_image_less_article(tmp_path):
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "gov", full_text=True, images=True)
        _make_article(session, source, "Full story but no photo",
                      "https://example.com/gov/nophoto", content_mode="A",
                      status="published", body=_words(300))
    out_dir = tmp_path / "dist"
    stats = build_site(db_path, out_dir, site_url=SITE_URL, brand="USNews7",
                       settings=SETTINGS)
    assert stats["gate_excluded"] == ["full-story-but-no-photo"]
    newsroom = json.loads(_read(out_dir, "data/newsroom.json"))
    assert newsroom["stories"] == []
    # The body is fine: the exclusion names only the image (a "body
    # (...)" reason would appear for a body shortfall).
    assert stats["articles"] == 0


def test_t8_32_clean_db_builds_and_writes_404(tmp_path):
    db_path = _make_clean_db(tmp_path)
    out_dir = tmp_path / "dist"
    stats = build_site(db_path, out_dir, site_url=SITE_URL, brand="USNews7",
                       settings=SETTINGS)
    assert stats["articles"] == 2
    for slug in ("clean-government-story", "clean-wire-story"):
        page = _read(out_dir, f"article/{slug}/index.html")
        assert "http-equiv=\"refresh\"" not in page
        assert (f'<link rel="canonical" href="{SITE_URL}/article/{slug}/">'
                in page)
        # Design/layout L-12: the reader dock is real
        # client-side tools now, not a link to the SPA anchor.
        assert 'data-dock-action="share"' in page
        assert 'href="/#story-' not in page
    # The images live in the newsroom AND on the static article
    # pages (hero <img>), not only in the JSON.
    newsroom = json.loads(_read(out_dir, "data/newsroom.json"))
    assert len(newsroom["stories"]) == 2
    assert all(s["image"] == "/images/clean-hero.jpg"
               for s in newsroom["stories"])
    assert all(s["imageWidth"] == 1200 for s in newsroom["stories"])
    # A real 404 page in the site's style, written on every build.
    not_found = out_dir / "404.html"
    assert not_found.is_file()
    text = not_found.read_text(encoding="utf-8")
    assert "Page not found" in text
    assert "does not exist or has been removed" in text
    assert "Read the latest news" in text
    assert "USNews7" in text


def test_t8_33_sitegen_cli_excludes_gate_offender(tmp_path):
    # Bad DB: published Mode B row without an excerpt — the gate
    # must still catch it (the excerpt IS the shipped text for
    # Mode B). Since 2026-11-30 the CLI exits 0 and excludes the
    # offender (named on stderr as a JSON gate_excluded line) instead
    # of failing the whole build.
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "bbc", category="world")
        mode_b = _make_article(
            session, source, "Excerpt-only story",
            "https://example.com/bbc/excerpt", content_mode="B",
            status="published", summary=None)
        mode_b.published_url = f"{SITE_URL}/article/excerpt-only-story/"
        session.flush()
    proc = subprocess.run(
        [sys.executable, "-m", "backend.app.sitegen.build",
         "--db", str(db_path), "--out", str(tmp_path / "dist"),
         "--site-url", SITE_URL, "--brand", "USNews7"],
        cwd=str(PROJECT_ROOT), capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "gate_excluded" in proc.stderr
    assert "excerpt-only-story" in proc.stderr
    stats = json.loads(proc.stdout)
    assert stats["gate_excluded"] == ["excerpt-only-story"]
    assert (tmp_path / "dist" / "data" / "newsroom.json").is_file()
    # Clean DB: the CLI exits 0 and writes 404.html. (A separate
    # file: _make_clean_db defaults to test.db, which this test
    # already used for the bad DB above.)
    clean_db = _make_clean_db(tmp_path, name="clean.db")
    proc = subprocess.run(
        [sys.executable, "-m", "backend.app.sitegen.build",
         "--db", str(clean_db), "--out", str(tmp_path / "dist2"),
         "--site-url", SITE_URL, "--brand", "USNews7"],
        cwd=str(PROJECT_ROOT), capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (tmp_path / "dist2" / "404.html").is_file()
