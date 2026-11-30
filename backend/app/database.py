"""SQLite engine/session setup for the Autonomous News Engine.

Design points (all deliberate, all cheap):

* SQLite in WAL mode: readers never block the single writer and the writer
  never blocks readers, which is exactly the Actions pattern (one writer
  run at a time, many concurrent readers: site generator, admin page,
  status checks).
* Foreign keys ON, enforced by SQLite on every connection (SQLite defaults
  them OFF, so this must be set explicitly — test T2.2 proves it).
* ``check_same_thread=False`` plus a generous busy timeout: the engine may
  be used from worker threads inside one process.
* Creating the engine also creates the parent directory of the DB file, so
  a first run on a fresh checkout (no ``data/`` yet) just works.

Schema creation itself is NOT done here: the migration runner
(``backend/app/migrate.py``) owns the schema. The ``create_all`` helper
below exists only for throwaway dev/test databases.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import Engine, event, create_engine
from sqlalchemy.orm import Session, sessionmaker

from backend.app.config import Settings, load_settings

# Pragmas applied to every new SQLite connection.
_PRAGMAS = (
    ("journal_mode", "WAL"),
    ("foreign_keys", "ON"),
    ("synchronous", "NORMAL"),
    # busy_timeout is set from settings (ms); see _apply_pragmas.
)


def _apply_pragmas(dbapi_connection, busy_timeout_ms: int) -> None:
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
    finally:
        cursor.close()


def get_engine(settings: Settings | None = None,
               db_path: str | Path | None = None) -> Engine:
    """Create a SQLAlchemy engine for the SQLite database.

    ``db_path`` overrides ``settings.db_path`` (handy in tests). The parent
    directory is created if missing, so a fresh checkout works. The same
    engine may be shared by concurrent readers; WAL mode keeps them from
    blocking each other or the writer.
    """
    settings = settings or load_settings()
    path = Path(db_path) if db_path is not None else Path(settings.db_path)
    if path.parent != Path("."):
        path.parent.mkdir(parents=True, exist_ok=True)
    busy_timeout_ms = settings.sqlite_busy_timeout_ms

    # Pool sizing (Phase 22, 2026-12-01): the rewrite step runs up
    # to 50 worker threads (settings.rewrite_max_workers), each
    # holding its own session — and therefore its own pooled
    # connection — for the whole job, including the slow provider
    # call. The SQLAlchemy default (QueuePool size 5 + overflow 10
    # = 15 connections, 30 s timeout) starved the step: the first
    # new-code cycle lost 25 of 31 backfill jobs to
    # "QueuePool limit of size 5 overflow 10 reached, connection
    # timed out". 50 + 10 covers the 50 workers plus the main
    # thread and the other steps; WAL mode means readers never
    # block each other, and each job's single write (UPDATE +
    # commit) is milliseconds, so 50 concurrent writers just
    # serialise briefly behind the busy timeout instead of
    # timing out waiting for a connection.
    engine = create_engine(
        f"sqlite:///{path}",
        connect_args={
            "check_same_thread": False,
            "timeout": max(1.0, busy_timeout_ms / 1000.0),
        },
        pool_size=50,
        max_overflow=10,
        pool_timeout=60,
        pool_pre_ping=False,
    )

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection, _connection_record):  # noqa: ANN001, ANN202
        _apply_pragmas(dbapi_connection, busy_timeout_ms)

    return engine


def get_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Return a session factory bound to ``engine``."""
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


@contextmanager
def get_session(engine: Engine | None = None,
                settings: Settings | None = None) -> Iterator[Session]:
    """Yield a session; commit on clean exit, roll back on error.

    Usage::

        with get_session(engine) as session:
            session.add(article)

    If no engine is given one is built from settings (default DB path).
    The caller owns the engine's lifetime; this helper only owns the
    session.
    """
    own_engine = engine is None
    engine = engine or get_engine(settings)
    factory = get_session_factory(engine)
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        if own_engine:
            engine.dispose()


def create_all(engine: Engine) -> None:
    """Create every table from the models (dev/test helper only).

    Production schema changes go through migrations
    (``backend/app/migrate.py``); this is for throwaway databases where
    running the migration files would be pointless ceremony.
    """
    from backend.app.models import Base  # deferred: avoids import cycles

    Base.metadata.create_all(engine)
