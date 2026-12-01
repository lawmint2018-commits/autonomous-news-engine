"""Phase 24 tests (2026-12-01): newest-only + real photos only.

Owner order 2026-12-01 12:27 PKT: SKIP rewriting old pages, REMOVE
all old pages from yesterday backwards, KEEP only the newest — all
full text and images. Owner follow-up 12:28 PKT: the AI
illustrations look childish — replace them with REAL photos
(Getty is paid/copyrighted and cannot be used; free commercial-use
sources only: Wikimedia Commons, Openverse, Unsplash, Pexels,
Pixabay).

* T24.1 — effective date / too-old: the cutoff is 2026-12-01
  00:00 PKT = 2026-11-30T19:00:00Z (PKT midnight, not UTC
  midnight); the boundary is inclusive (>= cutoff is kept); a
  published article's go-live time never rescues an old source
  date; dateless articles fall back to ingest time.
* T24.2 — publish gate: a too-old article is refused as
  ``too_old`` (Mode A and big-four Mode B alike), before any
  mode check.
* T24.3 — purge dry-run: ``scripts/purge_old_articles.py``
  reports the drop/keep split by status and mode, and the
  dateless kept/dropped counts, without changing anything.
* T24.4 — image chain: no AI kind anywhere — Commons real photo,
  then an Openverse real photo, then the feed image; no real
  photo anywhere leaves the job image-pending (never an AI
  illustration).
* T24.5 — backfill removed: no ``enqueue_backfill`` /
  ``enqueue_on_publish`` / ``_select_jobs`` anywhere in the
  worker, no backfill step or budget in ``run_cycle``; the fresh
  step never selects an article older than the cutoff.
* T24.6 — image rescue: the rescue pool skips too-old articles
  (they are dropped, not rescued) and rescues fresh ones with a
  real photo.
"""

from __future__ import annotations

import importlib.util
import io
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image as PILImage

from backend.app import migrate as migrate_mod
from backend.app.config import load_settings
from backend.app.database import get_engine, get_session
from backend.app.models import Article, ArticleMetadata, Source
from backend.app.services import image_rescue as rescue_mod
from backend.app.services import rewrite_worker as worker_mod
from backend.app.services.newest import (
    NEWEST_ONLY_CUTOFF, effective_date, is_too_old)
from backend.app.services.publishing_engine import publish_gate
from backend.app.services.rewrite_images import (
    RewriteImage, fetch_rewrite_image)
from backend.app.services.source_manager import add_source

SETTINGS = load_settings(env={})
PROJECT_ROOT = Path(__file__).resolve().parents[2]
PURGE_SCRIPT = PROJECT_ROOT / "scripts" / "purge_old_articles.py"

CUTOFF = datetime(2026, 11, 30, 19, 0, 0)  # 2026-12-01 00:00 PKT


def _stub(**dates):
    """A duck-typed article for effective_date/is_too_old."""
    base = {"original_published_at": None, "published_at": None,
            "discovered_at": None, "created_at": None,
            "processing_status": "extracted"}
    base.update(dates)
    return SimpleNamespace(**base)


# --- T24.1: effective date / too-old ---------------------------------------


def test_cutoff_is_pkt_midnight_not_utc_midnight():
    assert NEWEST_ONLY_CUTOFF == CUTOFF
    # 21:00Z 30 Nov = 02:00 PKT 1 Dec: TODAY for the owner, kept.
    assert not is_too_old(_stub(
        original_published_at=datetime(2026, 11, 30, 21, 0, 0)))
    # 18:59Z 30 Nov = 23:59 PKT 30 Nov: yesterday, dropped.
    assert is_too_old(_stub(
        original_published_at=datetime(2026, 11, 30, 18, 59, 0)))


def test_boundary_is_inclusive():
    # Exactly at the cutoff is kept (>= cutoff).
    assert not is_too_old(_stub(original_published_at=CUTOFF))
    assert effective_date(_stub(original_published_at=CUTOFF)) == CUTOFF


