"""Image rescue tests (2026-11-30, chain updated 2026-12-01):
extracted Mode A articles whose only blocker is a missing stored
HD image get one from the real-photo image chain (Commons photo,
else an Openverse real photo, else the feed image) instead of
being refused by the publish gate every cycle. No AI
illustrations (owner order 2026-12-01).
"""

from __future__ import annotations

import io
import uuid
from dataclasses import replace
from pathlib import Path

from PIL import Image as PILImage

from backend.app import migrate as migrate_mod
from backend.app.config import load_settings
from backend.app.database import get_engine, get_session
from backend.app.models import (
    Article,
    ArticleImage,
    ArticleMetadata,
    Image,
    Source,
)
from backend.app.services import image_rescue as rescue_mod
from backend.app.services import publishing_engine as pub
from backend.app.services.article_discovery import make_slug
from backend.app.services.fingerprints import exact_fingerprint
from backend.app.services.publishing_engine import featured_image
from backend.app.services.rewrite_images import RewriteImage
from backend.app.services.source_manager import add_source

SETTINGS = load_settings(env={})
SITE_URL = "https://usnews7.com"


def _words(n):
    return ("word " * n).strip()


def _jpeg_bytes(width=1280, height=720):
    buf = io.BytesIO()
    PILImage.new("RGB", (width, height), (20, 40, 90)).save(buf, "JPEG")
    return buf.getvalue()


def _scratch_db(tmp_path):
    db = tmp_path / "ane.db"
    migrate_mod.migrate(db)
    engine = get_engine(SETTINGS, db_path=db)
    return db, engine


def _make_article(session, source, title, url, *, body=None):
    article = Article(
        source_id=source.id, canonical_url=url, normalized_url=url,
        original_url=url, slug=make_slug(title, url), title=title,
        fingerprint=exact_fingerprint(url, title),
        public_id=uuid.uuid4().hex,
        processing_status="extracted", content_mode="A",
        summary=None, body_text=body,
        word_count=len((body or "").split()),
        permission_full_text=True, permission_images=True)
    session.add(article)
    session.flush()
    session.add(ArticleMetadata(article_id=article.id))
    session.flush()
    return article


def _fake_stored_image(images_dir):
    """A fake image chain result: a real JPEG file on disk, as if
    Commons had supplied a photo."""
    images_dir.mkdir(parents=True, exist_ok=True)
    (images_dir / "rescue-test.jpg").write_bytes(_jpeg_bytes())
    return RewriteImage(
        kind="commons", local_path="storage/images/rescue-test.jpg",
        source_url="https://upload.wikimedia.org/test.jpg",
        width=1280, height=720,
        credit="Photo: Someone, public domain")


def test_rescue_attaches_stored_image_and_article_publishes(
        tmp_path, monkeypatch):
    db, engine = _scratch_db(tmp_path)
    images_dir = tmp_path / "images"
    monkeypatch.setattr(
        rescue_mod, "fetch_rewrite_image",
        lambda **kw: _fake_stored_image(images_dir))
    settings = replace(SETTINGS, images_dir=images_dir)
    with get_session(engine) as session:
        source = add_source(
            session, name="Source gov", slug="gov",
            feed_url="https://example.com/gov.xml",
            permission_full_text=True, permission_images=True,
            permission_basis="public_domain", category="world")
        article = _make_article(
            session, source, "Rescue me", "https://example.com/gov/rescue",
            body=_words(300))
        session.commit()
        article_id, source_id = article.id, source.id
    stats = rescue_mod.run_image_rescue_step(engine, settings)
    assert stats == {"attempted": 1, "rescued": 1, "failed": 0, "errors": []}
    with get_session(engine) as session:
        fresh = session.get(Article, article_id)
        found = featured_image(fresh, session, settings)
        assert found is not None
        assert found["local_path"] == "storage/images/rescue-test.jpg"
        assert found["width"] == 1280
        link = (session.query(ArticleImage)
                .filter(ArticleImage.article_id == article_id,
                        ArticleImage.role == "hero").first())
        assert link is not None
        image = session.get(Image, link.image_id)
        assert image.permission_status == "public_domain"
        # And the article now publishes: the gate's image bar is met.
        source = session.get(Source, source_id)
        result = pub.publish_article(fresh, source, session,
                                     site_root=SITE_URL, settings=settings)
        assert result["status"] == "published"
    engine.dispose()


def test_rescue_skips_short_body_and_imaged_articles(tmp_path, monkeypatch):
    db, engine = _scratch_db(tmp_path)
    images_dir = tmp_path / "images"
    calls = []
    monkeypatch.setattr(
        rescue_mod, "fetch_rewrite_image",
        lambda **kw: calls.append(kw) or _fake_stored_image(images_dir))
    settings = replace(SETTINGS, images_dir=images_dir)
    with get_session(engine) as session:
        source = add_source(
            session, name="Source gov", slug="gov",
            feed_url="https://example.com/gov.xml",
            permission_full_text=True, permission_images=True,
            permission_basis="public_domain", category="world")
        _make_article(session, source, "Too short",
                      "https://example.com/gov/short", body=_words(100))
        imaged = _make_article(session, source, "Already imaged",
                               "https://example.com/gov/imaged",
                               body=_words(300))
        image = Image(url="https://example.com/gov/imaged.jpg",
                      width=1200, height=675,
                      permission_status="public_domain",
                      local_path="storage/images/existing.jpg",
                      source_id=source.id)
        session.add(image)
        session.flush()
        session.add(ArticleImage(article_id=imaged.id, image_id=image.id,
                                 role="hero", position=0))
        session.commit()
    stats = rescue_mod.run_image_rescue_step(engine, settings)
    assert stats["attempted"] == 0
    assert stats["rescued"] == 0
    assert calls == []
    engine.dispose()


def test_rescue_feed_only_result_rescues_nothing(tmp_path, monkeypatch):
    db, engine = _scratch_db(tmp_path)
    monkeypatch.setattr(
        rescue_mod, "fetch_rewrite_image",
        lambda **kw: RewriteImage(
            kind="feed", url="https://example.com/feed.jpg"))
    settings = replace(SETTINGS, images_dir=tmp_path / "images")
    with get_session(engine) as session:
        source = add_source(
            session, name="Source gov", slug="gov",
            feed_url="https://example.com/gov.xml",
            permission_full_text=True, permission_images=True,
            permission_basis="public_domain", category="world")
        article = _make_article(session, source, "Feed only",
                                "https://example.com/gov/feed",
                                body=_words(300))
        session.commit()
        article_id = article.id
    stats = rescue_mod.run_image_rescue_step(engine, settings)
    assert stats["attempted"] == 1
    assert stats["rescued"] == 0
    with get_session(engine) as session:
        fresh = session.get(Article, article_id)
        assert fresh.processing_status == "extracted"
        assert featured_image(fresh, session, settings) is None
    engine.dispose()
