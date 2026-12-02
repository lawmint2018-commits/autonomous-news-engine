#!/usr/bin/env python3
"""One-time purge: remove commerce / shopping / deals stories from
the live site (Fix 1, owner order 2026-12-03).

The commerce flood comes mainly from CNN's sitemap (CNN
Underscored deals, re-listed every cycle) and the Guardian's
Filter vertical — Cyber Monday / Black Friday roundups published
as "news". Phase 29 already excludes commerce from
news-sitemap.xml, but the stories are still live article pages,
still in newsroom.json and still in the main sitemap.xml. The
ingest filter (``article_discovery.discover``) stops new ones;
this script removes the ones already stored.

What the script does (in order):

1. **Find** — every article where
   :func:`backend.app.services.major.is_commerce` (title + URL)
   is true and whose ``processing_status`` is ``published`` or
   ``extracted`` — the only statuses that can reach (or are on)
   the site. ``rejected`` / ``failed`` commerce rows are already
   off the site and are left alone (and reported), so their
   fingerprint dedup history survives. The one known
   false positive the rule must NOT catch — BBC business news
   "Discount retailer Poundstretcher up for sale" — is excluded
   by the rule itself (see ``major._NOT_COMMERCE_RE``) and is
   verified still present after the purge.
2. **Purge** — delete the found articles from the DB (ORM delete,
   so versions/metadata/images/tags cascade; the DB-level CASCADE
   handles story links and publication logs). Pending extract /
   rewrite jobs for purged articles are cancelled first. The data
   stays recoverable from git history (``data/ane.db`` is
   committed every cycle) — this is a removal from the live DB,
   not an unrecoverable wipe.
3. **Rebuild** — regenerate the site outputs from the purged DB
   (``build_site``: newsroom.json, article pages, sitemap.xml,
   news-sitemap.xml, feed.xml) and verify the purged slugs are
   absent from newsroom.json and BOTH sitemaps, and that the
   Cyber Monday article
   ``150-cyber-monday-deals-you-can-still-snag-for-now-vetted-by-the-guardian-us``
   is gone.

Titles are NEVER touched. Article bodies are never touched —
only commerce rows are deleted, whole.

Idempotency: re-running the script after a partial run deletes
only what is left (already-deleted rows are gone; the commerce
selector no longer matches them). A second run reports 0 deleted
and rebuilds + verifies the same clean state.

Usage::

    python scripts/purge_commerce.py --db /tmp/ane-copy.db --dry-run
    python scripts/purge_commerce.py --db /tmp/ane-copy.db --out-dir /tmp/site-out
    python scripts/purge_commerce.py --db data/ane.db   # needs ANE_PURGE_COMMERCE_ALLOW_PROD=1

Safety: the script REFUSES to run against the repo's own
``data/ane.db`` unless the environment variable
``ANE_PURGE_COMMERCE_ALLOW_PROD=1`` is set. Local runs must use
a COPY of the DB. Exit 0 when the run completes (even when
nothing was left to purge), 1 on a script crash or a failed
post-purge verification, 2 when the production guard refuses.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path

# The script lives in scripts/; the repo root is its parent, and
# the package import path is the repo root.
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from backend.app.config import load_settings  # noqa: E402
from backend.app.database import get_engine, get_session  # noqa: E402
from backend.app.migrate import migrate as run_migrations  # noqa: E402
from backend.app.models import Article, ProcessingJob  # noqa: E402
from backend.app.services.major import is_commerce  # noqa: E402
from backend.app.sitegen.build import build_site  # noqa: E402

#: Set this in the workflow only. A local run against the repo's
#: own production DB is refused without it.
ALLOW_PROD_ENV = "ANE_PURGE_COMMERCE_ALLOW_PROD"

#: Only these statuses can reach (or are on) the site. Rejected /
#: failed rows are already off the site and are left alone.
_PURGE_STATUSES = ("published", "extracted")

#: The Cyber Monday article the owner order names explicitly; the
#: verification fails if it survives the purge in any output.
TARGET_SLUG = ("150-cyber-monday-deals-you-can-still-snag-for-now-"
               "vetted-by-the-guardian-us")

#: A genuine business story the commerce rule must NOT catch; the
#: verification fails if the purge removes it.
MUST_KEEP_SLUG = "discount-retailer-poundstretcher-up-for-sale-boss-tells-staff"

#: Delete in batches of this size (one commit per batch).
_BATCH = 100


def _resolve_db(db_arg: Path | None, settings) -> Path:
    """The DB to run against, resolved against the repo root."""
    db_path = db_arg or settings.db_path
    db_path = Path(db_path)
    if not db_path.is_absolute():
        db_path = (REPO_ROOT / db_path).resolve()
    return db_path


def _article_url(article: Article) -> str | None:
    return article.original_url or article.published_url


def find_commerce(session) -> dict:
    """Classify every article with the shared commerce rule. No
    writes. Returns the purge set (published / extracted commerce),
    the already-off-site commerce rows, and totals."""
    articles = session.query(Article).all()
    commerce = [a for a in articles
                if is_commerce(a.title or "", url=_article_url(a))]
    purge = [a for a in commerce
             if a.processing_status in _PURGE_STATUSES]
    off_site = [a for a in commerce
                if a.processing_status not in _PURGE_STATUSES]
    return {
        "total": len(articles),
        "commerce_total": len(commerce),
        "purge": purge,
        "purge_by_status": Counter(a.processing_status for a in purge),
        "off_site": off_site,
        "off_site_by_status": Counter(
            a.processing_status for a in off_site),
    }


def _delete_batch(session, ids: list[int]) -> int:
    """Delete one batch of articles (ORM delete, cascades apply)."""
    count = 0
    for article_id in ids:
        article = session.get(Article, article_id)
        if article is None:
            continue
        session.delete(article)
        count += 1
    session.commit()
    return count


def purge(session, drop: list[Article]) -> dict:
    """Delete the commerce articles; cancel their pending jobs
    first."""
    ids = [a.id for a in drop]
    id_set = set(ids)
    cancelled = 0
    if id_set:
        pending = (session.query(ProcessingJob)
                   .filter(ProcessingJob.status.in_(
                       ("pending", "queued", "processing",
                        "retry_scheduled")))
                   .all())
        for job in pending:
            payload = job.payload or {}
            if payload.get("article_id") in id_set:
                job.status = "cancelled"
                cancelled += 1
        session.commit()
    deleted = 0
    for start in range(0, len(ids), _BATCH):
        deleted += _delete_batch(session, ids[start:start + _BATCH])
    return {"deleted": deleted, "jobs_cancelled": cancelled}


def verify_outputs(out_dir: Path, live_json_path: Path | None,
                   purged_slugs: list[str]) -> dict:
    """Verify the purged slugs are absent from the rebuilt site
    outputs (newsroom stories, BOTH sitemaps) and that the
    must-keep business story survived. Returns the check dict;
    ``ok`` is False when any check fails."""
    newsroom_path = out_dir / "data" / "newsroom.json"
    newsroom = json.loads(newsroom_path.read_text(encoding="utf-8"))
    live_slugs = {s.get("id") for s in newsroom.get("stories") or []}
    sitemap = (out_dir / "sitemap.xml").read_text(encoding="utf-8")
    news_sitemap = (out_dir / "news-sitemap.xml").read_text(
        encoding="utf-8")
    leaked_newsroom = sorted(set(purged_slugs) & live_slugs)
    leaked_sitemap = sorted(s for s in purged_slugs if s in sitemap)
    leaked_news_sitemap = sorted(
        s for s in purged_slugs if s in news_sitemap)
    target_gone = (TARGET_SLUG not in live_slugs
                   and TARGET_SLUG not in sitemap
                   and TARGET_SLUG not in news_sitemap)
    must_keep_ok = MUST_KEEP_SLUG in live_slugs
    # The live (fast-path) newsroom next to the DB, when written,
    # must agree with the deployed one on the purge.
    live_leaked: list[str] = []
    if live_json_path is not None and live_json_path.is_file():
        live = json.loads(live_json_path.read_text(encoding="utf-8"))
        live_story_slugs = {s.get("id")
                            for s in live.get("stories") or []}
        live_leaked = sorted(set(purged_slugs) & live_story_slugs)
    ok = (not leaked_newsroom and not leaked_sitemap
          and not leaked_news_sitemap and target_gone and must_keep_ok
          and not live_leaked)
    return {
        "ok": ok,
        "newsroom_stories": len(live_slugs),
        "leaked_newsroom": leaked_newsroom,
        "leaked_sitemap": leaked_sitemap,
        "leaked_news_sitemap": leaked_news_sitemap,
        "target_slug_gone": target_gone,
        "must_keep_slug_present": must_keep_ok,
        "live_json_leaked": live_leaked,
    }


def run(db_path: Path, settings, *, dry_run: bool,
        out_dir: Path | None = None,
        live_json_path: Path | None = None) -> dict:
    """Run the purge. Returns the JSON report."""
    out_dir = out_dir or Path(settings.dist_dir)
    live_json_path = (live_json_path
                      if live_json_path is not None
                      else Path(db_path).parent / "newsroom.json")
    engine = get_engine(settings, db_path=db_path)
    report: dict = {
        "dry_run": dry_run,
        "db": str(db_path),
        "out_dir": str(out_dir),
        "target_slug": TARGET_SLUG,
        "must_keep_slug": MUST_KEEP_SLUG,
    }
    try:
        with get_session(engine) as session:
            info = find_commerce(session)
            report["total_before"] = info["total"]
            report["commerce_total"] = info["commerce_total"]
            report["purge_total"] = len(info["purge"])
            report["purge_by_status"] = dict(info["purge_by_status"])
            report["purge_slugs"] = sorted(
                a.slug for a in info["purge"])
            report["purge_titles"] = [
                a.title for a in sorted(info["purge"], key=lambda a: a.id)]
            report["off_site_total"] = len(info["off_site"])
            report["off_site_by_status"] = dict(
                info["off_site_by_status"])
            report["off_site_slugs"] = sorted(
                a.slug for a in info["off_site"])
            if dry_run:
                report["action"] = "dry-run only, nothing changed"
                return report
            purged = purge(session, info["purge"])
            report.update(purged)
            info_after = find_commerce(session)
            report["total_after"] = info_after["total"]
            report["commerce_remaining"] = info_after["commerce_total"]
            report["purge_remaining"] = len(info_after["purge"])
        engine.dispose()
        # Rebuild the site from the purged DB (writes newsroom.json,
        # article pages, sitemaps and feed into out_dir, and the
        # live fast-path newsroom to live_json_path).
        stats = build_site(
            db_path, out_dir, site_url=settings.site_url,
            brand=settings.project_name, settings=settings,
            live_json_path=live_json_path)
        report["site"] = {
            "sitegen_articles": stats["articles"],
            "gate_excluded": stats.get("gate_excluded", []),
        }
        report["verification"] = verify_outputs(
            out_dir, live_json_path, report["purge_slugs"])
        return report
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description="Purge commerce / shopping / deals stories "
                    "(Fix 1, owner order 2026-12-03). Titles and "
                    "bodies are never touched — commerce rows are "
                    "deleted whole.")
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite DB path (default: ANE_DB_PATH / "
                             "data/ane.db)")
    parser.add_argument("--dry-run", action="store_true",
                        help="report only; change nothing")
    parser.add_argument("--out-dir", type=Path, default=None,
                        help="site output dir for the rebuild "
                             "(default: settings.dist_dir)")
    parser.add_argument("--live-json-path", type=Path, default=None,
                        help="live fast-path newsroom.json path "
                             "(default: newsroom.json next to the DB)")
    args = parser.parse_args(argv)
    settings = load_settings()
    db_path = _resolve_db(args.db, settings)
    if (db_path.resolve() == (REPO_ROOT / "data" / "ane.db").resolve()
            and os.environ.get(ALLOW_PROD_ENV) != "1"):
        print(f"purge_commerce: refusing to run against the repo's "
              f"own data/ane.db without {ALLOW_PROD_ENV}=1 "
              f"(run against a COPY of the DB)",
              file=sys.stderr)
        return 2
    if not db_path.is_file():
        print(f"purge_commerce: no such DB file: {db_path}",
              file=sys.stderr)
        return 1
    run_migrations(db_path)
    try:
        report = run(db_path, settings, dry_run=args.dry_run,
                     out_dir=args.out_dir,
                     live_json_path=args.live_json_path)
    except Exception as exc:  # noqa: BLE001 - crash is exit 1
        print(f"purge_commerce: crashed: {exc!r}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, sort_keys=True, default=str))
    if (not args.dry_run
            and not report.get("verification", {}).get("ok", False)):
        print("purge_commerce: post-purge verification FAILED",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
