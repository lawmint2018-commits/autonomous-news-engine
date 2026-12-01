"""Phase 25 tests — the 10-minute sync bar (owner order 2026-12-01).

The measured latency before this phase was newest_story_latency_s
18-28 min (avg ~22): feed latency ~14 min (most of it poll wait —
sources were only due every other cycle at a 15-min interval) +
discovered-to-live ~15 min (the 300 s rewrite step filled the whole
cycle, and jobs that missed its budget waited a full extra cycle to
publish). Phase 25 attacks both: big-four poll interval 15 -> 5 min
(due every cycle) and the rewrite budget 300 -> 150 s (pace cap 3,
cycle ~3 min, chain cadence ~6 min, sleep 60 s). The pace cap math
Phase 25b (same day): the rewrite selection orders by SOURCE date,
not discovery time, and never-attempted before previously-failed.
Discovery time is a bad proxy for source date — a feed batch inserts
its items oldest-last, and the commerce flood (CNN deals, re-listed
every cycle) is always the most recently discovered, so it ate the
3-per-cycle budget and then failed to fetch (CNN 403 / Jina
blocked) while the freshest dated news waited.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from backend.app import run_cycle as run_cycle_mod
from backend.app.services.rewrite_worker import _pace_cap


def test_phase25_budget_and_pace_cap():
    """The fresh rewrite budget is 150 s and the pace cap it implies
    is 3 (not the Phase 24 300 s / cap 7)."""
    assert run_cycle_mod.REWRITE_FRESH_MAX_SECONDS == 150.0
    assert _pace_cap(150.0) == 3
    assert _pace_cap(300.0) == 7  # the formula itself is unchanged
    assert _pace_cap(180.0) == 4


def test_phase25_ordering_is_pure_newest_first(tmp_path, monkeypatch):
    """With a small pace cap the step attempts the globally freshest
    articles — not one per source (the old round-robin). The 10-minute
    bar is about the single freshest story, which must always be
    attempted even when it shares a source with other fresh items.

    Fake providers: the pace cap does not apply to them, so pass
    pace_cap=2 explicitly to prove the ORDER of the attempted jobs.
    """
    from backend.app.config import Settings
    from backend.app.database import get_engine, get_session
    from backend.app.models import Article, Source
    from backend.app.services.rewrite_worker import run_rewrite_step

    db = tmp_path / "t25.db"
    settings = Settings(db_path=db, dist_dir=tmp_path / "dist",
                        images_dir=tmp_path / "images")
    engine = get_engine(settings, db_path=db)
    from backend.app.migrate import migrate
    migrate(db)

    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with get_session(engine) as s:
        bbc = Source(name="BBC News", slug="bbc-news",
                     feed_url="https://feeds.bbci.co.uk/news/rss.xml",
                     site_url="https://www.bbc.com/news", country="GB",
                     category="world", is_active=True)
        cnn = Source(name="CNN Top Stories", slug="cnn-top-stories",
                     feed_url="https://www.cnn.com/sitemap/news.xml",
                     feed_format="sitemap",
                     site_url="https://www.cnn.com/", country="US",
                     category="world", is_active=True)
        s.add_all([bbc, cnn])
        s.flush()
        # Two fresh BBC articles (newest) and two older CNN ones.
        # Round-robin would attempt one BBC + one CNN; newest-first
        # attempts both BBC articles.
        arts = []
        for i, (src, mins) in enumerate(
                [(bbc, 1), (bbc, 2), (cnn, 30), (cnn, 31)]):
            a = Article(
                source_id=src.id, canonical_url=f"https://x/{i}",
                normalized_url=f"https://x/{i}", slug=f"t25-{i}",
                title=f"T25 story {i}",
                fingerprint=f"t25fp{i}",
                processing_status="extracted", content_mode="B",
                discovered_at=now - timedelta(minutes=mins),
                original_published_at=now - timedelta(minutes=mins),
                body_text=("word " * 300).strip(), word_count=300,
                summary="dek", rewrite_status="none")
            s.add(a)
            arts.append(a)
        s.commit()
        ids = [a.id for a in arts]

    class FakeProvider:
        name = "fake"

        def rewrite(self, prompt):
            class R:
                ok = True
                text = ("Fresh rewritten story. " * 40).strip()
                model = "fake"
                error = ""
                retryable = False
            return R()

    stats = run_rewrite_step(engine, settings,
                             providers=[FakeProvider()],
                             max_seconds=60, pace_cap=2)
    assert stats["attempted"] == 2, stats
    # The two attempted jobs are the two BBC articles (the globally
    # freshest), not one BBC + one CNN.
    with get_session(engine) as s:
        attempted = [a.id for a in s.query(Article).filter(
            Article.rewrite_attempts >= 1).all()]
    assert set(attempted) == set(ids[:2]), attempted


def test_phase25b_ordering_is_source_date_not_discovery(tmp_path, monkeypatch):
    """Phase 25b: the rewrite selection orders by SOURCE date, not
    discovery time, and never-attempted before previously-failed.

    The 10-minute bar is measured on source date, and discovery time
    is a bad proxy: a feed batch inserts its items oldest-last, so
    the newest-discovered items are the oldest in the feed, and the
    commerce flood (CNN deals, re-listed every cycle) is always the
    most recently discovered — and then fails to fetch (CNN 403 /
    Jina blocked), eating the 3-per-cycle budget while the freshest
    dated news waits. With pace_cap=2 the step must attempt the two
    dated, never-attempted articles — not the dateless deal
    discovered a minute ago, and not the dated article that already
    failed once.
    """
    from datetime import datetime, timedelta, timezone

    from backend.app.config import Settings
    from backend.app.database import get_engine, get_session
    from backend.app.migrate import migrate
    from backend.app.models import Article, Source
    from backend.app.services.rewrite_worker import run_rewrite_step

    db = tmp_path / "t25b.db"
    settings = Settings(db_path=db, dist_dir=tmp_path / "dist",
                        images_dir=tmp_path / "images")
    engine = get_engine(settings, db_path=db)
    migrate(db)

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with get_session(engine) as s:
        bbc = Source(name="BBC News", slug="bbc-news",
                     feed_url="https://feeds.bbci.co.uk/news/rss.xml",
                     site_url="https://www.bbc.com/news", country="GB",
                     category="world", is_active=True)
        cnn = Source(name="CNN Top Stories", slug="cnn-top-stories",
                     feed_url="https://www.cnn.com/sitemap/news.xml",
                     feed_format="sitemap",
                     site_url="https://www.cnn.com/", country="US",
                     category="world", is_active=True)
        s.add_all([bbc, cnn])
        s.flush()
        # A: fresh dated news, never attempted.
        # B: older dated news, never attempted.
        # C: dateless deal, discovered a minute ago, never attempted.
        # D: dated news, already failed once (pending).
        specs = [
            (bbc, 2, 2, 0, "none", "t25b-a"),
            (bbc, 60, 60, 0, "none", "t25b-b"),
            (cnn, 1, None, 0, "none", "t25b-c"),
            (bbc, 5, 5, 1, "pending", "t25b-d"),
        ]
        arts = []
        for src, disc_mins, src_mins, attempts, status, slug in specs:
            a = Article(
                source_id=src.id, canonical_url=f"https://x/{slug}",
                normalized_url=f"https://x/{slug}", slug=slug,
                title=f"T25b story {slug}",
                fingerprint=f"t25bfp{slug}",
                processing_status="extracted", content_mode="B",
                discovered_at=now - timedelta(minutes=disc_mins),
                original_published_at=(
                    None if src_mins is None
                    else now - timedelta(minutes=src_mins)),
                body_text=("word " * 300).strip(), word_count=300,
                summary="dek", rewrite_status=status,
                rewrite_attempts=attempts)
            s.add(a)
            arts.append(a)
        s.commit()
        ids = [a.id for a in arts]

    class FakeProvider:
        name = "fake"

        def rewrite(self, prompt):
            class R:
                ok = True
                text = ("Fresh rewritten story. " * 40).strip()
                model = "fake"
                error = ""
                retryable = False
            return R()

    stats = run_rewrite_step(engine, settings,
                             providers=[FakeProvider()],
                             max_seconds=60, pace_cap=2)
    assert stats["attempted"] == 2, stats
    # A (fresh dated, never attempted) and B (older dated, never
    # attempted) — not C (dateless, discovered most recently) and
    # not D (dated but already failed once, so its count stays 1).
    with get_session(engine) as s:
        after = {a.id: a.rewrite_attempts
                 for a in s.query(Article).all()}
    assert after[ids[0]] == 1, after
    assert after[ids[1]] == 1, after
    assert after[ids[2]] == 0, after
    assert after[ids[3]] == 1, after


def test_phase25_migration_0010_sets_big4_to_5min(tmp_path):
    """Migration 0010 sets exactly the eight big-four sources to a
    5-minute poll interval and leaves every other source alone; it
    is idempotent."""
    from backend.app.migrate import migrate, status

    db = tmp_path / "t25mig.db"
    # A fresh DB with the pre-0010 schema + the big-four rows at 15.
    from backend.app.config import Settings
    from backend.app.database import get_engine, get_session
    from backend.app.models import Source
    settings = Settings(db_path=db, dist_dir=tmp_path / "dist",
                        images_dir=tmp_path / "images")
    engine = get_engine(settings, db_path=db)
    # Apply migrations 0001-0009 only (target just below 0010).
    migrate(db, target="0009")
    assert "0010" in [m.version for m in
                       __import__("backend.app.migrate", fromlist=["x"]).discover_migrations()]
    with get_session(engine) as s:
        for name in ("BBC News", "CNN Top Stories", "Al Jazeera"):
            s.add(Source(name=name, slug=name.lower().replace(" ", "-"),
                         feed_url=f"https://example.com/{name}",
                         site_url="https://example.com", country="GB",
                         category="world", is_active=True,
                         collection_interval_minutes=15))
        s.add(Source(name="Other Source", slug="other-source",
                     feed_url="https://example.com/other",
                     site_url="https://example.com", country="GB",
                     category="world", is_active=True,
                     collection_interval_minutes=15))
        s.commit()
    applied = migrate(db)
    assert applied == ["0010"], applied
    assert migrate(db) == []  # idempotent
    with get_session(engine) as s:
        rows = {r.name: r.collection_interval_minutes
                for r in s.query(Source).all()}
    assert rows["BBC News"] == 5
    assert rows["CNN Top Stories"] == 5
    assert rows["Al Jazeera"] == 5
    assert rows["Other Source"] == 15


def test_phase25_seed_sets_big4_interval(tmp_path, monkeypatch):
    """The registry carries the 5-minute interval for the big four,
    so a re-seed does not revert migration 0010."""
    from backend.app.config import Settings
    from backend.app.database import get_engine, get_session
    from backend.app.models import Source
    from backend.app.seed_sources import seed

    db = tmp_path / "t25seed.db"
    settings = Settings(db_path=db, dist_dir=tmp_path / "dist",
                        images_dir=tmp_path / "images")
    engine = get_engine(settings, db_path=db)
    from backend.app.migrate import migrate
    migrate(db)
    with get_session(engine) as s:
        seed(s)
        s.commit()
        rows = {r.name: r.collection_interval_minutes
                for r in s.query(Source).filter(
                    Source.name.in_(("BBC News", "BBC World",
                                     "BBC Technology", "CNN Top Stories",
                                     "The Guardian World", "The Guardian US",
                                     "The Guardian Technology",
                                     "Al Jazeera"))).all()}
    assert len(rows) == 8, rows
    assert all(v == 5 for v in rows.values()), rows
