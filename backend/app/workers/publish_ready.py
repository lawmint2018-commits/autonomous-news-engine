"""Publish-ready worker (Phase 8): publish extracted articles, then
regenerate the static site.

Usage::

    python -m backend.app.workers.publish_ready --db <path>
        [--out <dist/>] [--limit N] [--site-url https://usnews7.com]

Run order:

1. Find ``extracted`` articles, bounded by ``--limit`` (default:
   ``settings.max_publish_per_run``, 48). Fresh first, then the
   backlog — the same policy as the rewrite worker: articles
   discovered in the last 2 h, newest first, then older articles,
   oldest first. News is perishable and the owner's bar is a story
   live within ~10 minutes of feed publication; oldest-first alone
   left fresh major news waiting ~4 cycles behind a backlog of
   old items (2026-11-30: Duterte/Sarkozy/earthquake items
   discovered 15:55 sat behind ~170 older extracted rows).
   Candidate selection mirrors the publish gate: Mode A and Mode B
   articles are selected (Mode C summaries were dropped by the
   owner decision of 2026-11-30 and can never publish) and a Mode A
   article whose body is under ``min_word_count`` — or a Mode B
   article with no feed excerpt — is skipped before the limit is
   spent — the head-of-line block that left 33 ready summaries
   unpublished for 7 cycles while the 20 oldest (pending /
   rejected) summaries were refused again every cycle. The gate
   still runs per article before publishing (defence in depth);
   this selection is only an optimisation, never a bypass.
   Since 2026-11-30 the selection mirrors the FULL gate: a Mode A
   article without a stored HD featured image is also skipped
   before the limit is spent. Before that, imageless Mode A
   articles passed the word-count pre-check, took every publish
   slot, and were then refused by the gate — 826 refusals in four
   hours — while fresh Mode B major news (Duterte, Sarkozy, the
   Mexico earthquake) sat behind them in the queue and never
   published at all. An imageless Mode A article stays
   ``extracted`` until the image rescue step gives it an image;
   it never consumes a slot again.
2. Publish each one in its own session via
   :func:`publishing_engine.publish_article` — one article's failure
   (or refusal) never stops the run and never loses another
   article's result. Before each publish, the cycle-time check
   runs :func:`publishing_engine.publish_gate`: an article that
   fails the gate (no full body, no stored HD image, or Mode B/C)
   is refused LOUDLY — an ERROR JSON line plus an ERROR
   ``system_logs`` row (component ``publish_ready``) — and left
   in review; ``publish_article`` is never called for it, and it
   re-runs the same gate internally anyway (defence in depth).
   Refusals and failures are recorded as structured JSON lines
   on stdout and as ``system_logs`` rows (component
   ``publish_ready``), not crashes.
3. Regenerate the site into ``dist/`` with the site generator.

Exit codes: **0** = the run completed — even when individual
articles were refused or failed (those are recorded, not crashes).
**1** = the worker itself crashed (database unusable, site
regeneration failed, …). No duplicate job is enqueued: publishing
writes no ``processing_jobs`` row.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.app.config import Settings, load_settings
from backend.app.database import get_engine, get_session
from backend.app.migrate import migrate as run_migrations
from backend.app.models import Article, Source, SystemLog
from backend.app.services.newest import is_too_old
from backend.app.services.publishing_engine import (
    featured_image, publish_article, publish_gate)
from backend.app.services.rewrite import BIG4_SOURCE_NAMES
from backend.app.sitegen.build import build_site
from backend.worker.extractor import word_count

#: Fresh window for publish priority (same as the rewrite worker):
#: articles discovered inside it go first, newest first; older
#: articles follow, oldest first, with whatever slots remain.
FRESH_WINDOW = timedelta(hours=2)


def _log(event: str, level: str = "INFO", **fields) -> None:
    """One structured JSON line on stdout."""
    record = {"ts": datetime.now(timezone.utc).isoformat(),
              "level": level, "component": "publish_ready",
              "event": event}
    record.update(fields)
    print(json.dumps(record, default=str))


def publish_ready(db_path: Path, out_dir: Path, *,
                  limit: int, site_url: str,
                  settings: Settings) -> dict:
    """One publish run. Returns the summary dict (also printed by
    :func:`main`)."""
    engine = get_engine(settings, db_path=db_path)
    summary: dict = {"published": 0, "refused": 0, "failed": 0,
                     "skipped_short_body": 0, "skipped_no_excerpt": 0,
                     "skipped_no_image": 0, "held_for_rewrite": 0,
                     "results": []}
    try:
        with get_session(engine) as session:
            # Candidate selection (see the module docstring): fresh
            # first (discovered in the last 2 h, newest first),
            # then the backlog (oldest first), from pools 3x the
            # limit each, so a short-bodied Mode A article (or an
            # excerpt-less Mode B article) does not consume a slot.
            # The readiness pre-check mirrors the FULL gate per mode
            # — including the Mode A stored-HD-image bar — so an
            # article the gate would refuse never takes a publish
            # slot; the gate still runs per article below.
            cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - FRESH_WINDOW
            # Big-four source ids (rewrite-before-publish hold
            # below): a fresh commercial article may only publish
            # once fully rewritten.
            big4_ids = {row[0] for row in session.query(Source.id)
                        .filter(Source.name.in_(BIG4_SOURCE_NAMES)).all()}
            fresh_rows = (session.query(Article)
                          .filter(Article.processing_status == "extracted",
                                  Article.content_mode.in_(("A", "B")),
                                  Article.discovered_at >= cutoff)
                          .order_by(Article.discovered_at.desc(),
                                    Article.id.desc())
                          .limit(limit * 3).all())
            backfill_rows = (session.query(Article)
                             .filter(Article.processing_status == "extracted",
                                     Article.content_mode.in_(("A", "B")),
                                     Article.discovered_at < cutoff)
                             .order_by(Article.discovered_at.asc(),
                                       Article.id.asc())
                             .limit(limit * 3).all())
            article_ids: list[int] = []
            for article in list(fresh_rows) + list(backfill_rows):
                # Newest-only rule (owner order 2026-12-01): an
                # article older than the cutoff can never publish,
                # so it must not consume a publish slot (the gate
                # would refuse it anyway — this is the cheap
                # pre-filter that keeps the pool fresh).
                if is_too_old(article):
                    continue
                if article.content_mode == "A":
                    if word_count(article.body_text or "") < settings.min_word_count:
                        summary["skipped_short_body"] += 1
                    elif featured_image(article, session,
                                        settings) is None:
                        summary["skipped_no_image"] += 1
                    else:
                        article_ids.append(article.id)
                elif article.content_mode == "B":
                    if (article.summary or "").strip():
                        # Rewrite-before-publish (Phase 22, owner
                        # order 2026-12-01): a big-four Mode B
                        # article may only publish once its rewrite
                        # is done — it then publishes as a full
                        # Mode R article via the gate. Until then
                        # it waits in queue for the next cycle; it
                        # never goes live as a 1–2 line excerpt.
                        # Held articles consume no publish slot
                        # and are not refusals.
                        if (article.source_id in big4_ids
                                and article.rewrite_status != "done"):
                            summary["held_for_rewrite"] += 1
                        else:
                            article_ids.append(article.id)
                    else:
                        summary["skipped_no_excerpt"] += 1
                if len(article_ids) >= limit:
                    break
        # One session per article (same pattern as run_jobs): a
        # failure's rollback must never undo another article's
        # publish, and each publish commits on its own.
        for article_id in article_ids:
            with get_session(engine) as session:
                article = session.get(Article, article_id)
                if article is None:
                    continue
                source = session.get(Source, article.source_id)
                # Cycle-time check (owner order 2026-11-29): the
                # publish gate runs BEFORE publish_article. A
                # refusal here is loud (ERROR log + ERROR SystemLog
                # row) and the article stays in review — publish is
                # never attempted for it. publish_article re-runs
                # the same gate internally (defence in depth).
                gate = publish_gate(article, session, settings)
                if gate is not None:
                    reason = gate.get("reason")
                    summary["results"].append(
                        {"article_id": article_id,
                         "status": "refused", "reason": reason,
                         "gate": "publish_gate"})
                    summary["refused"] += 1
                    _log("gate_refused", level="ERROR",
                         article_id=article_id, reason=reason,
                         mode=article.content_mode)
                    session.add(SystemLog(
                        level="ERROR", component="publish_ready",
                        message=f"publish gate refused article "
                                f"{article_id}: {reason}",
                        context={"article_id": article_id,
                                 "reason": reason,
                                 "gate": "publish_gate",
                                 "mode": article.content_mode}))
                    continue
                result = publish_article(article, source, session,
                                         site_root=site_url,
                                         settings=settings)
                summary["results"].append(
                    {"article_id": article_id, **result})
                if result["status"] == "published":
                    summary["published"] += 1
                    _log("published", article_id=article_id,
                         url=result["url"], slug=result["slug"])
                elif result["status"] == "refused":
                    summary["refused"] += 1
                    _log("refused", article_id=article_id,
                         reason=result.get("reason"))
                    session.add(SystemLog(
                        level="INFO", component="publish_ready",
                        message=f"article {article_id} refused: "
                                f"{result.get('reason')}",
                        context={"article_id": article_id,
                                 "reason": result.get("reason")}))
                else:
                    summary["failed"] += 1
                    _log("failed", article_id=article_id,
                         error=result.get("error"))
        return summary
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    """CLI entry point (see the module docstring). Exit 0 on a clean
    run; 1 when the worker itself crashes."""
    parser = argparse.ArgumentParser(
        description="Publish extracted articles, then regenerate the site (Phase 8).")
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite DB path (default: ANE_DB_PATH / data/ane.db)")
    parser.add_argument("--out", type=Path, default=None,
                        help="Site output directory (default: ANE_DIST_DIR / dist)")
    parser.add_argument("--limit", type=int, default=None,
                        help="Max articles to publish this run "
                             "(default: ANE_MAX_PUBLISH_PER_RUN / 24)")
    parser.add_argument("--site-url", default=None,
                        help="Canonical site URL (default: ANE_SITE_URL / https://usnews7.com)")
    args = parser.parse_args(argv)
    settings = load_settings()
    db_path = args.db or settings.db_path
    out_dir = args.out or settings.dist_dir
    limit = args.limit if args.limit is not None else settings.max_publish_per_run
    site_url = args.site_url or settings.site_url
    try:
        run_migrations(db_path)
        summary = publish_ready(db_path, out_dir, limit=limit,
                                site_url=site_url, settings=settings)
        stats = build_site(db_path, out_dir, site_url=site_url,
                           brand=settings.project_name, settings=settings)
    except Exception as exc:  # noqa: BLE001 - worker-level crash: exit 1
        _log("worker_error", error=str(exc))
        return 1
    summary["site"] = stats
    _log("run_complete", published=summary["published"],
         refused=summary["refused"], failed=summary["failed"],
         skipped_short_body=summary["skipped_short_body"],
         skipped_no_excerpt=summary["skipped_no_excerpt"],
         skipped_no_image=summary["skipped_no_image"],
         site_articles=stats["articles"], site_pages=stats["pages"])
    print(json.dumps(summary, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
