"""Snapshot backups (Phase 11, spec section 26).

The backup story, honestly, has two layers:

1. **Primary backup: the versioned database in git history.**
   Every collection run commits ``data/ane.db`` back to the repo,
   so every 15-minute state of the database is recoverable with
   ``git log`` / ``git checkout``. That is the layer that has
   always existed and the one a restore normally uses.
2. **Second layer: snapshots made by this module.** An online,
   consistent copy of the live database made with the ``sqlite3``
   backup API (never a raw file copy of a live DB — a raw copy of
   a WAL-mode database mid-write can be torn). Snapshots are
   produced by the weekly ``backup.yml`` workflow, verified, and
   uploaded as a workflow artifact (90-day retention). They are
   NOT committed to the repo, so they do not double its size.

Every snapshot is recorded in ``backups.json`` (the manifest next
to the files): filename, creation time, size, SHA-256, table
count, integrity result.

CLI::

    python -m backend.app.services.backup_manager backup \\
        --db data/ane.db --dir data/backups
    python -m backend.app.services.backup_manager verify \\
        --backup data/backups/ane-20261129-120000.db
    python -m backend.app.services.backup_manager verify \\
        --dir data/backups --latest
    python -m backend.app.services.backup_manager rotate \\
        --dir data/backups [--keep-daily 7] [--keep-weekly 4]
        [--dry-run]
    python -m backend.app.services.backup_manager restore \\
        --backup data/backups/ane-20261129-120000.db \\
        --db data/ane.db [--dir data/backups]

Exit 0 = success, 1 = the operation failed (verification failed,
rotation refused, restore refused), 2 = usage error.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from backend.app.config import PROJECT_ROOT

#: Snapshot filename: ane-<YYYYMMDD-HHMMSS>.db (a -2, -3, ... suffix
#: is appended only when two snapshots land in the same second).
BACKUP_RE = re.compile(r"^ane-(\d{8})-(\d{6})(?:-(\d+))?\.db$")

MANIFEST_NAME = "backups.json"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _table_count(conn: sqlite3.Connection) -> int:
    rows = conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite_%'").fetchall()
    return rows[0][0] if rows else 0


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _manifest_path(backups_dir: Path) -> Path:
    return Path(backups_dir) / MANIFEST_NAME


def _read_manifest(backups_dir: Path) -> list[dict]:
    path = _manifest_path(backups_dir)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _append_manifest(backups_dir: Path, entry: dict) -> None:
    path = _manifest_path(backups_dir)
    entries = _read_manifest(backups_dir)
    entries.append(entry)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(entries, indent=2, sort_keys=True) + "\n",
                   encoding="utf-8")
    tmp.replace(path)


def _backup_filename(now: datetime) -> str:
    return f"ane-{now.strftime('%Y%m%d-%H%M%S')}.db"


def _parse_backup_name(name: str) -> datetime | None:
    match = BACKUP_RE.match(name)
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1) + match.group(2),
                                 "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Create / verify
# ---------------------------------------------------------------------------

def create_backup(db_path: str | Path, backups_dir: str | Path,
                  now: datetime | None = None,
                  kind: str = "backup") -> dict:
    """Create a verified snapshot of ``db_path`` in ``backups_dir``.

    Uses the ``sqlite3`` backup API against a read-only connection
    (online, consistent — never a raw copy of the live file), writes
    to a ``.tmp`` file first and renames it into place, then
    verifies the snapshot (integrity + table count) and records it
    in ``backups.json``. Raises FileNotFoundError when the source
    DB does not exist and RuntimeError when the snapshot fails
    verification (the bad file is removed, nothing is recorded).
    """
    db_path = Path(db_path)
    backups_dir = Path(backups_dir)
    if not db_path.is_file():
        raise FileNotFoundError(f"no database at {db_path}")
    now = now or _utcnow()
    backups_dir.mkdir(parents=True, exist_ok=True)
    filename = _backup_filename(now)
    target = backups_dir / filename
    suffix = 2
    while target.exists():
        target = backups_dir / filename.replace(
            ".db", f"-{suffix}.db")
        suffix += 1
    tmp_target = target.with_suffix(".db.tmp")
    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        expected_tables = _table_count(src)
        dst = sqlite3.connect(str(tmp_target))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    tmp_target.replace(target)
    verified = verify_backup(target, expected_table_count=expected_tables)
    if not verified["ok"]:
        target.unlink(missing_ok=True)
        raise RuntimeError(
            f"snapshot {target.name} failed verification: "
            f"{verified.get('error')}")
    entry = {
        "filename": target.name,
        "kind": kind,
        "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "size_bytes": target.stat().st_size,
        "sha256": _sha256(target),
        "tables": verified["tables"],
        "integrity": verified["integrity"],
    }
    _append_manifest(backups_dir, entry)
    return {"path": str(target), "filename": target.name, **entry,
            "verified": True}


def verify_backup(path: str | Path,
                  expected_table_count: int | None = None) -> dict:
    """Verify a snapshot: ``PRAGMA integrity_check`` must return
    ``ok`` AND the file must reopen with the expected table count
    (when ``expected_table_count`` is given). Never raises: an
    unreadable or corrupt file returns ``{"ok": False, ...}`` with
    the error named."""
    path = Path(path)
    result: dict = {"path": str(path), "ok": False, "integrity": None,
                    "tables": 0, "expected_tables": expected_table_count,
                    "error": None}
    if not path.is_file():
        result["error"] = f"no file at {path}"
        return result
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True,
                                timeout=5)
        try:
            rows = conn.execute("PRAGMA integrity_check").fetchall()
            integrity = rows[0][0] if rows else None
            result["integrity"] = integrity
            result["tables"] = _table_count(conn)
        finally:
            conn.close()
    except (sqlite3.Error, OSError) as exc:
        result["error"] = f"unreadable: {exc}"
        return result
    if result["integrity"] != "ok":
        result["error"] = (f"integrity_check returned "
                           f"{result['integrity']!r}, not 'ok'")
        return result
    if (expected_table_count is not None
            and result["tables"] != expected_table_count):
        result["error"] = (
            f"table count {result['tables']} != expected "
            f"{expected_table_count}")
        return result
    result["ok"] = True
    return result


def _latest_backup(backups_dir: Path) -> Path | None:
    """Newest ``ane-*.db`` snapshot in ``backups_dir`` (by filename
    timestamp), or None."""
    candidates = []
    if not Path(backups_dir).is_dir():
        return None
    for entry in Path(backups_dir).iterdir():
        parsed = _parse_backup_name(entry.name) if entry.is_file() else None
        if parsed is not None:
            candidates.append((parsed, entry))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[-1][1]


# ---------------------------------------------------------------------------
# Rotate
# ---------------------------------------------------------------------------

def rotate_backups(backups_dir: str | Path, keep_daily: int = 7,
                   keep_weekly: int = 4,
                   dry_run: bool = False) -> dict:
    """Rotate snapshots: keep the newest ``keep_daily`` daily
    snapshots plus the newest ``keep_weekly`` Sunday snapshots
    (their union), delete the rest.

    Safety rule: the keepers are verified FIRST, and the rotation
    is REFUSED (nothing deleted, ``refused: True``) when no valid
    backup would survive — that is, when there are no keepers at
    all, or when any keeper fails verification. A dry run reports
    what would be kept/deleted without deleting anything.
    """
    backups_dir = Path(backups_dir)
    snapshots: list[tuple[datetime, Path]] = []
    if backups_dir.is_dir():
        for entry in backups_dir.iterdir():
            parsed = (_parse_backup_name(entry.name)
                      if entry.is_file() else None)
            if parsed is not None:
                snapshots.append((parsed, entry))
    snapshots.sort(key=lambda item: item[0])
    if not snapshots:
        return {"kept": [], "deleted": [], "would_delete": [],
                "refused": False, "reason": "no snapshots found"}
    newest_first = list(reversed(snapshots))
    keep: set[Path] = set()
    for _when, path in newest_first[:keep_daily]:
        keep.add(path)
    sundays = [item for item in newest_first
               if item[0].weekday() == 6]  # Monday=0, Sunday=6
    for _when, path in sundays[:keep_weekly]:
        keep.add(path)
    to_delete = [path for _when, path in snapshots if path not in keep]
    # Verify the survivors BEFORE deleting anything.
    failed_keepers = []
    for path in sorted(keep):
        if not verify_backup(path)["ok"]:
            failed_keepers.append(str(path))
    if not keep or failed_keepers:
        return {
            "kept": [str(p) for p in sorted(keep)],
            "deleted": [], "would_delete": [],
            "refused": True,
            "reason": ("refusing to rotate: no valid backup would "
                       "survive" if not keep else
                       "refusing to rotate: keeper(s) failed "
                       f"verification: {failed_keepers}"),
        }
    if dry_run:
        return {"kept": [str(p) for p in sorted(keep)],
                "deleted": [],
                "would_delete": [str(p) for p in to_delete],
                "refused": False}
    deleted: list[str] = []
    for path in to_delete:
        try:
            path.unlink()
            deleted.append(str(path))
        except OSError:
            continue
    return {"kept": [str(p) for p in sorted(keep)],
            "deleted": deleted, "would_delete": [],
            "refused": False}


# ---------------------------------------------------------------------------
# Restore
# ---------------------------------------------------------------------------

def restore_backup(backup_path: str | Path, db_path: str | Path,
                   backups_dir: str | Path | None = None) -> dict:
    """Restore ``db_path`` from ``backup_path``.

    1. Verifies the backup first (integrity + table count against
       the manifest entry when one exists); a failed verification
       refuses the restore and changes nothing.
    2. Takes a pre-restore snapshot of the CURRENT database (into
       ``backups_dir``, default ``<db-parent>/backups``) so the
       restore is reversible.
    3. Copies the backup over the live DB and removes stale WAL
       sidecars (``-wal`` / ``-shm`` belong to the old database and
       must never survive a restore).
    4. Verifies the restored database.
    """
    backup_path = Path(backup_path)
    db_path = Path(db_path)
    backups_dir = (Path(backups_dir) if backups_dir is not None
                   else db_path.parent / "backups")
    expected = None
    for entry in _read_manifest(backups_dir):
        if entry.get("filename") == backup_path.name:
            expected = entry.get("tables")
            break
    verified = verify_backup(backup_path, expected_table_count=expected)
    if not verified["ok"]:
        raise RuntimeError(
            f"refusing to restore: backup {backup_path} failed "
            f"verification: {verified.get('error')}")
    pre_restore = None
    if db_path.is_file():
        pre_restore = create_backup(db_path, backups_dir,
                                    kind="pre-restore")
    shutil.copyfile(backup_path, db_path)
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(db_path) + suffix)
        sidecar.unlink(missing_ok=True)
    restored = verify_backup(
        db_path, expected_table_count=verified["tables"])
    if not restored["ok"]:
        raise RuntimeError(
            f"restored database failed verification: "
            f"{restored.get('error')}")
    return {"restored_from": str(backup_path),
            "db_path": str(db_path),
            "tables": restored["tables"],
            "pre_restore_snapshot": (
                pre_restore["path"] if pre_restore else None),
            "verified": True}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    """``python -m backend.app.services.backup_manager
    backup|verify|rotate|restore --db ... --dir ...`` (see the
    module docstring). Exit 0 = success, 1 = operation failed,
    2 = usage error."""
    parser = argparse.ArgumentParser(
        description="Snapshot backups for the Autonomous News Engine "
                    "(Phase 11).")
    parser.add_argument("command",
                        choices=["backup", "verify", "rotate", "restore"],
                        help="operation to run")
    parser.add_argument("--db", type=Path, default=None,
                        help="live database path (backup/restore)")
    parser.add_argument("--dir", type=Path, default=None,
                        help="backups directory (default: ANE_BACKUPS_DIR "
                             "/ data/backups)")
    parser.add_argument("--backup", type=Path, default=None,
                        help="snapshot path (verify/restore)")
    parser.add_argument("--latest", action="store_true",
                        help="verify: use the newest snapshot in --dir")
    parser.add_argument("--expected-tables", type=int, default=None,
                        help="verify: expected table count")
    parser.add_argument("--keep-daily", type=int, default=7,
                        help="rotate: daily snapshots to keep")
    parser.add_argument("--keep-weekly", type=int, default=4,
                        help="rotate: Sunday snapshots to keep")
    parser.add_argument("--dry-run", action="store_true",
                        help="rotate: report only, delete nothing")
    args = parser.parse_args(argv)
    backups_dir = args.dir or PROJECT_ROOT / "data" / "backups"
    try:
        if args.command == "backup":
            if args.db is None:
                parser.error("--db is required for backup")
            result = create_backup(args.db, backups_dir)
        elif args.command == "verify":
            if args.latest:
                target = _latest_backup(backups_dir)
                if target is None:
                    print(f"backup_manager: no snapshots in {backups_dir}",
                          file=sys.stderr)
                    return 1
            elif args.backup is not None:
                target = args.backup
            else:
                parser.error("verify needs --backup PATH or --dir + --latest")
            result = verify_backup(target,
                                   expected_table_count=args.expected_tables)
            if not result["ok"]:
                print(json.dumps(result, indent=2, default=str),
                      file=sys.stderr)
                return 1
        elif args.command == "rotate":
            result = rotate_backups(backups_dir,
                                    keep_daily=args.keep_daily,
                                    keep_weekly=args.keep_weekly,
                                    dry_run=args.dry_run)
            if result.get("refused"):
                print(json.dumps(result, indent=2, default=str),
                      file=sys.stderr)
                return 1
        elif args.command == "restore":
            if args.backup is None or args.db is None:
                parser.error("restore needs --backup PATH and --db PATH")
            result = restore_backup(args.backup, args.db,
                                    backups_dir=backups_dir)
        print(json.dumps(result, indent=2, default=str))
        return 0
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"backup_manager: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
