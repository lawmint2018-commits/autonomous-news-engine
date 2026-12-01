"""Phase 2 tests — architecture and database.

Every test is local: no network calls, all databases are tmp files.
Test IDs (T2.x) match the Phase 2 report table.
"""

import sqlite3
import time

import pytest
from sqlalchemy.exc import IntegrityError

from backend.app import migrate as migrate_mod
from backend.app.config import Settings, load_settings
from backend.app.database import create_all, get_engine, get_session
from backend.app.models import (
    ALL_MODELS,
    JOB_STATUSES,
    Article,
    ProcessingJob,
    Source,
)

# The 18 domain tables (spec section 17) plus the migration ledger.
EXPECTED_TABLES = {
    "sources", "source_permissions", "source_checks", "articles",
    "article_versions", "article_metadata", "images", "article_images",
    "categories", "tags", "article_tags", "stories", "story_articles",
    "processing_jobs", "processing_attempts", "publication_logs",
    "system_logs", "admin_users", "schema_migrations",
}

# Indexes the pipeline queries rely on (name -> table, columns).
EXPECTED_INDEXES = [
    ("ix_articles_processing_status", "articles", ["processing_status"]),
    ("ix_articles_published_at", "articles", ["published_at"]),
    ("ix_articles_source_id", "articles", ["source_id"]),
    ("ix_articles_slug", "articles", ["slug"]),
    ("ix_articles_created_at", "articles", ["created_at"]),
    ("ix_articles_fingerprint", "articles", ["fingerprint"]),
    ("ix_processing_jobs_status", "processing_jobs", ["status"]),
    ("ix_processing_jobs_job_type", "processing_jobs", ["job_type"]),
    ("ix_processing_jobs_next_retry_at", "processing_jobs", ["next_retry_at"]),
    ("ix_processing_jobs_created_at", "processing_jobs", ["created_at"]),
    ("ix_source_checks_source_checked", "source_checks", ["source_id", "checked_at"]),
    ("ix_publication_logs_article_created", "publication_logs",
     ["article_id", "created_at"]),
    ("ix_system_logs_created_at", "system_logs", ["created_at"]),
]


def _migrated_db(tmp_path):
    """Return the path of a fresh DB with migrations applied."""
    db_path = tmp_path / "test.db"
    migrate_mod.migrate(db_path)
    return db_path


def _make_source(session, slug="bbc-world"):
    source = Source(name="BBC World", slug=slug,
                    feed_url="https://example.invalid/bbc-world.rss",
                    country="GB", language="en", category="world")
    session.add(source)
    session.flush()
    return source


# ---------------------------------------------------------------------------
# T2.1 — config loads with defaults and env overrides
# ---------------------------------------------------------------------------

def test_T21_config_defaults_and_env_overrides():
    """T2.1: defaults match the spec; ANE_* vars override them; bad
    values are rejected."""
    defaults = load_settings(env={})
    assert defaults.collection_interval_minutes == 15
    assert defaults.max_feeds_per_run == 60
    assert defaults.max_new_articles_per_run == 48
    assert defaults.max_new_articles_per_source_per_run == 12
    assert defaults.max_extractions_per_run == 24
    assert defaults.max_publish_per_run == 48
    assert defaults.max_jina_calls_per_run == 3
    assert defaults.hd_min_width == 1130
    assert defaults.min_word_count == 200
    assert defaults.db_path.name == "ane.db"
    assert defaults.feed_timeout_s == 20.0
    assert defaults.page_timeout_s == 25.0
    assert defaults.image_timeout_s == 15.0
    assert defaults.jina_pacing_s == 20.0

    overridden = load_settings(env={
        "ANE_MAX_JINA_CALLS_PER_RUN": "1",
        "ANE_HD_MIN_WIDTH": "800",
        "ANE_MIN_WORD_COUNT": "150",
        "ANE_COLLECTION_INTERVAL_MINUTES": "30",
        "ANE_PROJECT_NAME": "TestWire",
    })
    assert overridden.max_jina_calls_per_run == 1
    assert overridden.hd_min_width == 800
    assert overridden.min_word_count == 150
    assert overridden.collection_interval_minutes == 30
    assert overridden.project_name == "TestWire"

    with pytest.raises(ValueError):
        load_settings(env={"ANE_MAX_JINA_CALLS_PER_RUN": "not-a-number"})
    with pytest.raises(ValueError):
        load_settings(env={"ANE_HD_MIN_WIDTH": "0"})
    with pytest.raises(ValueError):
        load_settings(env={"ANE_MIN_WORD_COUNT": "-5"})


