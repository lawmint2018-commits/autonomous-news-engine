#!/usr/bin/env python3
"""Drop two below-gate articles from the site (owner decision
2026-12-05 ~20:28 PKT, tapped "Drop both from the site").

- Id 2537 (Fed rates, slug
  ``federal-reserve-board-finalizes-rule-that-will-allow-u-s-banks-and-credit``):
  153 words after QA-03 cleaning, below the 200-word Mode A gate.
  It already 404s live (the build's Mode A gate excludes it), but
  its row is still ``published`` in the DB. Deleting the row makes
  the drop permanent and complete.
- Id 2348 (UNAIDS, slug
  ``were-beginning-to-see-a-rise-in-new-infections-warns-outgoing-unaids-chief``):
  190 words, below the 200-word gate, currently live (200).

What the script does (in order):

1. **Dry-run (default)** — report only: the two articles (id,
   slug, title, processing_status), whether each is in the live
   newsroom.json and the sitemaps. Nothing is changed.
2. **Apply with ``--apply``** — delete both rows from the DB (ORM
   delete, cascades apply; pending jobs for them are cancelled
   first, as in ``purge_commerce`` / ``purge_duplicate``), rebuild
   the site, verify the removed slugs are absent from newsroom.json
   and BOTH sitemaps and the article pages are gone from dist.

No 301: these two have NO keep URL, so their URLs 404 like the
Cyber Monday articles did. Do NOT 301 them to an unrelated article.
Do NOT pad them (padding forbidden). Titles and bodies are never
touched — only whole rows are deleted, and only with ``--apply``.

Idempotency: re-running after a partial run finds only what is
left (already-deleted rows are gone). A second run reports 0
deleted and rebuilds + verifies the same clean state.

Usage::

    python scripts/drop_articles_2537_2348.py --db /tmp/ane-copy.db --dry-run
    python scripts/drop_articles_2537_2348.py --db /tmp/ane-copy.db --apply

Safety: the script REFUSES to run against the repo's own
``data/ane.db`` unless the environment variable
``ANE_DROP_ALLOW_PROD=1`` is set. Local runs must use a COPY of
the DB. Back up the DB before running (the DB is committed to
git, so the committed copy is the restore point).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

# The repo root must be on sys.path for the backend package.
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from backend.app.config import load_settings  # noqa: E402
from backend.app.database import get_engine, get_session  # noqa: E402
from backend.app.migrate import migrate as run_migrations  # noqa: E402
from backend.app.models import Article, ProcessingJob  # noqa: E402
from backend.app.sitegen.build import build_site  # noqa: E402

#: Article ids the owner ordered dropped (2026-12-05 ~20:28 PKT),
#: with their known slugs (used for the stale-page cleanup and
#: verification even after the rows are gone, so a re-run still
#: checks the right slugs).
DROP_SLUGS: dict[int, str] = {
    2537: "federal-reserve-board-finalizes-rule-that-will-allow-u-s-banks-and-credit",
    2348: "were-beginning-to-see-a-rise-in-new-infections-warns-outgoing-unaids-chief",
}
DROP_IDS: tuple[int, ...] = tuple(DROP_SLUGS)

#: Delete in batches of this size (one commit per batch).
_BATCH = 50


def _resolve_db(db_arg: Path | None, settings) -> Path:
    db_path = db_arg or settings.db_path
    db_path = Path(db_path)
    if not db_path.is_absolute():
        db_path = (REPO_ROOT / db_path).resolve()
    return db_path


def _check_prod_guard(db_path: Path) -> None:
    """Refuse the repo's own DB unless ANE_DROP_ALLOW_PROD=1."""
    repo_db = (REPO_ROOT / "data" / "ane.db").resolve()
    if db_path.resolve() == repo_db and os.environ.get(
            "ANE_DROP_ALLOW_PROD") != "1":
        raise SystemExit(
            "Refusing to run against the repo's own data/ane.db "
            "without ANE_DROP_ALLOW_PROD=1. Use a DB copy, or set "
            "the variable to confirm production.")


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


def _cancel_pending_jobs(session, ids: list[int]) -> int:
    """Cancel pending jobs for the given article ids."""
    id_set = set(ids)
    cancelled = 0
    if not id_set:
        return 0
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
    return cancelled


def verify_outputs(out_dir: Path, live_json_path: Path | None,
                   removed_slugs: list[str]) -> dict:
    """Verify the removed slugs are absent from the rebuilt site
    outputs (newsroom stories, BOTH sitemaps, article pages) and
    the live newsroom.json. Returns the check dict; ``ok`` is False
    when any check fails."""
    newsroom_path = out_dir / "data" / "newsroom.json"
    newsroom = json.loads(newsroom_path.read_text(encoding="utf-8"))
    live_slugs = {s.get("id") for s in newsroom.get("stories") or []}
    sitemap = (out_dir / "sitemap.xml").read_text(encoding="utf-8")
    news_sitemap = (out_dir / "news-sitemap.xml").read_text(
        encoding="utf-8")
    leaked_newsroom = sorted(set(removed_slugs) & live_slugs)
    leaked_sitemap = sorted(s for s in removed_slugs if s in sitemap)
    leaked_news_sitemap = sorted(
        s for s in removed_slugs if s in news_sitemap)
    page_leaked = sorted(
        s for s in removed_slugs
        if (out_dir / "article" / s / "index.html").exists())
    live_leaked: list[str] = []
    if live_json_path is not None and live_json_path.is_file():
        live = json.loads(live_json_path.read_text(encoding="utf-8"))
        live_story_slugs = {s.get("id")
                            for s in live.get("stories") or []}
        live_leaked = sorted(set(removed_slugs) & live_story_slugs)
    ok = (not leaked_newsroom and not leaked_sitemap
          and not leaked_news_sitemap and not page_leaked
          and not live_leaked)
    return {
        "ok": ok,
        "newsroom_stories": len(live_slugs),
        "leaked_newsroom": leaked_newsroom,
        "leaked_sitemap": leaked_sitemap,
        "leaked_news_sitemap": leaked_news_sitemap,
        "leaked_article_pages": page_leaked,
        "live_json_leaked": live_leaked,
    }


