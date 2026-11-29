"""Health checks (Phase 11, spec section 27).

:func:`health_check` reads the real database and filesystem and
returns the system's health as a plain dict::

    {"status": "healthy" | "degraded" | "failed" | "disabled",
     "checked_at": "<ISO-8601 UTC>",
     "errors": [{"section": "<name>", "error": "<message>"}, ...],
     "checks": {
       "database": {"ok", "tables", "size_bytes", "integrity"},
       "scheduler": {"last_cycle_at", "age_min", "ok"},
       "queue": {"pending", "processing", "failed", "stuck", "ok"},
       "sources": {"total", "active", "healthy", "failed",
                   "never_checked"},
       "images": {"count", "dir_size_mb", "ok"},
       "publishing": {"published_total", "last_deploy_at", "ok"},
       "disk": {"free_mb", "ok"}}}

Status rules (documented here and in PHASE11-REPORT.md):

* ``disabled`` — the scheduler has never run: no ``last_cycle.json``
  AND no successful collection AND no source checks at all. (A
  fresh, never-run install is disabled, not failed. An existing
  but unreadable/corrupt database is ``failed``, not ``disabled``
  — the precedence is: corrupt DB > never-run > everything else.)
* ``failed`` — the database is unreadable (integrity check fails,
  file missing, or no tables), OR the queue has stuck jobs
  (``processing`` with an expired lease), OR no successful
  collection in the last 24 hours.
* ``degraded`` — any source's most recent check failed, OR failed
  jobs exist, OR free disk is below the warning threshold
  (default 500 MB).
* ``healthy`` — none of the above.

A valid empty feed response is NOT a failure: a source whose most
recent check is ``empty`` counts as neither healthy nor failed
(the same rule the Phase 10 dashboard uses).

The check never raises for a bad database: an unreadable DB is
reported as ``failed`` with the database section explaining why,
and the other sections report best-effort zeros. Sections are
checked independently — a failure in one (for example a column a
later migration adds, such as ``lease_expires_at`` from 0003 on a
database still at 0001) is recorded in ``errors`` and never blanks
the sections after it; the lease query is skipped entirely when
the column does not exist.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from backend.app.config import PROJECT_ROOT, Settings, load_settings

#: No successful collection within this many minutes -> failed.
COLLECTION_STALE_MINUTES = 24 * 60

#: Scheduler is "ok" when the last cycle finished within this many
#: minutes (two missed 15-minute cycles).
SCHEDULER_OK_MINUTES = 30


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _parse_time(value) -> datetime | None:
    """Parse an ISO-8601 string (``Z`` suffix allowed) or a stored
    naive datetime; anything else -> None."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None) if value.tzinfo else value
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed.replace(tzinfo=None) if parsed.tzinfo else parsed
    return None


