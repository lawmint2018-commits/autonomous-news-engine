"""Path-traversal guard (Phase 11, spec section 23).

Every stored path that is read back from disk (image files, site
assets) goes through :func:`safe_join`: absolute paths and any
``..`` that escapes the base directory are refused. A stored
``local_path`` such as ``../../etc/passwd`` can never be resolved
outside its base, even if the database row was written by a
compromised or buggy earlier step.
"""

from __future__ import annotations

from pathlib import Path


class UnsafePathError(ValueError):
    """Raised when a path would escape its base directory."""


def safe_join(base: str | Path, name: str | Path) -> Path:
    """Join ``name`` onto ``base`` and return the resolved path.

    Refuses (raises :class:`UnsafePathError`):

    * absolute ``name`` values (``/etc/passwd``, ``C:\\\\evil``);
    * any ``..`` component that would escape ``base``
      (``../../etc/passwd``, ``images/../../secret``);
    * NUL bytes in the name.

    A ``..`` that stays inside ``base`` (``a/../b``) is resolved
    normally. Symlinks inside ``base`` are resolved too, so a
    symlink pointing outside ``base`` is also refused — the check
    runs on the fully resolved path.
    """
    if isinstance(name, Path):
        name_str = str(name)
    else:
        name_str = name
    if "\x00" in name_str:
        raise UnsafePathError("path contains a NUL byte")
    candidate = Path(name_str)
    if candidate.is_absolute():
        raise UnsafePathError(f"absolute path refused: {name_str!r}")
    base_resolved = Path(base).resolve()
    resolved = (base_resolved / candidate).resolve()
    if resolved != base_resolved and base_resolved not in resolved.parents:
        raise UnsafePathError(
            f"path escapes its base directory: {name_str!r} "
            f"(base {str(base_resolved)!r})")
    return resolved