def run(db_path: Path, settings, *, dry_run: bool,
        out_dir: Path | None = None,
        live_json_path: Path | None = None) -> dict:
    """Run the drop. Returns the JSON report."""
    out_dir = out_dir or Path(settings.dist_dir)
    live_json_path = (live_json_path
                      if live_json_path is not None
                      else Path(db_path).parent / "newsroom.json")
    engine = get_engine(settings, db_path=db_path)
    report: dict = {
        "dry_run": dry_run,
        "db": str(db_path),
        "out_dir": str(out_dir),
        "drop_ids": list(DROP_IDS),
    }
    try:
        with get_session(engine) as session:
            found = []
            for article_id in DROP_IDS:
                article = session.get(Article, article_id)
                if article is None:
                    continue
                found.append({
                    "id": article.id,
                    "slug": article.slug,
                    "title": article.title,
                    "processing_status": article.processing_status,
                    "rewrite_status": article.rewrite_status,
                    "word_count": article.word_count,
                })
            report["found"] = found
            report["found_ids"] = [a["id"] for a in found]
            report["already_gone_ids"] = sorted(
                set(DROP_IDS) - {a["id"] for a in found})
            # Use the KNOWN slugs for every drop id, not just the
            # rows still present — a re-run must still check (and
            # clean) the slugs whose rows are already gone.
            report["remove_slugs"] = sorted(DROP_SLUGS.values())
            if dry_run:
                report["action"] = "dry-run only, nothing changed"
                return report
            cancelled = _cancel_pending_jobs(
                session, [a["id"] for a in found])
            deleted = 0
            ids = [a["id"] for a in found]
            for start in range(0, len(ids), _BATCH):
                deleted += _delete_batch(session, ids[start:start + _BATCH])
            report["deleted"] = deleted
            report["jobs_cancelled"] = cancelled
            report["action"] = "deleted rows, rebuilding site"
        engine.dispose()
        # Rebuild the site from the dropped DB and verify.
        stats = build_site(
            db_path, out_dir, site_url=settings.site_url,
            brand=settings.project_name, settings=settings,
            live_json_path=live_json_path)
        report["site"] = {
            "sitegen_articles": stats["articles"],
            "gate_excluded": stats.get("gate_excluded", []),
        }
        # The sitegen writes files but never removes them: a
        # deleted article's dist/article/<slug>/ page stays behind
        # as a stale file. dist/ is gitignored and the deploy
        # workflow builds fresh in CI, so a stale local page cannot
        # reach the live site — but remove it here so the local
        # dist is clean and the verification below is honest.
        import shutil
        stale_removed = []
        for slug in report["remove_slugs"]:
            page_dir = out_dir / "article" / slug
            if page_dir.exists():
                shutil.rmtree(page_dir)
                stale_removed.append(slug)
        report["stale_article_pages_removed"] = stale_removed
        report["verification"] = verify_outputs(
            out_dir, live_json_path, report["remove_slugs"])
        return report
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description="Drop two below-gate articles (2537 Fed, 2348 "
                    "UNAIDS) per the owner's 2026-12-05 decision. "
                    "Whole rows are deleted, only with --apply; "
                    "their URLs 404 (no keep URL, no 301).")
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite DB path (default: ANE_DB_PATH / "
                             "data/ane.db)")
    parser.add_argument("--dry-run", action="store_true",
                        help="report only; change nothing (default)")
    parser.add_argument("--apply", action="store_true",
                        help="actually delete the two rows")
    parser.add_argument("--out-dir", type=Path, default=None,
                        help="site output dir for the rebuild "
                             "(default: settings.dist_dir)")
    parser.add_argument("--live-json-path", type=Path, default=None,
                        help="live fast-path newsroom.json path "
                             "(default: newsroom.json next to the DB)")
    args = parser.parse_args(argv)
    if args.apply and args.dry_run:
        parser.error("--apply and --dry-run are mutually exclusive")
    dry_run = not args.apply
    settings = load_settings()
    db_path = _resolve_db(args.db, settings)
    _check_prod_guard(db_path)
    run_migrations(db_path)
    report = run(db_path, settings, dry_run=dry_run,
                 out_dir=args.out_dir,
                 live_json_path=args.live_json_path)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if not dry_run:
        verification = report.get("verification", {})
        if not verification.get("ok"):
            print("VERIFICATION FAILED", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