def _age_min(when: datetime | None, now: datetime) -> float | None:
    if when is None:
        return None
    return round((now - when).total_seconds() / 60.0, 2)


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _db_tables(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()
    return [row[0] for row in rows]


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    """Column names of ``table`` (empty set when the table is absent).

    The live database may sit at an older migration than the code
    (e.g. no ``lease_expires_at`` before 0003), so callers that
    touch newer columns must check first instead of assuming them.
    """
    try:
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    except sqlite3.Error:
        return set()
    return {row[1] for row in rows}


def health_check(db_path: str | Path, settings: Settings | None = None,
                 now: datetime | None = None,
                 last_cycle_at: str | datetime | None = None) -> dict:
    """Compute the health dict for ``db_path``.

    ``last_cycle_at`` overrides the cycle time read from
    ``<db-parent>/last_cycle.json`` (``run_cycle`` passes its own
    just-finished time so the health file it writes is current,
    not one cycle stale). ``now`` is injectable for tests.
    """
    settings = settings or load_settings()
    now = now or _utcnow_naive()
    db_path = Path(db_path)
    parent = db_path.parent

    # -- database -----------------------------------------------------
    database: dict = {"ok": False, "tables": 0, "size_bytes": 0,
                      "integrity": None}
    conn: sqlite3.Connection | None = None
    try:
        database["size_bytes"] = (
            db_path.stat().st_size if db_path.is_file() else 0)
    except OSError:
        database["size_bytes"] = 0
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True,
                                timeout=5)
        integrity_rows = conn.execute("PRAGMA integrity_check").fetchall()
        integrity = (integrity_rows[0][0] if integrity_rows else None)
        database["integrity"] = integrity
        tables = _db_tables(conn)
        database["tables"] = len(tables)
        database["ok"] = (integrity == "ok" and len(tables) > 0)
    except (sqlite3.Error, OSError) as exc:
        database["integrity"] = f"unreadable: {exc}"
        database["ok"] = False

    # -- sections that need the database ------------------------------
    scheduler = {"last_cycle_at": None, "age_min": None, "ok": False}
    queue = {"pending": 0, "processing": 0, "failed": 0, "stuck": 0,
             "ok": False}
    sources = {"total": 0, "active": 0, "healthy": 0, "failed": 0,
               "never_checked": 0}
    images = {"count": 0, "dir_size_mb": 0.0, "ok": True}
    publishing = {"published_total": 0, "last_deploy_at": None,
                  "ok": True}
    last_success_at: datetime | None = None
    total_checks = 0
    # Per-section failures are recorded in ``errors`` and leave that
    # section at its best-effort defaults — one section's failure
    # (e.g. a column a newer migration adds) must never blank the
    # sections after it. A single blanket try/except hid exactly
    # this: on the live 0001 database the lease query failed and the
    # sources section silently reported zero.
    errors: list[dict] = []
    if conn is not None and database["ok"]:
        try:
            # Scheduler: last_cycle.json first (the cycle's own
            # record), else the override passed by the caller.
            cycle_at = _parse_time(last_cycle_at)
            if cycle_at is None:
                cycle_doc = _read_json(parent / "last_cycle.json")
                if cycle_doc is not None:
                    cycle_at = _parse_time(
                        cycle_doc.get("finished_at")
                        or cycle_doc.get("started_at"))
            scheduler["last_cycle_at"] = (
                cycle_at.strftime("%Y-%m-%dT%H:%M:%SZ") if cycle_at else None)
            scheduler["age_min"] = _age_min(cycle_at, now)
            scheduler["ok"] = (scheduler["age_min"] is not None
                               and scheduler["age_min"] <= SCHEDULER_OK_MINUTES)
        except sqlite3.Error as exc:
            errors.append({"section": "scheduler", "error": str(exc)})

        try:
            # Queue. The lease columns arrive with migration 0003;
            # a database at 0001/0002 has no leases, so no job can
            # be stuck by an expired lease there (stuck = 0).
            rows = conn.execute(
                "SELECT status, COUNT(*) FROM processing_jobs "
                "GROUP BY status").fetchall()
            by_status = {row[0]: row[1] for row in rows}
            queue["pending"] = by_status.get("pending", 0)
            queue["processing"] = by_status.get("processing", 0)
            queue["failed"] = by_status.get("failed", 0)
            if "lease_expires_at" in _table_columns(
                    conn, "processing_jobs"):
                stuck_rows = conn.execute(
                    "SELECT COUNT(*) FROM processing_jobs WHERE "
                    "status = 'processing' AND lease_expires_at IS NOT NULL "
                    "AND lease_expires_at < ?",
                    (now.strftime("%Y-%m-%d %H:%M:%S"),)).fetchone()
                queue["stuck"] = stuck_rows[0] if stuck_rows else 0
            else:
                queue["stuck"] = 0
            queue["ok"] = queue["stuck"] == 0
        except sqlite3.Error as exc:
            errors.append({"section": "queue", "error": str(exc)})

        try:
            # Sources: health is each source's MOST RECENT check.
            src_rows = conn.execute(
                "SELECT id, is_active FROM sources").fetchall()
            sources["total"] = len(src_rows)
            sources["active"] = sum(1 for row in src_rows if row[1])
            for source_id, _active in src_rows:
                last = conn.execute(
                    "SELECT status FROM source_checks WHERE source_id = ? "
                    "ORDER BY checked_at DESC LIMIT 1",
                    (source_id,)).fetchone()
                if last is None:
                    sources["never_checked"] += 1
                elif last[0] == "ok":
                    sources["healthy"] += 1
                elif last[0] in ("error", "timeout", "blocked"):
                    sources["failed"] += 1
                # "empty" counts as neither (valid empty feed).
        except sqlite3.Error as exc:
            errors.append({"section": "sources", "error": str(exc)})

        try:
            # Last successful collection + total checks.
            row = conn.execute(
                "SELECT MAX(last_success_at) FROM sources").fetchone()
            last_success_at = _parse_time(row[0]) if row else None
            total_checks = conn.execute(
                "SELECT COUNT(*) FROM source_checks").fetchone()[0]
        except sqlite3.Error as exc:
            errors.append({"section": "collection", "error": str(exc)})

        try:
            # Images.
            images["count"] = conn.execute(
                "SELECT COUNT(*) FROM images").fetchone()[0]
        except sqlite3.Error as exc:
            errors.append({"section": "images", "error": str(exc)})

        try:
            # Publishing.
            publishing["published_total"] = conn.execute(
                "SELECT COUNT(*) FROM articles WHERE "
                "processing_status = 'published'").fetchone()[0]
            deploy_doc = _read_json(parent / "last_deploy.json")
            if deploy_doc is not None:
                publishing["last_deploy_at"] = deploy_doc.get("deployed_at")
            # Not-ok only when articles are published but nothing
            # was ever deployed (stale site); zero published with
            # zero deploys is a fresh install, not a failure.
            publishing["ok"] = (
                publishing["last_deploy_at"] is not None
                or publishing["published_total"] == 0)
        except sqlite3.Error as exc:
            errors.append({"section": "publishing", "error": str(exc)})
    if conn is not None:
        conn.close()

    # -- images dir size + disk (filesystem, independent of the DB) ---
    images_dir = Path(settings.images_dir)
    dir_size = 0
    if images_dir.is_dir():
        for entry in images_dir.rglob("*"):
            try:
                if entry.is_file():
                    dir_size += entry.stat().st_size
            except OSError:
                continue
    images["dir_size_mb"] = round(dir_size / (1024 * 1024), 3)
    images["ok"] = images_dir.is_dir() or images["count"] == 0
    try:
        free_bytes = shutil.disk_usage(
            parent if parent.is_dir() else Path(".")).free
    except OSError:
        free_bytes = 0
    disk_free_mb = round(free_bytes / (1024 * 1024), 2)
    disk = {"free_mb": disk_free_mb,
            "ok": disk_free_mb >= settings.disk_free_warn_mb}

    # -- status --------------------------------------------------------
    # Order matters: an EXISTING but unreadable/corrupt database is
    # "failed" even when the scheduler record is also absent (a
    # corrupt DB is never "disabled"); only a never-run install —
    # no DB file, no cycle record, no checks — is "disabled".
    db_exists = db_path.is_file()
    scheduler_never_ran = (
        scheduler["last_cycle_at"] is None
        and last_success_at is None and total_checks == 0)
    collection_age = _age_min(last_success_at, now)
    if db_exists and not database["ok"]:
        status = "failed"
    elif scheduler_never_ran:
        status = "disabled"
    elif not database["ok"]:
        status = "failed"
    elif queue["stuck"] > 0:
        status = "failed"
    elif (collection_age is None
          or collection_age > COLLECTION_STALE_MINUTES):
        status = "failed"
    elif (sources["failed"] > 0 or queue["failed"] > 0
          or not disk["ok"]):
        status = "degraded"
    else:
        status = "healthy"

    return {
        "status": status,
        "checked_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "errors": errors,
        "checks": {
            "database": database,
            "scheduler": scheduler,
            "queue": queue,
            "sources": sources,
            "images": images,
            "publishing": publishing,
            "disk": disk,
        },
    }