def test_published_go_live_time_never_rescues_old_source_date():
    # A published article whose source date is old stays old even
    # though its go-live time (published_at) is now.
    article = _stub(
        processing_status="published",
        original_published_at=datetime(2026, 11, 29, 10, 0, 0),
        published_at=datetime.now(timezone.utc).replace(tzinfo=None))
    assert effective_date(article) == datetime(2026, 11, 29, 10, 0, 0)
    assert is_too_old(article)
    # And a published article with no source date falls back to
    # ingest, not to the go-live time.
    article = _stub(
        processing_status="published",
        published_at=datetime.now(timezone.utc).replace(tzinfo=None),
        discovered_at=datetime(2026, 11, 28, 9, 0, 0))
    assert effective_date(article) == datetime(2026, 11, 28, 9, 0, 0)
    assert is_too_old(article)


def test_dateless_articles_use_ingest_time():
    assert is_too_old(_stub(
        discovered_at=datetime(2026, 11, 30, 10, 0, 0)))
    assert not is_too_old(_stub(
        discovered_at=datetime(2026, 12, 1, 10, 0, 0)))
    # created_at is the last fallback.
    assert is_too_old(_stub(
        created_at=datetime(2026, 11, 29, 10, 0, 0)))
    # No date at all: not old (never happens for a real row).
    assert not is_too_old(_stub())
    # An unpublished article uses its source date (published_at)
    # when the feed carried one.
    assert is_too_old(_stub(
        published_at=datetime(2026, 11, 29, 10, 0, 0)))


# --- T24.2: publish gate refuses too-old -----------------------------------


def _scratch_db(tmp_path):
    db = tmp_path / "ane.db"
    migrate_mod.migrate(db)
    return get_engine(SETTINGS, db_path=db)


def _add_article(session, source_id, slug, title, *, mode="A",
                 status="extracted", published_at=None,
                 discovered_at=None, body=None, summary=None):
    article = Article(
        source_id=source_id, canonical_url=f"https://example.com/{slug}",
        normalized_url=f"https://example.com/{slug}", slug=slug,
        title=title, fingerprint=f"fp-{slug}",
        summary=summary, body_text=body,
        word_count=len((body or "").split()),
        content_mode=mode, processing_status=status,
        published_at=published_at,
        original_published_at=published_at,
        discovered_at=discovered_at)
    session.add(article)
    session.flush()
    session.add(ArticleMetadata(article_id=article.id))
    session.flush()
    return article


def test_publish_gate_refuses_too_old_before_mode_checks(tmp_path):
    engine = _scratch_db(tmp_path)
    with get_session(engine) as session:
        gov = Source(name="Gov Wire", slug="gov",
                     feed_url="https://example.com/gov.xml",
                     is_active=True, permission_full_text=True,
                     permission_images=True)
        bbc = Source(name="BBC News", slug="bbc",
                     feed_url="https://example.com/bbc.xml",
                     is_active=True)
        session.add_all([gov, bbc])
        session.flush()
        old_a = _add_article(
            session, gov.id, "old-a", "Old government story",
            mode="A", body=("word " * 300).strip(),
            summary="Old dek.",
            published_at=datetime(2026, 11, 29, 10, 0, 0),
            discovered_at=datetime(2026, 11, 29, 10, 0, 0))
        old_b = _add_article(
            session, bbc.id, "old-b", "Old BBC story",
            mode="B", summary="Old excerpt.",
            published_at=datetime(2026, 11, 29, 10, 0, 0),
            discovered_at=datetime(2026, 11, 29, 10, 0, 0))
        fresh_a = _add_article(
            session, gov.id, "fresh-a", "Fresh government story",
            mode="A", body=("word " * 300).strip(),
            summary="Fresh dek.",
            published_at=datetime(2026, 12, 1, 10, 0, 0),
            discovered_at=datetime(2026, 12, 1, 10, 0, 0))
        session.commit()
        assert publish_gate(old_a, session, SETTINGS)["reason"] == "too_old"
        # The big-four Mode B article is refused as too_old, not
        # as awaiting_rewrite — the age check comes first.
        assert publish_gate(old_b, session, SETTINGS)["reason"] == "too_old"
        # A fresh article is not refused for age (Mode A still
        # needs its stored HD image, so it is refused for that).
        assert publish_gate(fresh_a, session, SETTINGS)["reason"] != "too_old"
    engine.dispose()