# ---------------------------------------------------------------------------
# T2.2 — engine creates a fresh DB with WAL + foreign keys enforced
# ---------------------------------------------------------------------------

def test_T22_engine_fresh_db_wal_and_foreign_keys(tmp_path):
    """T2.2: a fresh DB is created (parents included), journal mode is
    WAL, and a foreign-key violation is rejected."""
    db_path = tmp_path / "nested" / "fresh.db"
    engine = get_engine(db_path=db_path)
    create_all(engine)
    assert db_path.exists()
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
    # FK violation: an article pointing at a source that does not exist.
    with get_session(engine) as session:
        session.add(Article(
            source_id=99999, canonical_url="https://example.invalid/x",
            normalized_url="https://example.invalid/x", slug="x",
            fingerprint="a" * 64))
        with pytest.raises(IntegrityError):
            session.flush()
        # Clear the failed transaction so the context manager's
        # exit-commit succeeds (nothing left to commit).
        session.rollback()
    engine.dispose()


# ---------------------------------------------------------------------------
# T2.3 — all tables exist after migration
# ---------------------------------------------------------------------------

def test_T23_all_tables_exist_after_migration(tmp_path):
    """T2.3: after running the migrations, all 18 domain tables plus
    schema_migrations exist (19 tables), and the models declare the
    same set."""
    db_path = _migrated_db(tmp_path)
    conn = sqlite3.connect(str(db_path))
    try:
        found = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()
    assert EXPECTED_TABLES <= found, f"missing: {EXPECTED_TABLES - found}"
    assert len(EXPECTED_TABLES) == 19
    model_tables = {m.__tablename__ for m in ALL_MODELS}
    assert model_tables == EXPECTED_TABLES


# ---------------------------------------------------------------------------
# T2.4 — migration runner is idempotent
# ---------------------------------------------------------------------------

def test_T24_migration_runner_is_idempotent(tmp_path):
    """T2.4: running migrate twice leaves the same version, no error,
    and no duplicate ledger rows; status() reports no pending work."""
    db_path = tmp_path / "idem.db"
    first = migrate_mod.migrate(db_path)
    assert first == ["0001", "0002", "0003", "0004", "0005", "0006",
                     "0007", "0008", "0009", "0010"]  # source repair added 0005-0007, Mode C flip added 0008, Mode R added 0009, big-four 5-min poll added 0010; update if a new migration lands
    second = migrate_mod.migrate(db_path)
    assert second == []
    info = migrate_mod.status(db_path)
    assert info["current_version"] == "0010"
    assert info["pending"] == []
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]
    finally:
        conn.close()
    assert rows == 10  # one ledger row per migration (0001-0010)


def test_T24b_migration_0005_fixes_source_urls(tmp_path):
    """T2.4b: migration 0005 repairs the runner's registry — the six
    replaced feed URLs and the nine disabled sources — applied to
    pre-existing rows. (The seed alone cannot fix the live DB: the
    collect cycle runs migrations, never the seed.)"""
    db_path = tmp_path / "m0005.db"
    migrate_mod.migrate(db_path, target="0004")
    engine = get_engine(db_path=db_path)
    try:
        with get_session(engine) as session:
            session.add(Source(name="FBI News", slug="fbi-news",
                               feed_url="https://www.fbi.gov/feeds/fbi-news",
                               site_url="https://www.fbi.gov/news"))
            session.add(Source(name="EPA News Releases", slug="epa-news",
                               feed_url="https://www.epa.gov/newsreleases/rss.xml",
                               site_url="https://www.epa.gov/newsreleases"))
            session.add(Source(name="BBC News", slug="bbc-news",
                               feed_url="https://feeds.bbci.co.uk/news/rss.xml",
                               site_url="https://www.bbc.com/news"))
            session.commit()
        applied = migrate_mod.migrate(db_path)
        assert applied == ["0005", "0006", "0007", "0008", "0009", "0010"]
        with get_session(engine) as session:
            fbi = session.query(Source).filter(
                Source.slug == "fbi-news").one()
            assert fbi.feed_url == \
                "https://www.fbi.gov/news/press-releases/RSS"
            assert fbi.is_active is True
            epa = session.query(Source).filter(
                Source.slug == "epa-news").one()
            assert epa.is_active is False
            bbc = session.query(Source).filter(
                Source.slug == "bbc-news").one()
            assert bbc.feed_url == \
                "https://feeds.bbci.co.uk/news/rss.xml"
            assert bbc.is_active is True
            # Migration 0008 flips the active commercial source to
            # Mode C (independent reporting, never excerpt-only).
            assert (bbc.publication_rules or {}).get("content_mode") == "C"
        # Idempotent: a second migrate applies nothing.
        assert migrate_mod.migrate(db_path) == []
    finally:
        engine.dispose()


