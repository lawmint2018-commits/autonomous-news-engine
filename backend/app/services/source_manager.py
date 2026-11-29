"""Source registry management (Phase 3, spec section 7).

CRUD for :class:`backend.app.models.Source` plus the health view and the
due-source selection the collection cycle uses. All functions take an
open SQLAlchemy session owned by the caller; none commit (the caller —
``feed_monitor`` or ``seed_sources`` — owns the transaction).

``test_feed`` fetches and parses one feed and returns the items plus
diagnostics WITHOUT inserting anything into the database.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from backend.app.config import Settings, load_settings
from backend.app.models import Article, Source, SourceCheck, SourcePermission
from backend.app.services.feed_fetcher import FeedFetcher, FetchResult
from backend.app.services.feed_parser import ParseResult, parse_feed
from backend.app.security.validation import (
    validate_id,
    validate_source_url,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(name: str) -> str:
    """URL-safe slug from a source name (lowercase, hyphens)."""
    slug = _SLUG_RE.sub("-", name.lower()).strip("-")
    return slug or "source"


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def source_health(session: Session, source: Source) -> dict:
    """Health snapshot for one source (used by list + the dashboard)."""
    last_check = (
        session.query(SourceCheck)
        .filter(SourceCheck.source_id == source.id)
        .order_by(SourceCheck.checked_at.desc())
        .first()
    )
    error_count = (
        session.query(SourceCheck)
        .filter(SourceCheck.source_id == source.id,
                SourceCheck.status.in_(("error", "timeout", "blocked")))
        .count()
    )
    return {
        "id": source.id,
        "name": source.name,
        "slug": source.slug,
        "feed_url": source.feed_url,
        "site_url": source.site_url,
        "country": source.country,
        "language": source.language,
        "category": source.category,
        "feed_format": source.feed_format,
        "is_active": source.is_active,
        "collection_interval_minutes": source.collection_interval_minutes,
        "permission_full_text": source.permission_full_text,
        "permission_images": source.permission_images,
        "permission_link_out": source.permission_link_out,
        "last_checked_at": source.last_checked_at,
        "last_success_at": source.last_success_at,
        "last_discovered_at": source.last_discovered_at,
        "last_error": source.last_error,
        "last_check_status": last_check.status if last_check else None,
        "last_check_http_status": last_check.http_status if last_check else None,
        "last_check_items_found": last_check.items_found if last_check else None,
        "error_count": error_count,
    }


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------

def add_source(session: Session, *, name: str, feed_url: str,
               site_url: str | None = None, country: str | None = None,
               language: str = "en", category: str | None = None,
               feed_format: str = "rss",
               collection_interval_minutes: int = 15,
               timeout_s: float = 20.0, max_retries: int = 3,
               permission_full_text: bool = False,
               permission_images: bool = False,
               permission_link_out: bool = True,
               permission_basis: str = "unknown",
               permission_notes: str | None = None,
               feed_urls_alternate: list[str] | None = None,
               extraction_rules: dict | None = None,
               publication_rules: dict | None = None,
               slug: str | None = None,
               dns_check: bool = True) -> Source:
    """Insert a source. Raises ValueError on a duplicate slug/feed URL or
    on an invalid feed URL (Phase 11: :func:`validate_source_url` —
    http(s) only, host present, SSRF-checked).

    ``dns_check`` is passed through to :func:`validate_source_url`;
    it is False only for the seed fallback (Phase 12 fix F2), which
    records a source whose host does not resolve from this VM as
    ``unverified_vm`` instead of aborting the seed. Every other
    caller leaves it True."""
    slug = slug or slugify(name)
    if session.query(Source).filter(Source.slug == slug).first() is not None:
        raise ValueError(f"a source with slug {slug!r} already exists")
    if session.query(Source).filter(Source.feed_url == feed_url).first() is not None:
        raise ValueError(f"a source with feed URL {feed_url!r} already exists")
    validate_source_url(feed_url, dns_check=dns_check)
    source = Source(
        name=name, slug=slug, feed_url=feed_url,
        feed_urls_alternate=feed_urls_alternate, site_url=site_url,
        country=country, language=language, category=category,
        feed_format=feed_format,
        collection_interval_minutes=collection_interval_minutes,
        timeout_s=timeout_s, max_retries=max_retries,
        permission_full_text=permission_full_text,
        permission_images=permission_images,
        permission_link_out=permission_link_out,
        extraction_rules=extraction_rules,
        publication_rules=publication_rules,
    )
    session.add(source)
    session.flush()
    # Record the permission decision explicitly (audit trail, spec §7).
    for kind, allowed in (
        ("full_text", permission_full_text),
        ("images", permission_images),
        ("link_out", permission_link_out),
    ):
        session.add(SourcePermission(
            source_id=source.id, permission_kind=kind, allowed=allowed,
            basis=permission_basis, notes=permission_notes,
            checked_at=_utcnow_naive(),
        ))
    return source


def get_source(session: Session, source_id: int) -> Source | None:
    return session.get(Source, source_id)


def get_source_by_slug(session: Session, slug: str) -> Source | None:
    return session.query(Source).filter(Source.slug == slug).first()


def update_source(session: Session, source: Source, *,
                  dns_check: bool = True, **fields) -> Source:
    """Update whitelisted fields on a source. Unknown fields raise
    ValueError (a typo must not silently do nothing).

    ``dns_check`` is passed through to the feed-URL validation;
    it is False only for the seed fallback (Phase 12 fix F2)."""
    allowed = {
        "name", "feed_url", "feed_urls_alternate", "site_url", "country",
        "language", "category", "feed_format",
        "collection_interval_minutes", "timeout_s", "max_retries",
        "rate_limit_per_minute", "is_active", "permission_full_text",
        "permission_images", "permission_link_out", "extraction_rules",
        "publication_rules",
    }
    for key, value in fields.items():
        if key not in allowed:
            raise ValueError(f"cannot update field {key!r} on a source")
        if key == "feed_url":
            validate_source_url(str(value), dns_check=dns_check)
        setattr(source, key, value)
    source.updated_at = _utcnow_naive()
    session.flush()
    return source


def disable_source(session: Session, source: Source) -> Source:
    source.is_active = False
    session.flush()
    return source


def enable_source(session: Session, source: Source) -> Source:
    source.is_active = True
    session.flush()
    return source


def delete_source(session: Session, source: Source) -> None:
    """Delete a source. Refuses (ValueError) when published articles
    reference it — deleting a source must never delete articles.
    Sources with no articles delete cleanly (their checks and permission
    rows cascade)."""
    article_count = (
        session.query(Article).filter(Article.source_id == source.id).count()
    )
    if article_count:
        raise ValueError(
            f"cannot delete source {source.slug!r}: it has "
            f"{article_count} article(s); disable it instead")
    session.delete(source)
    session.flush()


def list_sources(session: Session, *, active_only: bool = False) -> list[dict]:
    """All sources with their health snapshot, newest first."""
    query = session.query(Source).order_by(Source.id)
    if active_only:
        query = query.filter(Source.is_active.is_(True))
    return [source_health(session, s) for s in query.all()]


def due_sources(session: Session, now: datetime | None = None) -> list[Source]:
    """Active sources whose re-check interval has elapsed since their
    last check. A source never checked is always due.

    Ordered by staleness — never-checked first, then
    ``last_checked_at`` ascending — so that when the caller truncates
    the list to ``max_feeds_per_run`` the cut drops the *freshest*
    sources, never the highest ids. (Before this fix the list was
    id-ordered and the truncation starved sources 51-55 forever:
    cycle 2026-11-29 14:46 UTC checked 50 of 55 and ids 51-55 were
    never checked.)"""
    now = now or _utcnow_naive()
    due: list[Source] = []
    for source in session.query(Source).filter(
            Source.is_active.is_(True)).order_by(Source.id).all():
        if source.last_checked_at is None:
            due.append(source)
            continue
        interval = timedelta(
            minutes=source.collection_interval_minutes or 15)
        if now - source.last_checked_at >= interval:
            due.append(source)
    due.sort(key=lambda s: (s.last_checked_at is not None,
                            s.last_checked_at or datetime.min))
    return due


# ---------------------------------------------------------------------------
# test_feed — fetch + parse one feed, no inserts
# ---------------------------------------------------------------------------

def test_feed(feed_url: str, settings: Settings | None = None,
              fetcher: FeedFetcher | None = None) -> dict:
    """Fetch and parse ``feed_url`` once. Returns items + diagnostics.
    Writes nothing to the database.

    Result keys: ``feed_url``, ``ok`` (fetch succeeded and items found),
    ``http_status``, ``items`` (list of dicts), ``item_count``,
    ``feed_title``, ``feed_format``, ``warnings`` (parse warnings),
    ``error`` (fetch error, if any), ``duration_ms``.
    """
    settings = settings or load_settings()
    own_fetcher = fetcher is None
    fetcher = fetcher or FeedFetcher(settings)
    try:
        fetched: FetchResult = fetcher.fetch(feed_url)
    finally:
        if own_fetcher:
            fetcher.close()
    if fetched.error is not None or fetched.http_status != 200:
        return {
            "feed_url": feed_url, "ok": False,
            "http_status": fetched.http_status, "items": [], "item_count": 0,
            "feed_title": "", "feed_format": "",
            "warnings": [], "error": fetched.error or
            f"HTTP {fetched.http_status}", "duration_ms": fetched.duration_ms,
        }
    if fetched.not_modified:
        return {
            "feed_url": feed_url, "ok": True,
            "http_status": 304, "items": [], "item_count": 0,
            "feed_title": "", "feed_format": "", "warnings": [],
            "error": None, "duration_ms": fetched.duration_ms,
            "not_modified": True,
        }
    parsed: ParseResult = parse_feed(fetched.content)
    items = [{
        "guid": item.guid,
        "title": item.title,
        "link": item.link,
        "description": item.description,
        "published_at": item.published_at.isoformat() if item.published_at else None,
        "author": item.author,
        "categories": item.categories,
        "image_url": item.image_url,
    } for item in parsed.items]
    return {
        "feed_url": feed_url,
        "ok": len(items) > 0,
        "http_status": fetched.http_status,
        "items": items,
        "item_count": len(items),
        "feed_title": parsed.feed_title,
        "feed_format": parsed.feed_format,
        "warnings": parsed.warnings,
        "error": None if items else "feed parsed but contained no items",
        "duration_ms": fetched.duration_ms,
    }


# ---------------------------------------------------------------------------
# Manual operations (Phase 10): toggle_source / test_feed CLI
# ---------------------------------------------------------------------------

def toggle_source(session: Session, source_id: int) -> dict | None:
    """Flip a source's active flag (Phase 10 manual operation).

    Returns ``{"source_id", "slug", "name", "was_active",
    "is_active"}``, or None when no source has that id. Disabling a
    source stops future collection from it; its articles, checks
    and permission rows are untouched. Flushes; the caller commits.
    """
    source = session.get(Source, source_id)
    if source is None:
        return None
    was_active = bool(source.is_active)
    source.is_active = not was_active
    source.updated_at = _utcnow_naive()
    session.flush()
    return {"source_id": source.id, "slug": source.slug,
            "name": source.name, "was_active": was_active,
            "is_active": bool(source.is_active)}


def main(argv: list[str] | None = None) -> int:
    """``python -m backend.app.services.source_manager
    --toggle-source <id> --db <path>`` — flip a source's active
    flag — or ``--test-feed <id> --db <path> [--result <path>]``
    — fetch + parse that source's feed once (no inserts) and write
    the result JSON to ``<db-parent>/last_feed_test.json`` by
    default. Prints the result as JSON.

    Exit 0 when the operation ran (a failed feed test is still a
    completed test — the failure is in the JSON), 2 when the source
    is not found.
    """
    import argparse
    import json
    from pathlib import Path

    from backend.app.database import get_engine, get_session
    from backend.app.migrate import migrate as run_migrations

    parser = argparse.ArgumentParser(
        description="Source manual operations (Phase 10): toggle a "
                    "source on/off, or test one feed.")
    parser.add_argument("--toggle-source", type=int, default=None,
                        help="sources.id whose active flag to flip")
    parser.add_argument("--test-feed", type=int, default=None,
                        help="sources.id whose feed to fetch + parse once")
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite DB path (default: ANE_DB_PATH / data/ane.db)")
    parser.add_argument("--result", type=Path, default=None,
                        help="where to write the feed-test JSON "
                             "(default: <db-parent>/last_feed_test.json)")
    args = parser.parse_args(argv)
    if (args.toggle_source is None) == (args.test_feed is None):
        parser.error("give exactly one of --toggle-source and --test-feed")
    # Phase 11: ids come from the command line — validate the
    # allowlist charset before they reach a query (negative / zero
    # ids are rejected here with exit 2, not by the database).
    try:
        if args.toggle_source is not None:
            validate_id(args.toggle_source)
        if args.test_feed is not None:
            validate_id(args.test_feed)
    except ValueError as exc:
        print(json.dumps({"status": "invalid_id", "error": str(exc)},
                         indent=2))
        return 2
    settings = load_settings()
    db_path = args.db or settings.db_path
    run_migrations(db_path)
    engine = get_engine(settings, db_path=db_path)
    try:
        with get_session(engine) as session:
            if args.toggle_source is not None:
                result = toggle_source(session, args.toggle_source)
                if result is None:
                    print(json.dumps(
                        {"status": "not_found",
                         "source_id": args.toggle_source,
                         "error": "no source with that id"}, indent=2))
                    return 2
                print(json.dumps({"status": "toggled", **result},
                                 indent=2, default=str))
                return 0
            source = session.get(Source, args.test_feed)
            if source is None:
                print(json.dumps(
                    {"status": "not_found", "source_id": args.test_feed,
                     "error": "no source with that id"}, indent=2))
                return 2
            feed_url = source.feed_url
            source_id, slug = source.id, source.slug
        result = test_feed(feed_url, settings=settings)
        result = {"status": "tested", "source_id": source_id,
                  "source_slug": slug, **result}
        out_path = args.result or Path(db_path).parent / "last_feed_test.json"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, indent=2, default=str)
                            + "\n", encoding="utf-8")
        print(json.dumps(result, indent=2, default=str))
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
