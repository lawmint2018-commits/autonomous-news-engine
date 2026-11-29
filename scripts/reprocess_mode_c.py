#!/usr/bin/env python3
"""Reprocess published Mode B articles into Mode C (owner order
2026-11-29).

Every article must be readable in full on usnews7.com with its
image. The 24 articles published as Mode B (excerpt + link-out)
are converted through the SAME permanent path as every future
article — there is no bypass, no backdoor flag, no special case
that skips the publish gate:

1. ``unpublish_article`` takes the article out of the live site
   (status back to ``extracted``, ``published_url`` removed, slug
   kept, so a re-publish reuses the same URL).
2. ``extract_article`` re-fetches the original URL. Migration
   0008 has already flipped the source to Mode C, so the
   extractor routes to Mode C and the full-article writer
   (``content_processor``) rewrites the in-memory extracted text
   into an independent article of at least 200 original words.
3. The image is stored through the same
   ``run_jobs._store_article_image`` the worker uses (validate +
   process + store; Mode C stores its image locally).
4. ``publish_article`` re-publishes it — through the same
   ``publish_gate`` every publish goes through. A Mode B article,
   a refused writer, or a missing image can never publish.

An article that cannot meet the gate stays in review
(``extracted``) and is reported in the JSON summary with its
reason — it is NEVER published as an excerpt. A failed
re-extraction likewise leaves the article in review (the
extractor's ``failed`` status is reset to ``extracted`` here,
keeping the failure evidence, so the article is not lost from
the review queue); re-run with ``--article-id`` to retry it.

Idempotency: an article already converted (published, Mode C,
summary ready) is skipped. Re-running the script after a
partial run converts only what is left.

Usage::

    python scripts/reprocess_mode_c.py --db data/ane.db [--limit N]
    python scripts/reprocess_mode_c.py --db data/ane.db --article-id 4

Safety: the script REFUSES to run against the repo's own
``data/ane.db`` unless the environment variable
``ANE_REPROCESS_ALLOW_PROD=1`` is set. That is the workflow's
job (``.github/workflows/reprocess-mode-c.yml`` runs on the
runner against the production DB committed back); local runs
must use a COPY of the DB. Exit 0 when the run completes (even
with refusals — those are reported, not crashes), 1 on a script
crash, 2 when the production guard refuses.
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
from backend.app.models import Article, Source  # noqa: E402
from backend.app.services.article_extractor import (  # noqa: E402
    extract_article, reset_jina_budget)
from backend.app.services.publishing_engine import (  # noqa: E402
    publish_article, summary_status, unpublish_article)
from backend.app.workers.run_jobs import _store_article_image  # noqa: E402

#: Set this in the workflow only. A local run against the repo's
#: own production DB is refused without it.
ALLOW_PROD_ENV = "ANE_REPROCESS_ALLOW_PROD"


def _resolve_db(db_arg: Path | None, settings) -> Path:
    """The DB to run against, resolved against the repo root."""
    db_path = db_arg or settings.db_path
    db_path = Path(db_path)
    if not db_path.is_absolute():
        db_path = (REPO_ROOT / db_path).resolve()
    return db_path


def _is_converted(article: Article) -> bool:
    """Already a full Mode C article on the live site: published,
    Mode C, summary ready."""
    return (article.processing_status == "published"
            and article.content_mode == "C"
            and summary_status(article) == "ready")


def _reprocess_one(article_id: int, engine, settings) -> dict:
    """Convert one article. One session: unpublish -> re-extract
    -> store image -> re-publish through the gate. Commits on
    success and on an honest refusal (the article's review state
    is the result); a crash rolls back."""
    with get_session(engine) as session:
        article = session.get(Article, article_id)
        if article is None:
            return {"article_id": article_id, "outcome": "not_found"}
        if _is_converted(article):
            return {"article_id": article_id, "outcome": "skipped",
                    "reason": "already converted (published Mode C, "
                              "summary ready)"}
        title = article.title
        was_published_mode_b = (article.processing_status == "published"
                                and article.content_mode == "B")
        if article.processing_status == "published":
            unpub = unpublish_article(article, session)
            if unpub["status"] != "unpublished":
                return {"article_id": article_id, "title": title,
                        "outcome": "stayed_in_review",
                        "reason": "unpublish refused: "
                                  f"{unpub.get('reason')}"}
        source = session.get(Source, article.source_id)
        if source is None:
            return {"article_id": article_id, "title": title,
                    "outcome": "stayed_in_review",
                    "reason": "source not found"}
        result = extract_article(article, source, session,
                                 settings=settings)
        if result.get("status") != "extracted":
            # A failed re-extraction must not lose the article
            # from the review queue: the extractor marks it
            # "failed"; reset it to "extracted" (failure evidence
            # kept) so it stays in review for a retry.
            article.processing_status = "extracted"
            session.flush()
            return {"article_id": article_id, "title": title,
                    "outcome": "stayed_in_review",
                    "reason": "re-extraction failed: "
                              f"{result.get('error')}",
                    "mode": result.get("mode"),
                    "was_published_mode_b": was_published_mode_b}
        mode = result.get("mode")
        image_result = None
        if mode == "C" and result.get("image"):
            image_result = _store_article_image(
                article, result["image"], session, settings)
        published = publish_article(
            article, source, session,
            site_root=settings.site_url, settings=settings)
        if published["status"] == "published":
            return {"article_id": article_id, "title": title,
                    "outcome": "converted",
                    "url": published["url"],
                    "summary_words": result.get("summary_words"),
                    "image_stored": (image_result or {}).get(
                        "image_stored"),
                    "was_published_mode_b": was_published_mode_b}
        return {"article_id": article_id, "title": title,
                "outcome": "stayed_in_review",
                "reason": "publish refused: "
                          f"{published.get('reason')}",
                "mode": mode,
                "summary_status": result.get("summary_status"),
                "summary_words": result.get("summary_words"),
                "image_stored": (image_result or {}).get("image_stored"),
                "image_error": (image_result or {}).get("image_error"),
                "was_published_mode_b": was_published_mode_b}


def reprocess(db_path: Path, *, limit: int | None = None,
              article_id: int | None = None) -> dict:
    """Run the reprocess. Returns the JSON summary dict."""
    settings = load_settings()
    run_migrations(db_path)
    # The Jina rung is capped at 3 permitted extractions per
    # process run; reset once here so a fresh run gets its budget.
    reset_jina_budget()
    engine = get_engine(settings, db_path=db_path)
    try:
        if article_id is not None:
            article_ids = [article_id]
        else:
            with get_session(engine) as session:
                rows = (session.query(Article.id)
                        .filter(Article.processing_status == "published",
                                Article.content_mode == "B")
                        .order_by(Article.discovered_at.asc(),
                                  Article.id.asc()))
                if limit is not None:
                    rows = rows.limit(limit)
                article_ids = [row[0] for row in rows.all()]
        results = [_reprocess_one(aid, engine, settings)
                   for aid in article_ids]
    finally:
        engine.dispose()
    return {
        "converted": sum(1 for r in results
                         if r["outcome"] == "converted"),
        "stayed_in_review": sum(1 for r in results
                                if r["outcome"] == "stayed_in_review"),
        "skipped": sum(1 for r in results
                       if r["outcome"] == "skipped"),
        "not_found": sum(1 for r in results
                         if r["outcome"] == "not_found"),
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Reprocess published Mode B articles into Mode C "
                    "full articles (owner order 2026-11-29).")
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite DB path (default: ANE_DB_PATH / "
                             "data/ane.db)")
    parser.add_argument("--limit", type=int, default=None,
                        help="Max published Mode B articles per run")
    parser.add_argument("--article-id", type=int, default=None,
                        help="Reprocess one article by id (published "
                             "Mode B, or an extracted Mode C article "
                             "awaiting a retry)")
    args = parser.parse_args(argv)
    settings = load_settings()
    db_path = _resolve_db(args.db, settings)
    prod_db = (REPO_ROOT / "data" / "ane.db").resolve()
    if (db_path == prod_db
            and os.environ.get(ALLOW_PROD_ENV) != "1"):
        print(f"REFUSED: {db_path} is the repo's production DB. "
              f"Run against a COPY (e.g. /tmp/ane-copy.db), or set "
              f"{ALLOW_PROD_ENV}=1 (the reprocess workflow does).",
              file=sys.stderr)
        return 2
    try:
        summary = reprocess(db_path, limit=args.limit,
                            article_id=args.article_id)
    except Exception as exc:  # noqa: BLE001 - a crash is exit 1
        print(f"reprocess crashed: {exc!r}", file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