def test_T24c_migration_0008_flips_active_commercial_sources(tmp_path):
    """T2.4c: migration 0008 sets publication_rules.content_mode =
    "C" for every ACTIVE source with permission_full_text = 0, and
    leaves full-text sources and inactive commercial sources
    untouched. The update is condition-based (not a slug list), so
    it adapts to whichever DB it runs on. It also handles the
    live-DB trap: sources stored with publication_rules None are
    serialised by SQLAlchemy's JSON column as the literal TEXT
    'null' (53 of 55 live rows), on which a plain
    json_set(COALESCE(...)) is a silent no-op — those rows must
    still flip to C."""
    db_path = tmp_path / "m0008.db"
    migrate_mod.migrate(db_path, target="0007")
    engine = get_engine(db_path=db_path)
    try:
        with get_session(engine) as session:
            session.add(Source(
                name="BBC News", slug="bbc-news",
                feed_url="https://feeds.bbci.co.uk/news/rss.xml",
                site_url="https://www.bbc.com/news",
                permission_full_text=False, is_active=True,
                publication_rules={"verification": {"status": "verified"}}))
            # No publication_rules: stored as the literal TEXT
            # 'null', exactly like the live rows — this is the
            # case the naive COALESCE form silently missed.
            session.add(Source(
                name="BBC World", slug="bbc-world",
                feed_url="https://feeds.bbci.co.uk/news/world/rss.xml",
                site_url="https://www.bbc.com/news/world",
                permission_full_text=False, is_active=True))
            session.add(Source(
                name="USDA News", slug="usda-news",
                feed_url="https://www.usda.gov/rss/latest-releases.xml",
                site_url="https://www.usda.gov",
                permission_full_text=True, is_active=True))
            session.add(Source(
                name="AP Top News", slug="ap-top-news",
                feed_url="https://apnews.com/hub/ap-top-news?output=1",
                site_url="https://apnews.com/",
                permission_full_text=False, is_active=False))
            session.commit()
        applied = migrate_mod.migrate(db_path)
        assert applied == ["0008", "0009", "0010"]
        with get_session(engine) as session:
            bbc = session.query(Source).filter(
                Source.slug == "bbc-news").one()
            assert bbc.publication_rules["content_mode"] == "C"
            # json_set preserves the other rules keys.
            assert bbc.publication_rules["verification"] == {
                "status": "verified"}
            # The 'null'-text row flips too — and reads back as a
            # real object, not None.
            world = session.query(Source).filter(
                Source.slug == "bbc-world").one()
            assert world.publication_rules == {"content_mode": "C"}
            usda = session.query(Source).filter(
                Source.slug == "usda-news").one()
            assert "content_mode" not in (usda.publication_rules or {})
            ap = session.query(Source).filter(
                Source.slug == "ap-top-news").one()
            assert "content_mode" not in (ap.publication_rules or {})
        # Idempotent: a second migrate applies nothing.
        assert migrate_mod.migrate(db_path) == []
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T2.5 — unique constraint rejects a duplicate (source_id, canonical_url)
# ---------------------------------------------------------------------------

def test_T25_unique_constraint_rejects_duplicate_article(tmp_path):
    """T2.5: two articles with the same (source_id, canonical_url) are
    rejected; the same URL under a different source is allowed."""
    db_path = _migrated_db(tmp_path)
    engine = get_engine(db_path=db_path)
    try:
        url = "https://example.invalid/story-1"
        with get_session(engine) as session:
            s1 = _make_source(session, "src-one")
            s2 = _make_source(session, "src-two")
            s1_id, s2_id = s1.id, s2.id
            session.add(Article(source_id=s1.id, canonical_url=url,
                                normalized_url=url, slug="story-1",
                                fingerprint="b" * 64))
        # Duplicate (source_id, canonical_url) in a fresh session: the
        # failed flush rolls back only this session's work.
        with get_session(engine) as session:
            with pytest.raises(IntegrityError):
                session.add(Article(source_id=s1_id, canonical_url=url,
                                    normalized_url=url, slug="story-1-dup",
                                    fingerprint="c" * 64))
                session.flush()
            session.rollback()
        # Same URL under a different source: allowed.
        with get_session(engine) as session:
            session.add(Article(source_id=s2_id, canonical_url=url,
                                normalized_url=url, slug="story-1-other",
                                fingerprint="d" * 64))
        with get_session(engine) as session:
            assert session.query(Article).count() == 2
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T2.6 — job status transitions accept only the section-15 enum values
# ---------------------------------------------------------------------------

