"""Migration runner for the Autonomous News Engine.

Why no Alembic: this is a single-file SQLite database, owned by one
project, migrated by GitHub Actions. Alembic adds a dependency, a
``env.py`` / ``script.py.mako`` scaffold, and autogenerate machinery we
do not need; a ~150-line runner that applies numbered ``.sql`` files in
order, inside one transaction each, and records them in
``schema_migrations`` does the whole job and can be read in one sitting.
If the project ever grows a second database or a live server, revisit.

Rules:
* Migration files live in ``backend/migrations/`` and are named
  ``NNNN_description.sql`` (``NNNN`` = zero-padded sequence). They run in
  filename order. Never edit an applied migration; add a new one.
* Each file runs inside a single transaction: all-or-nothing. The
  version row is written in the same transaction, so a half-applied
  migration can never be recorded as done.
* The runner is idempotent: re-running applies nothing and exits 0.
* ``schema_migrations`` itself is owned by the runner (created with
  ``CREATE TABLE IF NOT EXISTS``) and is NOT part of any migration file.
* ``status`` reports the current version and pending files without
  applying anything (safe to run anywhere, including read-only checks).

CLI::

    python -m backend.app.migrate status [--db PATH]
    python -m backend.app.migrate migrate [--db PATH]
"""

from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path

from backend.app.config import load_settings

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
FILENAME_RE = re.compile(r"^(\d+)_([a-z0-9_]+)\.sql$")

CREATE_LEDGER_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version VARCHAR(50) NOT NULL,
    description VARCHAR(255),
    applied_at DATETIME NOT NULL,
    PRIMARY KEY (version)
)
"""


@dataclass(frozen=True)
class Migration:
    version: str
    description: str
    path: Path

    @property
    def label(self) -> str:
        return f"{self.version}_{self.description}"


def discover_migrations(migrations_dir: Path = MIGRATIONS_DIR) -> list[Migration]:
    """Return all migration files in order. Raises on a bad filename or a
    duplicate version number — a broken migration directory must fail
    loudly, never silently skip a file."""
    found: list[Migration] = []
    seen: set[str] = set()
    for path in sorted(migrations_dir.glob("*.sql")):
        match = FILENAME_RE.match(path.name)
        if not match:
            raise ValueError(
                f"Migration file {path.name} does not match "
                f"NNNN_description.sql (lowercase, underscores only)")
        version, description = match.groups()
        if version in seen:
            raise ValueError(f"Duplicate migration version {version} "
                             f"({path.name})")
        seen.add(version)
        found.append(Migration(version=version, description=description, path=path))
    return found


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def _ensure_ledger(conn: sqlite3.Connection) -> None:
    conn.execute(CREATE_LEDGER_SQL)


def get_applied_versions(conn: sqlite3.Connection) -> set[str]:
    _ensure_ledger(conn)
    rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
    return {row[0] for row in rows}


def get_current_version(db_path: Path) -> str | None:
    """Highest applied version, or None if no migration has ever run."""
    if not db_path.exists():
        return None
    with _connect(db_path) as conn:
        applied = get_applied_versions(conn)
    return max(applied) if applied else None


def list_pending(db_path: Path,
                 migrations_dir: Path = MIGRATIONS_DIR) -> list[Migration]:
    """Migrations not yet applied, in order. Never applies anything."""
    migrations = discover_migrations(migrations_dir)
    if not db_path.exists():
        return migrations
    with _connect(db_path) as conn:
        applied = get_applied_versions(conn)
    return [m for m in migrations if m.version not in applied]


def _split_statements(sql: str) -> list[str]:
    """Split a migration file into individual statements, using SQLite's
    own statement-completeness check so semicolons inside string
    literals cannot split a statement. Comments and blank lines are
    dropped."""
    statements: list[str] = []
    buf = ""
    for line in sql.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        buf += line + "\n"
        if sqlite3.complete_statement(buf):
            statements.append(buf.strip())
            buf = ""
    if buf.strip():
        raise ValueError("Migration ends with an incomplete SQL statement: "
                         f"{buf[:120]!r}")
    return statements


def apply_migration(conn: sqlite3.Connection, migration: Migration) -> None:
    """Apply one migration inside the caller's transaction and record it
    in the ledger in the same transaction. Raises on any failure; the
    caller rolls back."""
    sql = migration.path.read_text(encoding="utf-8")
    for statement in _split_statements(sql):
        conn.execute(statement)
    conn.execute(
        "INSERT INTO schema_migrations (version, description, applied_at) "
        "VALUES (?, ?, datetime('now'))",
        (migration.version, migration.description),
    )


def migrate(db_path: Path | None = None,
            migrations_dir: Path = MIGRATIONS_DIR,
            target: str | None = None) -> list[str]:
    """Apply all pending migrations (up to ``target`` version if given).
    Idempotent: a second run applies nothing and returns []. Returns the
    list of versions applied by this call."""
    settings_db = load_settings().db_path if db_path is None else Path(db_path)
    pending = list_pending(settings_db, migrations_dir)
    if target is not None:
        pending = [m for m in pending if m.version <= target]
    if not pending:
        return []
    applied: list[str] = []
    with _connect(settings_db) as conn:
        _ensure_ledger(conn)
        conn.commit()  # close the ledger's implicit transaction first
        for migration in pending:
            try:
                conn.execute("BEGIN IMMEDIATE")
                apply_migration(conn, migration)
                conn.commit()
            except Exception as exc:
                conn.rollback()
                raise RuntimeError(
                    f"Migration {migration.label} failed; rolled back, "
                    f"no version recorded") from exc
            applied.append(migration.version)
    return applied


def status(db_path: Path | None = None,
           migrations_dir: Path = MIGRATIONS_DIR) -> dict:
    """Report migration state without changing anything."""
    db = load_settings().db_path if db_path is None else Path(db_path)
    migrations = discover_migrations(migrations_dir)
    if not db.exists():
        applied: set[str] = set()
    else:
        with _connect(db) as conn:
            applied = get_applied_versions(conn)
    pending = [m for m in migrations if m.version not in applied]
    return {
        "db_path": str(db),
        "current_version": max(applied) if applied else None,
        "applied": sorted(applied),
        "pending": [m.label for m in pending],
        "total_migrations": len(migrations),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["status", "migrate"],
                        help="status: report only; migrate: apply pending")
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite DB path (default: from ANE_DB_PATH "
                             "or data/ane.db)")
    parser.add_argument("--target", default=None,
                        help="migrate only up to this version (inclusive)")
    args = parser.parse_args(argv)
    if args.command == "status":
        info = status(args.db)
        print(f"db: {info['db_path']}")
        print(f"current version: {info['current_version'] or '(none)'}")
        print(f"applied: {info['applied'] or '(none)'}")
        print(f"pending: {info['pending'] or '(none)'}")
        print(f"total migrations: {info['total_migrations']}")
        return 0
    applied = migrate(args.db, target=args.target)
    if applied:
        print(f"Applied migrations: {applied}")
    else:
        print("No pending migrations; database is up to date.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
