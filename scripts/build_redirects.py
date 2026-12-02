#!/usr/bin/env python3
"""Regenerate ``frontend/public/_redirects`` (Fix #63, CANON-301).

The file is GENERATED — do not hand-edit it. The rules come from
``backend.app.sitegen.build.render_redirects_text``: the SPA hash
routes, the legacy ``/category/<slug>/`` URLs (every known engine
category, via ``map_section``) 301'd to the real section pages,
the legacy ``/topic/<id>/`` URLs 301'd to the real topic pages,
and the extra rules from ``data/redirects.json`` (purged URLs).

Why a committed file at all: ``build_site`` writes the same text
to ``dist/_redirects`` on every build, but the deploy merges the
Vite build (which carries ``frontend/public/``) into ``dist/``
AFTER sitegen runs and overwrites ``dist/_redirects`` with this
file — so this committed copy is the one that actually ships.
Regenerate it whenever the rules change (a new legacy category,
a new topic, or an edit to ``data/redirects.json``) and commit
the result.

Usage::

    python scripts/build_redirects.py [--check]

``--check`` exits non-zero when the committed file differs from
the generated text (for CI), instead of rewriting it.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# The script lives in scripts/; the repo root is its parent, and
# the package import path is the repo root.
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from backend.app.sitegen.build import (  # noqa: E402
    SECTION_ORDER,
    TOPIC_PAGES,
    _load_extra_redirects,
    render_redirects_text,
)
from backend.app.sitegen.newsroom import SECTION_MAP  # noqa: E402
from backend.app.services.slugify import slugify  # noqa: E402


def _full_category_targets() -> dict[str, str]:
    """Every known legacy-category slug -> its section: all
    engine categories (SECTION_MAP) plus every computed section
    slug (which redirects to itself). A superset of what any one
    build computes from its articles, so old links keep working
    even for a category with no story in the current build."""
    targets: dict[str, str] = {}
    for category, section in SECTION_MAP.items():
        targets[slugify(category)] = section
    for sid in SECTION_ORDER:
        targets[slugify(sid)] = sid
    return targets


def _full_topic_targets() -> set[str]:
    """Every classifier topic id (the legacy /topic/<id>/ URLs)."""
    return {tid for tid, _label, _blurb in TOPIC_PAGES.values()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Regenerate frontend/public/_redirects.")
    parser.add_argument(
        "--check", action="store_true",
        help="exit non-zero when the committed file differs instead "
        "of rewriting it")
    args = parser.parse_args(argv)
    text = render_redirects_text(
        category_targets=_full_category_targets(),
        topic_targets=_full_topic_targets(),
        extra_redirects=_load_extra_redirects())
    target = REPO_ROOT / "frontend" / "public" / "_redirects"
    if args.check:
        current = (target.read_text(encoding="utf-8")
                   if target.is_file() else "")
        if current != text:
            print(f"{target} is out of date: run "
                  "python scripts/build_redirects.py")
            return 1
        print(f"{target} is up to date")
        return 0
    target.write_text(text, encoding="utf-8")
    print(f"wrote {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