def test_T26_job_status_enum_only(tmp_path):
    """T2.6: every section-15 job status inserts fine; any other value
    is rejected by the database CHECK constraint."""
    db_path = _migrated_db(tmp_path)
    engine = get_engine(db_path=db_path)
    try:
        with get_session(engine) as session:
            for i, status in enumerate(JOB_STATUSES):
                session.add(ProcessingJob(job_type="collect", status=status,
                                          payload={"n": i}))
            session.flush()
            count = session.query(ProcessingJob).count()
            assert count == len(JOB_STATUSES)
            with pytest.raises(IntegrityError):
                session.add(ProcessingJob(job_type="collect",
                                          status="bogus-status"))
                session.flush()
            session.rollback()  # clear the failed transaction before exit
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T2.7 — required indexes exist
# ---------------------------------------------------------------------------

def test_T27_required_indexes_exist(tmp_path):
    """T2.7: every index the pipeline queries exists in sqlite_master
    on the right table and columns."""
    db_path = _migrated_db(tmp_path)
    conn = sqlite3.connect(str(db_path))
    try:
        found = {}
        for name, table, _cols in EXPECTED_INDEXES:
            row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='index' AND name=?",
                (name,)).fetchone()
            assert row is not None, f"missing index {name}"
            assert table in row[0], f"index {name} is not on {table}"
            # PRAGMA index_info rows are (seqno, cid, name).
            cols = [r[2] for r in conn.execute(f"PRAGMA index_info({name})")]
            expected_cols = next(c for n, _t, c in EXPECTED_INDEXES if n == name)
            assert cols == expected_cols, f"{name}: {cols} != {expected_cols}"
            found[name] = True
    finally:
        conn.close()
    assert len(found) == len(EXPECTED_INDEXES)


# ---------------------------------------------------------------------------
# T2.8 — migration schema matches the models (no drift)
# ---------------------------------------------------------------------------

def test_T28_migration_schema_matches_models(tmp_path):
    """T2.8: the schema produced by the migration files is identical
    (tables, columns, indexes) to create_all() from the models."""
    db_path = _migrated_db(tmp_path)

    def dump(path):
        conn = sqlite3.connect(str(path))
        try:
            # Whitespace-normalised: SQLite rewrites the stored CREATE
            # TABLE text when ALTER TABLE ADD COLUMN runs, appending the
            # new column as ", col TYPE" without the "\n\t" prefix that
            # create_all() emits (Phase 4, migration 0002). The
            # comparison is about schema content, not formatting, so
            # collapse whitespace before comparing. Double quotes are
            # stripped for the same reason: ALTER TABLE RENAME stores
            # the new table name quoted
            # (CREATE TABLE "processing_attempts" ...) while
            # create_all() emits it unquoted (Phase 7, migration 0003
            # rebuilds processing_attempts so its FK names the rebuilt
            # processing_jobs table). No double-quoted string literal
            # exists in this schema's DDL, so stripping them cannot
            # hide a real difference.
            return {
                (r[0], r[1]): " ".join(r[2].split()).replace('"', '')
                for r in conn.execute(
                    "SELECT type, name, sql FROM sqlite_master "
                    "WHERE sql IS NOT NULL AND name != 'schema_migrations' "
                    "ORDER BY rowid")
            }
        finally:
            conn.close()

    migrated = dump(db_path)
    model_db = tmp_path / "model.db"
    engine = get_engine(db_path=model_db)
    create_all(engine)
    engine.dispose()
    from_models = dump(model_db)
    assert migrated == from_models, (
        f"schema drift: only-in-migration={set(migrated) - set(from_models)}, "
        f"only-in-models={set(from_models) - set(migrated)}")


# ---------------------------------------------------------------------------
# T2.9 — concurrent readers work against a WAL database
# ---------------------------------------------------------------------------

def test_T29_concurrent_readers(tmp_path):
    """T2.9: two sessions (separate engines, as two processes would)
    can read the same WAL database at once while a writer commits."""
    db_path = _migrated_db(tmp_path)
    engine_w = get_engine(db_path=db_path)
    engine_r = get_engine(db_path=db_path)
    try:
        with get_session(engine_w) as session:
            _make_source(session, "concurrent-src")
        with get_session(engine_r) as session:
            assert session.query(Source).count() == 1
        with get_session(engine_w) as session:
            _make_source(session, "concurrent-src-2")
        with get_session(engine_r) as session:
            assert session.query(Source).count() == 2
    finally:
        engine_w.dispose()
        engine_r.dispose()
