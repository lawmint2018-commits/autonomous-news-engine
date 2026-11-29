"""Performance helpers (Phase 11, spec section 25).

* :func:`storage_status` — database size, images-directory size,
  free disk space (used by the health check and logged every cycle;
  free disk below ``settings.disk_free_warn_mb`` — default 500 MB —
  is a warning in ``system_logs``).
* :func:`cleanup_temp` — removes stale ``*.tmp`` / ``*.part``
  files under the storage directory (called at the end of every
  ``run_cycle``).
"""

from __future__ import annotations

import shutil
import time
from datetime import datetime
from pathlib import Path

from backend.app.config import PROJECT_ROOT, Settings, load_settings

#: Default warning threshold (MB) when no settings are given.
DEFAULT_DISK_FREE_WARN_MB = 500

#: Temp-file suffixes cleaned up (partial downloads / crashed writes).
TEMP_SUFFIXES = (".tmp", ".part")

#: A temp file is stale (and removed) when older than this.
TEMP_MAX_AGE_SECONDS = 24 * 3600


def _dir_size(path: Path) -> tuple[int, int]:
    """(total bytes, file count) under ``path`` (recursive)."""
    total = 0
    count = 0
    if not path.is_dir():
        return 0, 0
    for entry in path.rglob("*"):
        try:
            if entry.is_file():
                total += entry.stat().st_size
                count += 1
        except OSError:
            continue
    return total, count


def storage_status(db_path: str | Path,
                   images_dir: str | Path | None = None,
                   settings: Settings | None = None,
                   warn_mb: int | None = None) -> dict:
    """Disk/storage snapshot for ``db_path``::

        {"db_path", "db_size_bytes", "db_size_mb",
         "images_dir", "images_size_bytes", "images_size_mb",
         "images_count", "disk_free_bytes", "disk_free_mb",
         "disk_total_bytes", "disk_free_warn_mb", "ok"}

    ``ok`` is False when free disk is below the warning threshold
    (``settings.disk_free_warn_mb``, default 500 MB). Missing files
    / directories report size 0 rather than raising — a missing DB
    is the health check's problem, not this function's.
    """
    settings = settings or load_settings()
    warn = (warn_mb if warn_mb is not None
            else settings.disk_free_warn_mb)
    db_path = Path(db_path)
    images_dir = (Path(images_dir) if images_dir is not None
                  else Path(settings.images_dir))
    try:
        db_size = db_path.stat().st_size if db_path.is_file() else 0
    except OSError:
        db_size = 0
    images_size, images_count = _dir_size(images_dir)
    anchor = db_path.parent if db_path.parent.is_dir() else Path(".")
    try:
        usage = shutil.disk_usage(anchor)
        free_bytes, total_bytes = usage.free, usage.total
    except OSError:
        free_bytes, total_bytes = 0, 0
    free_mb = round(free_bytes / (1024 * 1024), 2)
    return {
        "db_path": str(db_path),
        "db_size_bytes": db_size,
        "db_size_mb": round(db_size / (1024 * 1024), 3),
        "images_dir": str(images_dir),
        "images_size_bytes": images_size,
        "images_size_mb": round(images_size / (1024 * 1024), 3),
        "images_count": images_count,
        "disk_free_bytes": free_bytes,
        "disk_free_mb": free_mb,
        "disk_total_bytes": total_bytes,
        "disk_free_warn_mb": warn,
        "ok": free_mb >= warn,
    }


def cleanup_temp(storage_dir: str | Path | None = None,
                 max_age_seconds: int = TEMP_MAX_AGE_SECONDS,
                 now: float | None = None) -> dict:
    """Remove ``*.tmp`` / ``*.part`` files under ``storage_dir``
    older than ``max_age_seconds`` (default 24 h).

    ``storage_dir`` defaults to ``<project>/storage`` (the parent
    of the images dir). Only the two temp suffixes are ever
    removed, only files (never directories), and only when stale —
    a fresh ``.part`` from a download in progress is left alone.
    Returns ``{"removed": [paths], "count": n,
    "bytes_freed": int}``. A missing directory removes nothing.
    """
    if storage_dir is None:
        storage_dir = PROJECT_ROOT / "storage"
    storage_dir = Path(storage_dir)
    now = time.time() if now is None else now
    removed: list[str] = []
    freed = 0
    if not storage_dir.is_dir():
        return {"removed": [], "count": 0, "bytes_freed": 0}
    for suffix in TEMP_SUFFIXES:
        for entry in storage_dir.rglob(f"*{suffix}"):
            try:
                if not entry.is_file():
                    continue
                stat = entry.stat()
                if now - stat.st_mtime < max_age_seconds:
                    continue
                freed += stat.st_size
                entry.unlink()
                removed.append(str(entry))
            except OSError:
                continue
    removed.sort()
    return {"removed": removed, "count": len(removed),
            "bytes_freed": freed}
