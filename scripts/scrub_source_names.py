#!/usr/bin/env python3
"""Scrub publisher names out of published articles (owner order
2026-11-30).

Every published article whose summary, body or rewrite text
carries a publisher name (BBC, Guardian, CNN, Al Jazeera, and
any other — see :mod:`backend.app.services.source_scrub`) gets
the mention removed by :func:`scrub_source_names`, which keeps
the text readable and grammatical. Titles are NEVER touched
(standing owner order: keep the same title). Images are NEVER
touched (image re-hosting is a separate open item).

An article whose text still carries a mention after scrubbing
is left untouched and reported as ``needs_hand_fix`` — the
scrub must be fixed first, never papered over. A Mode R article
whose shipped word count would drop below 200 after scrubbing
is likewise left untouched and reported (the sitegen gate
would exclude it otherwise).

Idempotency: an article with no mentions is skipped. Re-running
the script after a partial run scrubs only what is left.

Usage::

    python scripts/scrub_source_names.py --db data/ane.db --dry-run
    python scripts/scrub_source_names.py --db data/ane.db
    python scripts/scrub_source_names.py --db data/ane.db --article-id 578

Safety: the script REFUSES to run against the repo's own
``data/ane.db`` unless the environment variable
``ANE_SCRUB_ALLOW_PROD=1`` is set. Local runs must use a COPY
of the DB. Exit 0 when the run completes (even with
needs_hand_fix rows — those are reported, not crashes), 1 on a
script crash, 2 when the production guard refuses.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

# The script lives in scripts/; the repo root is its parent, and
# the package import path is the repo root.
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from backend.app.config import load_settings  # noqa: E402
from backend.app.database import get_engine, get_session  # noqa: E402
from backend.app.migrate import migrate as run_migrations  # noqa: E402
from backend.app.models import Article  # noqa: E402
from backend.app.services.rewrite import split_rewrite  # noqa: E402
from backend.app.services.source_scrub import (  # noqa: E402
    find_source_mentions, scrub_source_names)

#: Set this in the workflow only. A local run against the repo's
#: own production DB is refused without it.
ALLOW_PROD_ENV = "ANE_SCRUB_ALLOW_PROD"

#: Fields the scrub touches. Titles are never touched.
_SCRUB_FIELDS = ("summary", "body_text", "rewrite_text")

#: Minimum shipped words for a Mode R rewrite (sitegen gate).
_MODE_R_MIN_WORDS = 200


def _resolve_db(db_arg: Path | None, settings) -> Path:
    """The DB to run against, resolved against the repo root."""
    db_path = db_arg or settings.db_path
    db_path = Path(db_path)
    if not db_path.is_absolute():
        db_path = (REPO_ROOT / db_path).resolve()
    return db_path


def _shipped_words(rewrite_text: str | None, title: str | None) -> int:
    """Words the sitegen gate counts for a Mode R rewrite."""
    blocks = split_rewrite(rewrite_text or "", title=title or "")
    return sum(len(b.split()) for b in blocks if isinstance(b, str))


def _scrub_one(article_id: int, engine, settings,
               dry_run: bool = False) -> dict:
    """Scrub one article. One session: scrub -> verify no
    mention survives and Mode R still meets the word gate ->
    write (unless dry-run). Commits on success; a refused
    article is left exactly as it was."""
    with get_session(engine) as session:
        article = session.get(Article, article_id)
        if article is None:
            return {"article_id": article_id, "outcome": "not_found"}
        if article.processing_status != "published":
            return {"article_id": article_id, "outcome": "skipped",
                    "reason": "not published"}
        title = article.title
        changes = {}
        removed_all: set[str] = set()
        for field in _SCRUB_FIELDS:
            value = getattr(article, field, None)
            if not value:
                continue
            mentions = find_source_mentions(value)
            if not mentions:
                continue
            cleaned, removed = scrub_source_names(value)
            remaining = find_source_mentions(cleaned)
            if remaining:
                return {"article_id": article_id, "title": title,
                        "outcome": "needs_hand_fix",
                        "reason": f"{field} still carries "
                                  f"{remaining} after scrub",
                        "field": field,
                        "mentions": mentions,
                        "cleaned_preview": cleaned[:300]}
            changes[field] = {"before": value, "after": cleaned,
                              "removed": removed}
            removed_all.update(removed)
        if not changes:
            return {"article_id": article_id, "outcome": "skipped",
                    "reason": "no source-name mentions"}
        # Mode R: the scrub must not drop the rewrite below the
        # sitegen word gate (an excluded article would vanish
        # from the site).
        if article.content_mode == "R" and "rewrite_text" in changes:
            words = _shipped_words(
                changes["rewrite_text"]["after"], title)
            if words < _MODE_R_MIN_WORDS:
                return {"article_id": article_id, "title": title,
                        "outcome": "needs_hand_fix",
                        "reason": f"rewrite would drop to {words} "
                                  f"shipped words (< "
                                  f"{_MODE_R_MIN_WORDS})",
                        "shipped_words": words}
        if dry_run:
            return {"article_id": article_id, "title": title,
                    "outcome": "would_scrub",
                    "mode": article.content_mode,
                    "fields": {f: {"removed": c["removed"],
                                   "before": c["before"][:300],
                                   "after": c["after"][:300]}
                               for f, c in changes.items()},
                    "removed": sorted(removed_all)}
        for field, change in changes.items():
            setattr(article, field, change["after"])
        session.flush()
        return {"article_id": article_id, "title": title,
                "outcome": "scrubbed",
                "mode": article.content_mode,
                "fields": {f: {"removed": c["removed"]}
                           for f, c in changes.items()},
                "removed": sorted(removed_all)}


def scrub(db_path: Path, *, limit: int | None = None,
          article_id: int | None = None,
          dry_run: bool = False) -> dict:
    """Run the scrub. Returns the JSON summary dict."""
    settings = load_settings()
    run_migrations(db_path)
    engine = get_engine(settings, db_path=db_path)
    try:
        if article_id is not None:
            article_ids = [article_id]
        else:
            with get_session(engine) as session:
                rows = (session.query(Article.id)
                        .filter(Article.processing_status == "published")
                        .order_by(Article.id.asc()))
                if limit is not None:
                    rows = rows.limit(limit)
                article_ids = [row[0] for row in rows.all()]
        results = [_scrub_one(aid, engine, settings, dry_run=dry_run)
                   for aid in article_ids]
    finally:
        engine.dispose()
    return {
        "scrubbed": sum(1 for r in results
                        if r["outcome"] == "scrubbed"),
        "would_scrub": sum(1 for r in results
                           if r["outcome"] == "would_scrub"),
        "skipped": sum(1 for r in results
                       if r["outcome"] == "skipped"),
        "needs_hand_fix": sum(1 for r in results
                              if r["outcome"] == "needs_hand_fix"),
        "not_found": sum(1 for r in results
                         if r["outcome"] == "not_found"),
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Scrub publisher names out of published "
                    "articles (owner order 2026-11-30). Titles "
                    "are never touched.")
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite DB path (default: ANE_DB_PATH / "
                             "data/ane.db)")
    parser.add_argument("--limit", type=int, default=None,
                        help="Max published articles per run")
    parser.add_argument("--article-id", type=int, default=None,
                        help="Scrub one article by id")
    parser.add_argument("--dry-run", action="store_true",
                        help="Report what would be scrubbed; write "
                             "nothing")
    args = parser.parse_args(argv)
    settings = load_settings()
    db_path = _resolve_db(args.db, settings)
    prod_db = (REPO_ROOT / "data" / "ane.db").resolve()
    if (db_path == prod_db
            and os.environ.get(ALLOW_PROD_ENV) != "1"):
        print(f"REFUSED: {db_path} is the repo's production DB. "
              f"Run against a COPY (e.g. /tmp/ane-copy.db), or set "
              f"{ALLOW_PROD_ENV}=1.",
              file=sys.stderr)
        return 2
    try:
        summary = scrub(db_path, limit=args.limit,
                        article_id=args.article_id,
                        dry_run=args.dry_run)
    except Exception as exc:  # noqa: BLE001 - a crash is exit 1
        print(f"scrub crashed: {exc!r}", file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
