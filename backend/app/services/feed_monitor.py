"""One collection cycle (Phase 3, spec sections 7-9).

A cycle:
1. Takes due sources (active, interval elapsed), bounded by
   ``settings.max_feeds_per_run`` (the config's per-cycle bound).
2. Fetches each (conditional requests via the stored ETag /
   Last-Modified, which the source row does not store — the latest
   values are read from the newest ``source_checks`` row... in practice
   the fetcher is given the values recorded on the source row's
   ``last_error``-free path; see note in ``_stored_conditionals``).
   Actually: ETag/Last-Modified are stored on the source row itself in
   ``extraction_rules`` under the keys ``etag`` / ``last_modified``,
   so they survive across runs without a schema change.
3. Parses, dedups against stored articles by (source_id, canonical_url)
   and by fingerprint, and inserts NEW articles as ``discovered`` with
   the content mode from the source's permission flags (A only when the
   source allows full-text republication, otherwise B).
4. Enqueues one ``processing_jobs`` row per new article (type
   ``extract``, priority by recency: published within the last hour
   is ``high``, otherwise ``normal``).
5. Updates the source's last-checked / last-success / last-error and
   writes one ``source_checks`` row per source attempted.
6. Records a cycle summary in ``system_logs``.

One malformed feed (or one failing source) never stops the cycle: the
failure is recorded on that source and the cycle moves on.

``--dry-run`` fetches and parses but writes nothing to the database.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import Engine

from backend.app.config import Settings, load_settings
from backend.app.database import get_engine, get_session
from backend.app.models import (
    Source,
    SourceCheck,
    SystemLog,
)
from backend.app.services import article_discovery
from backend.app.services.article_discovery import discover
from backend.app.services.meta_description import fetch_meta_description
from backend.app.services.permission_manager import (
    MAX_EXCERPT_CHARS,
    mode_for,
)
from backend.app.services.feed_fetcher import (
    FeedFetcher,
    FetchResult,
    reset_request_budget,
)
from backend.app.services.feed_parser import FeedItem, ParseResult, parse_feed
from backend.app.services.fingerprints import exact_fingerprint
from backend.app.services.source_manager import due_sources
from backend.app.services.source_scrub import (
    scrub_dek_leaks, scrub_source_names)
from backend.app.services.url_normalizer import normalized_url as _canonical_url

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def normalize_url(url: str) -> str:
    """Canonical URL for dedup.

    Delegates to the single canonical normaliser
    (:mod:`backend.app.services.url_normalizer`); kept as a wrapper so
    existing callers keep working.
    """
    return _canonical_url(url)


def make_slug(title: str, fallback: str) -> str:
    """URL slug from a title (delegates to ``article_discovery``)."""
    return article_discovery.make_slug(title, fallback)


def fingerprint_for(title: str, canonical_url: str) -> str:
    """SHA-256 dedup key (delegates to the canonical exact fingerprint:
    normalised URL + normalised title — see ``fingerprints``)."""
    return exact_fingerprint(canonical_url, title)


def _stored_conditionals(source: Source) -> tuple[str | None, str | None]:
    """ETag / Last-Modified stored on the source row (in extraction_rules,
    keys ``etag`` / ``last_modified``). Returns (etag, last_modified)."""
    rules = source.extraction_rules or {}
    return rules.get("etag"), rules.get("last_modified")


def _store_conditionals(source: Source, result: FetchResult) -> None:
    rules = dict(source.extraction_rules or {})
    if result.etag:
        rules["etag"] = result.etag
    if result.last_modified:
        rules["last_modified"] = result.last_modified
    source.extraction_rules = rules or None


def _naive(dt: datetime | None) -> datetime | None:
    """SQLite stores naive UTC; convert an aware datetime, pass None through."""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


# ---------------------------------------------------------------------------
# Cycle
# ---------------------------------------------------------------------------

def run_cycle(engine: Engine | None = None,
              settings: Settings | None = None,
              dry_run: bool = False,
              fetcher: FeedFetcher | None = None,
              now: datetime | None = None) -> dict:
    """Run one collection cycle. Returns a summary dict::

        {
          "started_at", "finished_at", "dry_run": bool,
          "sources_due": int, "sources_checked": int,
          "sources_ok": int, "sources_failed": int,
          "items_found": int, "articles_new": int, "jobs_enqueued": int,
          "not_modified": int, "duration_ms": int,
          "per_source": [ {source_id, slug, status, http_status,
                           items_found, articles_new, error}, ... ],
        }

    ``fetcher`` is an injectable :class:`FeedFetcher` (tests pass a stub
    backed by canned content); when omitted a real one is built and closed.
    """
    settings = settings or load_settings()
    started = time.monotonic()
    now_naive = now or _utcnow_naive()
    # Phase 11: the global per-run request budget is reset at the
    # start of every cycle, so "per run" means per cycle; the
    # fetcher then refuses new fetches past
    # ``settings.max_requests_per_cycle`` (see feed_fetcher).
    # Concurrency (Phase 11, verified by T11.6): this loop fetches
    # sources SEQUENTIALLY — one HTTP request in flight at a time.
    # Sequential fetching IS the concurrency bound today (max
    # in-flight = 1 <= settings.fetch_concurrency = 8). The
    # ``fetch_concurrency`` setting is the cap the future async
    # fetcher must respect; the fetcher was NOT rewritten to async
    # in this phase.
    reset_request_budget(settings.max_requests_per_cycle)
    summary: dict = {
        "started_at": now_naive.isoformat(),
        "dry_run": dry_run,
        "fetch_mode": "sequential",
        "fetch_concurrency": settings.fetch_concurrency,
        "request_budget": settings.max_requests_per_cycle,
        "sources_due": 0,
        "sources_checked": 0,
        "sources_ok": 0,
        "sources_failed": 0,
        "items_found": 0,
        "articles_new": 0,
        "jobs_enqueued": 0,
        "not_modified": 0,
        "articles_skipped_cap": 0,
        "duration_ms": 0,
        "per_source": [],
    }
    own_engine = engine is None
    engine = engine or get_engine(settings)
    own_fetcher = fetcher is None
    fetcher = fetcher or FeedFetcher(settings)
    # Per-run new-article budget (Phase 1 minutes math): extraction is
    # the expensive step, so discovery stops inserting once the budget
    # is spent; later sources are still checked, their items counted
    # as found but not inserted. The budget has two legs: the global
    # cap (``max_new_articles_per_run``) and a per-source cap
    # (``max_new_articles_per_source_per_run``) — the per-source leg
    # is what keeps one fast source from eating the whole run (the
    # BBC-dominance root cause, 2026-11-30). Per-source counts live
    # in budget["per_source"], keyed by source id.
    budget = {"new": 0, "skipped_cap": 0, "per_source": {}}
    try:
        with get_session(engine) as session:
            due = due_sources(session, now_naive)
            due = due[: settings.max_feeds_per_run]
            summary["sources_due"] = len(due)
            for source in due:
                per = _check_one_source(
                    session, source, fetcher, settings, now_naive, dry_run,
                    budget)
                summary["per_source"].append(per)
                summary["sources_checked"] += 1
                summary["items_found"] += per["items_found"]
                summary["articles_new"] += per["articles_new"]
                summary["jobs_enqueued"] += per["jobs_enqueued"]
                summary["articles_skipped_cap"] += per.get("articles_skipped_cap", 0)
                if per["status"] == "ok":
                    summary["sources_ok"] += 1
                elif per["status"] == "not_modified":
                    summary["not_modified"] += 1
                    summary["sources_ok"] += 1
                else:
                    summary["sources_failed"] += 1
            if not dry_run:
                session.add(SystemLog(
                    level="INFO", component="feed_monitor",
                    message=(f"collection cycle: {summary['sources_checked']} "
                             f"source(s) checked, {summary['articles_new']} "
                             f"new article(s), {summary['jobs_enqueued']} "
                             f"job(s) enqueued, {summary['sources_failed']} "
                             f"source(s) failed"),
                    context={"sources_due": summary["sources_due"],
                             "items_found": summary["items_found"],
                             "articles_new": summary["articles_new"],
                             "sources_failed": summary["sources_failed"]},
                ))
        summary["finished_at"] = _utcnow_naive().isoformat()
    finally:
        if own_fetcher:
            fetcher.close()
        if own_engine:
            engine.dispose()
    summary["duration_ms"] = int((time.monotonic() - started) * 1000)
    return summary


def _check_one_source(session, source: Source, fetcher: FeedFetcher,
                      settings: Settings, now: datetime,
                      dry_run: bool, budget: dict | None = None) -> dict:
    """Fetch + parse + dedup + insert for one source. Never raises: any
    failure is recorded on the source and returned as a per-source dict."""
    per = {
        "source_id": source.id, "slug": source.slug, "status": "error",
        "http_status": None, "items_found": 0, "articles_new": 0,
        "jobs_enqueued": 0, "articles_skipped_cap": 0, "error": None,
    }
    try:
        etag, last_modified = _stored_conditionals(source)
        fetched = fetcher.fetch(source.feed_url, etag=etag,
                                last_modified=last_modified)
        per["http_status"] = fetched.http_status
        if fetched.error is not None:
            per["error"] = fetched.error
            _record_check(session, source, fetched, now, status=_status_for(fetched),
                          dry_run=dry_run)
            return per
        if fetched.not_modified:
            per["status"] = "not_modified"
            _record_check(session, source, fetched, now, status="ok",
                          dry_run=dry_run)
            return per
        parsed = parse_feed(fetched.content)
        per["items_found"] = len(parsed.items)
        if parsed.warnings:
            per["error"] = "; ".join(parsed.warnings[:3])
        new_count, jobs_count, skipped = _insert_new_items(
            session, source, parsed.items, now, dry_run, settings, budget,
            fetcher=fetcher)
        per["articles_new"] = new_count
        per["jobs_enqueued"] = jobs_count
        per["articles_skipped_cap"] = skipped
        per["status"] = "ok"
        _record_check(session, source, fetched, now, status="ok",
                      items_found=len(parsed.items), new_items=new_count,
                      dry_run=dry_run, error=per["error"])
        if not dry_run:
            _store_conditionals(source, fetched)
        return per
    except Exception as exc:  # one bad feed must not stop the cycle
        per["error"] = f"unexpected error: {exc!r}"
        try:
            _record_check(session, source, None, now, status="error",
                          dry_run=dry_run, error=per["error"])
        except Exception:
            session.rollback()
        return per


def _status_for(fetched: FetchResult) -> str:
    """Map a failed fetch onto a source_checks status value."""
    if fetched.http_status == 403:
        return "blocked"
    if fetched.error and "timeout" in fetched.error.lower():
        return "timeout"
    if fetched.http_status is not None and fetched.http_status >= 400:
        return "error"
    return "error"


def _record_check(session, source: Source, fetched: FetchResult | None,
                  now: datetime, status: str, items_found: int = 0,
                  new_items: int = 0, dry_run: bool = False,
                  error: str | None = None) -> None:
    """Update the source's health fields and write a source_checks row.
    In dry-run mode only the in-memory source object is touched (the
    session is rolled back by the caller... in practice dry-run still
    runs inside get_session, so we must NOT add rows at all)."""
    if dry_run:
        return
    source.last_checked_at = now
    if status == "ok":
        source.last_success_at = now
        source.last_error = None
    else:
        source.last_error = error or (
            fetched.error if fetched else "unknown error")
    session.add(SourceCheck(
        source_id=source.id, checked_at=now, status=status,
        http_status=fetched.http_status if fetched else None,
        items_found=items_found, new_items=new_items,
        duration_ms=fetched.duration_ms if fetched else None,
        error=error or (fetched.error if fetched else None),
    ))
    session.flush()


def _cap_excerpt(text: str) -> str | None:
    """Cap an excerpt at MAX_EXCERPT_CHARS, the same rule apply_mode
    uses for feed descriptions (199 chars + ellipsis = 200 total)."""
    if not text:
        return None
    text = " ".join(str(text).split())
    if len(text) > MAX_EXCERPT_CHARS:
        text = text[:MAX_EXCERPT_CHARS - 1].rstrip() + "…"
    return text or None


def _insert_new_items(session, source: Source, items: list[FeedItem],
                      now: datetime, dry_run: bool,
                      settings: Settings | None = None,
                      budget: dict | None = None,
                      fetcher=None) -> tuple[int, int, int]:
    """Insert items that are not already stored. Returns
    (new_articles, jobs_enqueued, skipped_by_cap). In dry-run mode counts
    what *would* be inserted, without writing anything. The per-run
    new-article budget (``settings.max_new_articles_per_run``) caps
    inserts; excess new items are counted as skipped, not inserted.

    All dedup lives in the discovery service
    (:func:`article_discovery.discover`): exact duplicates return the
    existing row without consuming budget, new items insert + enqueue
    an extract job + run the near-duplicate / story-grouping check —
    except Mode B items, which enqueue no job (complete from the
    feed) and are not counted here as jobs.

    Sitemap sources (CNN, 2026-11-30) carry no excerpt, so a NEW
    Mode B article from one gets its excerpt from the article page's
    meta description (head metadata only, never the body — see
    :mod:`backend.app.services.meta_description`). Only genuinely
    new items are enriched, so the extra fetches are bounded by the
    per-source cap; a failed enrichment leaves the excerpt empty
    and the publish gate refuses the article instead of publishing
    it excerpt-less. ``fetcher`` is optional: without it (dry runs,
    unit tests) no enrichment is attempted.
    """
    new_count = 0
    jobs_count = 0
    skipped = 0
    cap = settings.max_new_articles_per_run if settings else None
    per_source_cap = (settings.max_new_articles_per_source_per_run
                      if settings else None)
    for item in items:
        if not item.link:
            continue  # an item without a link has no stable identity
        result = discover(item, source, session, now=now, dry_run=dry_run,
                          budget=budget, cap=cap,
                          per_source_cap=per_source_cap)
        if result["outcome"] == "new":
            new_count += 1
            article = result.get("article")
            if (not dry_run and fetcher is not None
                    and article is not None
                    and article.content_mode == "B"
                    and not (article.summary or "").strip()
                    and getattr(source, "feed_format", "") == "sitemap"):
                excerpt = fetch_meta_description(
                    fetcher,
                    article.original_url or article.canonical_url)
                capped = _cap_excerpt(excerpt)
                if capped:
                    # Source-name scrub (owner order 2026-11-30):
                    # a sitemap meta description can name its
                    # publisher ("vetted by Guardian US"); the
                    # stored summary must not carry it. The
                    # dek-leak scrub (Phase 38) runs on it too: a
                    # meta description can end with a WordPress
                    # footer ("The post ... appeared first on ...")
                    # and the summary IS the shipped dek.
                    capped = scrub_source_names(capped)[0]
                    capped = scrub_dek_leaks(capped)
                    article.summary = capped
                    session.flush()
            # A real job, or one counted in dry-run — except Mode B,
            # which enqueues no extract job (its article is complete
            # from the feed). In dry-run no job row exists, so the
            # source's mode decides whether one would be enqueued.
            if dry_run:
                if mode_for(source, session) != "B":
                    jobs_count += 1
            elif result.get("job") is not None:
                jobs_count += 1
        elif result["outcome"] == "skipped_cap":
            skipped += 1
    if new_count:
        session.flush()
    return new_count, jobs_count, skipped


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run one feed-collection cycle.")
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite DB path (default: ANE_DB_PATH or data/ane.db)")
    parser.add_argument("--dry-run", action="store_true",
                        help="fetch + parse only; write nothing to the DB")
    parser.add_argument("--max-feeds", type=int, default=None,
                        help="override settings.max_feeds_per_run for this run")
    args = parser.parse_args(argv)
    settings = load_settings()
    if args.max_feeds is not None:
        # Settings is frozen; build a copy with the override.
        from dataclasses import replace
        settings = replace(settings, max_feeds_per_run=args.max_feeds)
    engine = get_engine(settings, db_path=args.db)
    try:
        summary = run_cycle(engine=engine, settings=settings,
                            dry_run=args.dry_run)
    finally:
        engine.dispose()
    print(f"cycle {'(dry run) ' if args.dry_run else ''}complete: "
          f"{summary['sources_checked']} source(s) checked, "
          f"{summary['items_found']} item(s) found, "
          f"{summary['articles_new']} new article(s), "
          f"{summary['jobs_enqueued']} job(s) enqueued, "
          f"{summary['articles_skipped_cap']} skipped (per-run cap), "
          f"{summary['sources_failed']} failed "
          f"({summary['duration_ms']} ms)")
    for per in summary["per_source"]:
        line = (f"  {per['slug']}: {per['status']} "
                f"http={per['http_status']} items={per['items_found']} "
                f"new={per['articles_new']}")
        if per["error"]:
            line += f" error={per['error'][:160]}"
        print(line)
    return 1 if summary["sources_failed"] and not summary["sources_ok"] else 0


if __name__ == "__main__":
    sys.exit(main())