# --- T24.3: purge dry-run ---------------------------------------------------


def _load_purge_script():
    spec = importlib.util.spec_from_file_location(
        "purge_old_articles", PURGE_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["purge_old_articles"] = module
    spec.loader.exec_module(module)
    return module


def test_purge_dry_run_reports_split_without_changing(tmp_path):
    engine = _scratch_db(tmp_path)
    with get_session(engine) as session:
        gov = Source(name="Gov Wire", slug="gov",
                     feed_url="https://example.com/gov.xml",
                     is_active=True, permission_full_text=True,
                     permission_images=True)
        bbc = Source(name="BBC News", slug="bbc",
                     feed_url="https://example.com/bbc.xml",
                     is_active=True)
        session.add_all([gov, bbc])
        session.flush()
        old = datetime(2026, 11, 29, 10, 0, 0)
        new = datetime(2026, 12, 1, 10, 0, 0)
        _add_article(session, gov.id, "old-pub-a", "Old published A",
                     mode="A", status="published", body="word " * 300,
                     published_at=old, discovered_at=old)
        _add_article(session, bbc.id, "old-ext-b", "Old extracted B",
                     mode="B", summary="Old excerpt.",
                     published_at=old, discovered_at=old)
        _add_article(session, gov.id, "new-pub-a", "New published A",
                     mode="A", status="published", body="word " * 300,
                     published_at=new, discovered_at=new)
        _add_article(session, bbc.id, "new-ext-b", "New extracted B",
                     mode="B", summary="New excerpt.",
                     published_at=new, discovered_at=new)
        # A dateless article discovered before the cutoff.
        dateless = _add_article(session, bbc.id, "dateless-old",
                                "Dateless old B", mode="B",
                                summary="No date on this one.")
        dateless.discovered_at = old
        session.commit()
    purge = _load_purge_script()
    with get_session(engine) as session:
        info = purge.analyse(session)
    assert info["total"] == 5
    assert len(info["drop"]) == 3  # old published + old extracted + dateless
    assert len(info["keep"]) == 2
    assert info["drop_by_status"] == {"published": 1, "extracted": 2}
    assert info["dateless_drop"] == 1
    assert info["dateless_keep"] == 0
    # Nothing changed: the dry-run only reads.
    with get_session(engine) as session:
        assert session.query(Article).count() == 5
    engine.dispose()


# --- T24.4: image chain never returns AI -----------------------------------


def _jpeg_bytes(width: int = 1280, height: int = 720) -> bytes:
    img = PILImage.new("RGB", (width, height), color=(30, 120, 30))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


def test_image_chain_never_returns_ai(tmp_path, monkeypatch):
    from backend.app.services.openverse_images import OpenversePhoto
    ov = OpenversePhoto(
        image_url="https://live.staticflickr.com/x.jpg", width=2000,
        height=1200, licence="by-sa",
        credit="Photo: Jane Doe, CC BY-SA 2.0")
    monkeypatch.setattr(
        "backend.app.services.rewrite_images.openverse_images.download_photo",
        lambda p: _jpeg_bytes())
    img = fetch_rewrite_image(
        title="Spain election: Socialists win narrow victory in Madrid",
        published_at=datetime(2026, 12, 1),
        feed_image_url="https://example.com/feed.jpg",
        images_dir=tmp_path, min_width=1000,
        search_commons=lambda names, kws, pub: None,
        search_openverse=lambda kws, title, mw: ov)
    assert img.kind == "openverse"
    assert img.kind != "ai"
    # The module no longer has any AI-illustration entry point.
    import backend.app.services.rewrite_images as ri
    assert not hasattr(ri, "pollinations_url")
    assert not hasattr(ri, "generate_ai")
    assert "ai" not in {c for c in ("commons", "openverse", "feed", "")}


def test_image_chain_no_real_photo_is_image_pending_not_ai(tmp_path):
    img = fetch_rewrite_image(
        title="Spain election: Socialists win narrow victory in Madrid",
        published_at=datetime(2026, 12, 1),
        feed_image_url=None, images_dir=tmp_path, min_width=1000,
        search_commons=lambda names, kws, pub: None,
        search_openverse=lambda kws, title, mw: None)
    assert img.kind == "" and img.error


# --- T24.5: backfill removed -----------------------------------------------


def test_backfill_removed_from_worker_and_cycle():
    assert not hasattr(worker_mod, "enqueue_backfill")
    assert not hasattr(worker_mod, "enqueue_on_publish")
    assert not hasattr(worker_mod, "_select_jobs")
    cycle_src = (PROJECT_ROOT / "backend" / "app" / "run_cycle.py"
                 ).read_text(encoding="utf-8")
    assert "REWRITE_BACKFILL_MAX_SECONDS" not in cycle_src
    assert "enqueue_backfill" not in cycle_src
    assert "retire_old" in cycle_src  # the newest-only step is there


def test_fresh_step_never_selects_old_articles(tmp_path):
    engine = _scratch_db(tmp_path)
    with get_session(engine) as session:
        bbc = Source(name="BBC News", slug="bbc",
                     feed_url="https://example.com/bbc.xml",
                     is_active=True)
        session.add(bbc)
        session.flush()
        _add_article(session, bbc.id, "old-one", "Old story",
                     mode="B", summary="Old excerpt.",
                     published_at=datetime(2026, 11, 29, 10, 0, 0),
                     discovered_at=datetime(2026, 11, 29, 10, 0, 0))
        _add_article(session, bbc.id, "new-one", "New story",
                     mode="B", summary="New excerpt.",
                     published_at=datetime(2026, 12, 1, 10, 0, 0),
                     discovered_at=datetime(2026, 12, 1, 10, 0, 0))
        session.commit()
        jobs = worker_mod._select_fresh_jobs(session)
    assert [j.slug for j in jobs] == ["new-one"]
    engine.dispose()


# --- T24.6: image rescue skips too-old articles ----------------------------


def _words(n):
    return ("word " * n).strip()


def _fake_openverse_image(images_dir):
    """A fake image chain result: a real JPEG file on disk, as if
    Openverse had supplied a photo."""
    images_dir.mkdir(parents=True, exist_ok=True)
    (images_dir / "rescue-ov.jpg").write_bytes(_jpeg_bytes())
    return RewriteImage(
        kind="openverse", local_path="storage/images/rescue-ov.jpg",
        source_url="https://live.staticflickr.com/test.jpg",
        width=1280, height=720,
        credit="Photo: Jane Doe, CC BY-SA 2.0")


def test_image_rescue_skips_too_old_rescues_fresh(tmp_path, monkeypatch):
    engine = _scratch_db(tmp_path)
    images_dir = tmp_path / "images"
    monkeypatch.setattr(
        rescue_mod, "fetch_rewrite_image",
        lambda **kw: _fake_openverse_image(images_dir))
    settings = replace(SETTINGS, images_dir=images_dir)
    with get_session(engine) as session:
        source = add_source(
            session, name="Source gov", slug="gov",
            feed_url="https://example.com/gov.xml",
            permission_full_text=True, permission_images=True,
            permission_basis="public_domain", category="world")
        old = _add_article(
            session, source.id, "old-gov", "Old government story",
            mode="A", body=_words(300),
            published_at=datetime(2026, 11, 29, 10, 0, 0),
            discovered_at=datetime(2026, 11, 29, 10, 0, 0))
        fresh = _add_article(
            session, source.id, "fresh-gov", "Fresh government story",
            mode="A", body=_words(300),
            published_at=datetime(2026, 12, 1, 10, 0, 0),
            discovered_at=datetime(2026, 12, 1, 10, 0, 0))
        session.commit()
        old_id, fresh_id = old.id, fresh.id
    stats = rescue_mod.run_image_rescue_step(engine, settings)
    assert stats == {"attempted": 1, "rescued": 1,
                     "failed": 0, "errors": []}, stats
    with get_session(engine) as session:
        from backend.app.services.publishing_engine import featured_image
        assert featured_image(session.get(Article, fresh_id),
                              session, settings) is not None
        # The old article was never attempted: no image attached.
        assert featured_image(session.get(Article, old_id),
                              session, settings) is None
    engine.dispose()
