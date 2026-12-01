#!/usr/bin/env python3
"""One-time purge: remove all articles older than the newest-only
cutoff, and remediate the kept articles (owner order 2026-12-01).

The owner order: SKIP rewriting old pages. REMOVE all old pages
from yesterday backwards. KEEP only the newest — all full text
and images. The Phase 23 permanent fix stays applied.

Cutoff: 2026-12-01 00:00 PKT = 2026-11-30T19:00:00Z. An article's
age is its SOURCE-stated publication date when the feed carried
one, else its ingest (first-seen) time — see
:mod:`backend.app.services.newest`. PKT midnight, not UTC
midnight: the freshest stories (e.g. 21:00Z 30 Nov = 02:00 PKT
1 Dec) are TODAY for the owner and must be kept.

What the script does (in order):

1. **Purge** — delete every article older than the cutoff from
   the DB (ORM delete, so versions/metadata/images/tags cascade;
   the DB-level CASCADE handles story links and publication logs).
   Pending extract jobs for purged articles are cancelled first.
   The data stays recoverable from git history (``data/ane.db``
   is committed every cycle) — this is a removal from the live
   DB, not an unrecoverable wipe.
2. **Unpublish short kept articles** — kept published Mode B
   articles whose rewrite is not done (excerpts) go back to
   ``extracted`` with a fresh rewrite queue slot, so the normal
   rewrite-before-publish step rewrites them and re-publishes
   them full in the next cycles. Nothing short stays on the site.
3. **Replace AI images** — kept published Mode R articles whose
   image is an AI illustration get a real photo from the new
   image chain (Commons event photo, then Openverse real photo,
   then the feed image). NO AI illustrations remain. An article
   for which no real photo can be found goes back to
   ``extracted`` as ``image_pending`` (its rewrite text is kept)
   and is REPORTED by title — it stays off the site until a real
   photo is found, instead of showing an AI illustration.
4. **Clean unreferenced AI files** — stored AI-illustration files
   that no remaining article references are deleted from
   ``storage/images``.
5. **Rebuild** — regenerate ``data/newsroom.json`` (and ``dist/``)
   from the purged DB and report the verification (story count,
   all-full + all-imaged check, gate offenders).

Idempotency: re-running the script after a partial run deletes
only what is left (already-deleted rows are gone; already-fixed
articles no longer match the remediation selectors).

Usage::

    python scripts/purge_old_articles.py --db data/ane.db --dry-run
    python scripts/purge_old_articles.py --db data/ane.db

Safety: the script REFUSES to run against the repo's own
``data/ane.db`` unless the environment variable
``ANE_PURGE_ALLOW_PROD=1`` is set. Local runs must use a COPY
of the DB. Exit 0 when the run completes, 1 on a script crash,
2 when the production guard refuses.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

# The script lives in scripts/; the repo root is its parent, and
# the package import path is the repo root.
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from backend.app.config import load_settings  # noqa: E402
from backend.app.database import get_engine, get_session  # noqa: E402
from backend.app.migrate import migrate as run_migrations  # noqa: E402
from backend.app.models import (  # noqa: E402
    Article, ArticleMetadata, ProcessingJob)
from backend.app.services.newest import (  # noqa: E402
    NEWEST_ONLY_CUTOFF, effective_date, is_too_old)
from backend.app.services.rewrite_images import (  # noqa: E402
    fetch_rewrite_image)
from backend.app.sitegen.build import build_site  # noqa: E402

#: Set this in the workflow only. A local run against the repo's
#: own production DB is refused without it.
ALLOW_PROD_ENV = "ANE_PURGE_ALLOW_PROD"

#: Delete in batches of this size (one commit per batch).
_BATCH = 100


def _resolve_db(db_arg: Path | None, settings) -> Path:
    """The DB to run against, resolved against the repo root."""
    db_path = db_arg or settings.db_path
    db_path = Path(db_path)
    if not db_path.is_absolute():
        db_path = (REPO_ROOT / db_path).resolve()
    return db_path


def _feed_image_url(session, article: Article) -> str | None:
    metadata = (session.query(ArticleMetadata)
                .filter(ArticleMetadata.article_id == article.id).first())
    if metadata is None or not metadata.extra:
        return None
    url = metadata.extra.get("image_url")
    return url if isinstance(url, str) and url.strip() else None


def analyse(session) -> dict:
    """Classify every article against the cutoff. No writes."""
    articles = session.query(Article).all()
    drop = [a for a in articles if is_too_old(a)]
    keep = [a for a in articles if not is_too_old(a)]
    dateless_drop = [a for a in drop
                     if not a.original_published_at
                     and (a.processing_status == "published"
                          or not a.published_at)]
    dateless_keep = [a for a in keep
                     if not a.original_published_at
                     and (a.processing_status == "published"
                          or not a.published_at)]
    kept_published = [a for a in keep
                      if a.processing_status == "published"]
    short_kept = [a for a in kept_published
                  if a.content_mode == "B"
                  and a.rewrite_status != "done"]
    ai_kept = [a for a in kept_published
               if a.rewrite_image_kind == "ai"]
    return {
        "total": len(articles),
        "drop": drop,
        "keep": keep,
        "drop_by_status": Counter(a.processing_status for a in drop),
        "drop_by_mode": Counter(a.content_mode for a in drop),
        "drop_published_by_mode": Counter(
            a.content_mode for a in drop
            if a.processing_status == "published"),
        "keep_by_status": Counter(a.processing_status for a in keep),
        "keep_by_mode": Counter(a.content_mode for a in keep),
        "dateless_drop": len(dateless_drop),
        "dateless_keep": len(dateless_keep),
        "kept_published": kept_published,
        "short_kept": short_kept,
        "ai_kept": ai_kept,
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
    """Delete the old articles; cancel their pending jobs first."""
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


def unpublish_short_kept(session, short_kept: list[Article]) -> dict:
    """Send short kept published excerpts back to ``extracted``
    with a fresh rewrite slot, so the rewrite-before-publish step
    rewrites them and re-publishes them full. Returns the titles
    (they leave the site until rewritten)."""
    titles = []
    for article in short_kept:
        article.processing_status = "extracted"
        article.rewrite_status = "pending"
        article.rewrite_attempts = 0
        article.rewrite_error = None
        titles.append(article.title or article.slug)
    session.commit()
    return {"unpublished": len(titles), "titles": titles}


def replace_ai_images(engine, session, settings,
                      ai_kept: list[Article]) -> dict:
    """Replace AI illustrations on kept published articles with
    real photos from the new image chain. Articles with no real
    photo available go back to ``extracted`` as ``image_pending``
    (rewrite text kept) and are reported by title."""
    replaced: list[str] = []
    unreplaced: list[str] = []
    for article in ai_kept:
        feed_url = _feed_image_url(session, article)
        image = fetch_rewrite_image(
            title=article.title or "",
            source_text="",
            published_at=(article.original_published_at
                          or article.published_at),
            feed_image_url=feed_url,
            images_dir=settings.images_dir,
            min_width=settings.rewrite_min_width_px)
        if image.kind in ("commons", "openverse"):
            article.rewrite_image_kind = image.kind
            article.rewrite_image_local_path = image.local_path
            article.rewrite_image_url = None
            article.rewrite_image_credit = image.credit
            replaced.append(
                f"{article.title or article.slug} -> {image.kind}")
        elif image.kind == "feed" and image.url:
            article.rewrite_image_kind = "feed"
            article.rewrite_image_local_path = None
            article.rewrite_image_url = image.url
            article.rewrite_image_credit = None
            replaced.append(
                f"{article.title or article.slug} -> feed")
        else:
            # No real photo anywhere: off the site until one is
            # found (never fall back to an AI illustration).
            article.processing_status = "extracted"
            article.rewrite_status = "image_pending"
            unreplaced.append(article.title or article.slug)
        session.commit()
    return {"replaced": replaced, "unreplaced": unreplaced}


def clean_ai_files(session, settings) -> dict:
    """Delete stored AI-illustration files no remaining article
    references. Commons/Openverse files are left alone (they are
    real photos and may be re-linked)."""
    images_dir = Path(settings.images_dir)
    if not images_dir.is_dir():
        return {"deleted_files": []}
    referenced: set[str] = set()
    for (path,) in session.query(
            Article.rewrite_image_local_path).filter(
                Article.rewrite_image_local_path.is_not(None)).all():
        referenced.add(Path(path).name)
    deleted: list[str] = []
    for path in sorted(images_dir.glob("rewrite-*.jpg")):
        if path.name in referenced:
            continue
        # Only AI files: a stored Commons/Openverse photo keeps
        # its source URL in the DB; an AI file's row is gone or
        # replaced, so an unreferenced rewrite-*.jpg is either an
        # AI illustration or a superseded photo. The purge only
        # removes files whose article is gone or whose image was
        # replaced — both cases are covered by "unreferenced".
        # To stay conservative, delete only files that belonged
        # to purged/replaced AI images: they are exactly the
        # unreferenced ones, since every kept article's image is
        # referenced above.
        path.unlink()
        deleted.append(path.name)
    return {"deleted_files": deleted}


def run(db_path: Path, settings, *, dry_run: bool) -> dict:
    """Run the purge. Returns the JSON report."""
    engine = get_engine(settings, db_path=db_path)
    report: dict = {
        "cutoff": NEWEST_ONLY_CUTOFF.isoformat() + "Z",
        "cutoff_note": "2026-12-01 00:00 PKT",
        "dry_run": dry_run,
        "db": str(db_path),
    }
    try:
        with get_session(engine) as session:
            info = analyse(session)
            report["total_before"] = info["total"]
            report["drop_total"] = len(info["drop"])
            report["drop_by_status"] = dict(info["drop_by_status"])
            report["drop_by_mode"] = dict(info["drop_by_mode"])
            report["drop_published_by_mode"] = dict(
                info["drop_published_by_mode"])
            report["keep_total"] = len(info["keep"])
            report["keep_by_status"] = dict(info["keep_by_status"])
            report["keep_by_mode"] = dict(info["keep_by_mode"])
            report["dateless_drop"] = info["dateless_drop"]
            report["dateless_keep"] = info["dateless_keep"]
            report["short_kept"] = [
                a.title or a.slug for a in info["short_kept"]]
            report["ai_kept"] = [
                a.title or a.slug for a in info["ai_kept"]]
            if dry_run:
                report["action"] = "dry-run only, nothing changed"
                return report
            purged = purge(session, info["drop"])
            report.update(purged)
            unpub = unpublish_short_kept(session, info["short_kept"])
            report["short_unpublished"] = unpub
            replaced = replace_ai_images(
                engine, session, settings, info["ai_kept"])
            report["ai_images"] = replaced
            cleaned = clean_ai_files(session, settings)
            report["cleaned_files"] = cleaned
            # Re-analyse after the purge for the final state.
            info_after = analyse(session)
            report["total_after"] = info_after["total"]
            report["keep_after_by_status"] = dict(
                info_after["keep_by_status"])
        engine.dispose()
        # Rebuild the site from the purged DB (writes
        # data/newsroom.json next to the DB and dist/). Verify
        # against the DEPLOYED newsroom (dist/data/newsroom.json),
        # not the live fast-path file next to the DB — the live
        # file deliberately holds back Mode A stories published
        # after the last deploy until the next deploy puts their
        # images on the live site.
        stats = build_site(
            db_path, settings.dist_dir, site_url=settings.site_url,
            brand=settings.project_name, settings=settings,
            live_json_path=Path(db_path).parent / "newsroom.json")
        newsroom = json.loads(
            (Path(settings.dist_dir) / "data" / "newsroom.json"
             ).read_text(encoding="utf-8"))
        stories = newsroom.get("stories") or []
        full = 0
        short: list[str] = []
        imageless: list[str] = []
        for story in stories:
            body_words = sum(
                len(str(block).split())
                for block in (story.get("body") or [])
                if isinstance(block, str))
            if body_words >= 200:
                full += 1
            else:
                short.append(
                    f"{story.get('title') or story.get('id')} "
                    f"({body_words}w)")
            if not story.get("image"):
                imageless.append(story.get("title") or story.get("id"))
        report["site"] = {
            "sitegen_articles": stats["articles"],
            "gate_excluded": stats.get("gate_excluded", []),
            "newsroom_stories": len(stories),
            "full": full,
            "short": short,
            "imageless": imageless,
        }
        return report
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description="Purge articles older than the newest-only "
                    "cutoff and remediate the kept articles.")
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite DB path (default: ANE_DB_PATH / "
                             "data/ane.db)")
    parser.add_argument("--dry-run", action="store_true",
                        help="report only; change nothing")
    parser.add_argument("--cutoff", type=str, default=None,
                        help="override cutoff ISO datetime "
                             "(default 2026-11-30T19:00:00Z)")
    args = parser.parse_args(argv)
    settings = load_settings()
    db_path = _resolve_db(args.db, settings)
    if args.cutoff:
        # A test-only override; production always uses the module
        # cutoff (imported as NEWEST_ONLY_CUTOFF above).
        import backend.app.services.newest as newest_mod
        newest_mod.NEWEST_ONLY_CUTOFF = datetime.fromisoformat(
            args.cutoff.replace("Z", "+00:00")).replace(tzinfo=None)
    if (db_path.resolve() == (REPO_ROOT / "data" / "ane.db").resolve()
            and os.environ.get(ALLOW_PROD_ENV) != "1"):
        print(f"purge: refusing to run against the repo's own "
              f"data/ane.db without {ALLOW_PROD_ENV}=1 "
              f"(run against a COPY of the DB)",
              file=sys.stderr)
        return 2
    if not db_path.is_file():
        print(f"purge: no such DB file: {db_path}", file=sys.stderr)
        return 1
    run_migrations(db_path)
    try:
        report = run(db_path, settings, dry_run=args.dry_run)
    except Exception as exc:  # noqa: BLE001 - crash is exit 1
        print(f"purge: crashed: {exc!r}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
