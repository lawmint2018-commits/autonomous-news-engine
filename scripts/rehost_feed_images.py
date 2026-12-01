#!/usr/bin/env python3
"""One-time repair: re-host hotlinked Mode R feed images on the
site's own server (owner order 2026-12-01, Phase 26).

The owner reports most article images on the site are broken.
Diagnosis (2026-12-01): 67 of 76 live images are hotlinked
straight from four publisher CDNs (Guardian 30, BBC 16, CNN 12,
Al Jazeera 9). The URLs return HTTP 200 from the VM, but on the
owner's phone in Pakistan those cross-origin fetches are
slow/failing, so the browser shows most images broken. BBC
images are 240 px thumbnails, Guardian 700x560 — far below the
site's HD bar.

The fix: download each feed image and store it under
``storage/images/`` (BBC upgraded to 1024 px, CNN to 1200 px,
Guardian stays at its signed 700 px, Al Jazeera already large),
then point the article at the stored file and clear the remote
URL. After this repair no hotlink ships, ever again (the
rewrite-image chain stores the feed fallback, and both gates
refuse a remote-only Mode R image).

Re-hosting a Mode R feed fallback is an explicit, documented
exception to image_store's "measure-only for commercial
publishers" gate, by owner order — the gate itself is unchanged
for everything else.

What the script does (in order):

1. **Select** — Mode B articles whose rewrite is done
   (effective Mode R) with ``rewrite_image_url`` set and no
   ``rewrite_image_local_path``. Published ones are the 67 live
   hotlinks; extracted ones are repaired too, so they do not hit
   the gate as remote-only when they publish.
2. **Re-host** — download + store via
   :func:`backend.app.services.rewrite_images.store_feed_image`,
   set ``rewrite_image_local_path``, clear
   ``rewrite_image_url``. Width buckets are reported (37
   >= 1000 px, 30 at 700 px Guardian, expected).
3. **Failures** — an article whose feed image cannot be
   downloaded is set back to ``extracted`` with
   ``rewrite_status = "image_pending"`` (its rewrite text is
   kept) and REPORTED by title. It stays off the site until a
   real photo is found, instead of showing a hotlink. The
   fresh step retries it next cycle (it selects extracted
   image_pending articles).
4. **Rebuild** — regenerate ``data/newsroom.json`` (and
   ``dist/``) from the repaired DB and report the verification
   (story count, hotlinked image count — must be 0 — gate
   offenders).

Idempotency: re-running the script after a partial run repairs
only what is left (already-repaired articles no longer match
the selector).

Usage::

    python scripts/rehost_feed_images.py --db data/ane.db --dry-run
    python scripts/rehost_feed_images.py --db data/ane.db

Safety: the script REFUSES to run against the repo's own
``data/ane.db`` unless the environment variable
``ANE_REHOST_ALLOW_PROD=1`` is set. Local runs must use a COPY
of the DB. Exit 0 when the run completes, 1 on a script crash,
2 when the production guard refuses.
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
from backend.app.models import Article  # noqa: E402
from backend.app.services.rewrite_images import store_feed_image  # noqa: E402
from backend.app.sitegen.build import build_site  # noqa: E402

#: Set this in the workflow only. A local run against the repo's
#: own production DB is refused without it.
ALLOW_PROD_ENV = "ANE_REHOST_ALLOW_PROD"

#: Publisher-CDN hosts whose URLs are hotlinks (never shipped).
HOTLINK_HOSTS = ("i.guim.co.uk", "ichef.bbci.co.uk", "media.cnn.com",
                 "www.aljazeera.com")


def _resolve_db(db_arg: Path | None, settings) -> Path:
    """The DB to run against, resolved against the repo root."""
    db_path = db_arg or settings.db_path
    db_path = Path(db_path)
    if not db_path.is_absolute():
        db_path = (REPO_ROOT / db_path).resolve()
    return db_path


def select_hotlinked(session) -> list[Article]:
    """Mode B articles whose rewrite is done (effective Mode R)
    with a remote feed image and no stored file. Published ones
    are the live hotlinks; extracted ones are repaired too so
    they do not hit the gate as remote-only when they publish."""
    return (session.query(Article)
            .filter(Article.content_mode == "B",
                    Article.rewrite_status == "done",
                    Article.rewrite_image_url.isnot(None),
                    Article.rewrite_image_local_path.is_(None))
            .order_by(Article.id)
            .all())


def rehost(session, settings, articles: list[Article]) -> dict:
    """Download + store each article's feed image. Returns the
    repair report (repaired with width buckets, failed by title)."""
    repaired: list[dict] = []
    failed: list[str] = []
    widths: Counter = Counter()
    for article in articles:
        url = article.rewrite_image_url
        stored = store_feed_image(url, Path(settings.images_dir))
        if stored is not None:
            article.rewrite_image_kind = "feed"
            article.rewrite_image_local_path = stored.local_path
            article.rewrite_image_url = None
            article.rewrite_image_credit = None
            session.commit()
            widths[stored.width] += 1
            repaired.append({
                "title": article.title or article.slug,
                "width": stored.width,
                "height": stored.height,
                "local_path": stored.local_path,
            })
        else:
            # No image could be downloaded: off the site until a
            # real photo is found (never fall back to a hotlink).
            # Unpublish so the fresh step retries the image chain
            # next cycle (it selects extracted image_pending).
            article.processing_status = "extracted"
            article.rewrite_status = "image_pending"
            article.rewrite_image_url = None
            session.commit()
            failed.append(article.title or article.slug)
    return {
        "repaired": len(repaired),
        "repaired_details": repaired,
        "width_buckets": dict(sorted(widths.items())),
        "failed": failed,
    }


def count_hotlinks(newsroom: dict) -> list[str]:
    """Titles whose shipped image is still a publisher-CDN
    hotlink. Must be empty after the repair."""
    hotlinked: list[str] = []
    for story in newsroom.get("stories") or []:
        image = story.get("image") or ""
        if any(host in image for host in HOTLINK_HOSTS):
            hotlinked.append(story.get("title") or story.get("id"))
    return hotlinked


def run(db_path: Path, settings, *, dry_run: bool) -> dict:
    """Run the repair. Returns the JSON report."""
    engine = get_engine(settings, db_path=db_path)
    report: dict = {
        "dry_run": dry_run,
        "db": str(db_path),
    }
    try:
        with get_session(engine) as session:
            articles = select_hotlinked(session)
            report["hotlinked_total"] = len(articles)
            report["hotlinked_by_status"] = dict(
                Counter(a.processing_status for a in articles))
            report["hotlinked_titles"] = [
                a.title or a.slug for a in articles]
            if dry_run:
                report["action"] = "dry-run only, nothing changed"
                return report
            report.update(rehost(session, settings, articles))
        engine.dispose()
        # Rebuild the site from the repaired DB (writes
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
        report["site"] = {
            "sitegen_articles": stats["articles"],
            "gate_excluded": stats.get("gate_excluded", []),
            "newsroom_stories": len(stories),
            "hotlinked_remaining": count_hotlinks(newsroom),
        }
        return report
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description="Re-host hotlinked Mode R feed images on the "
                    "site's own server (Phase 26).")
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite DB path (default: ANE_DB_PATH / "
                             "data/ane.db)")
    parser.add_argument("--dry-run", action="store_true",
                        help="report only; change nothing")
    args = parser.parse_args(argv)
    settings = load_settings()
    db_path = _resolve_db(args.db, settings)
    if (db_path.resolve() == (REPO_ROOT / "data" / "ane.db").resolve()
            and os.environ.get(ALLOW_PROD_ENV) != "1"):
        print(f"rehost: refusing to run against the repo's own "
              f"data/ane.db without {ALLOW_PROD_ENV}=1 "
              f"(run against a COPY of the DB)",
              file=sys.stderr)
        return 2
    if not db_path.is_file():
        print(f"rehost: no such DB file: {db_path}", file=sys.stderr)
        return 1
    run_migrations(db_path)
    try:
        report = run(db_path, settings, dry_run=args.dry_run)
    except Exception as exc:  # noqa: BLE001 - crash is exit 1
        print(f"rehost: crashed: {exc!r}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
