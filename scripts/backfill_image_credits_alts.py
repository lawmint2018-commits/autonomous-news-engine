#!/usr/bin/env python3
"""Backfill image credits and alt text for published articles
(#25 IMG-CREDIT, #56 IMG-ALT, owner order 2026-12-03).

What the script does:

* **Credits** — for each published article whose
  ``rewrite_image_credit`` is null, look for a credit in the
  image source records: the ``images`` table (Mode A featured
  images carry ``credits`` where the source supplied one).
  A Mode A credit found there is already surfaced by the
  newsroom from the Image row itself, so it is counted, not
  copied (``rewrite_image_credit`` is a Mode R field). Where
  no credit exists anywhere, the article keeps null — a credit
  is NEVER invented. Feed-kind images (the publisher's own
  photo, re-hosted under the Phase 26 owner order) carry no
  photographer record in the feed, the page, or the DB, so
  there is nothing to backfill for them: null is the honest
  value, and the footer claim "credited where a credit
  applies" is read against that. Free-source images (Commons /
  Openverse) already carry their credit from ingest — the
  script verifies that, it does not re-derive it.
* **Alt text** — for each published article whose metadata
  ``extra["image_alt"]`` is missing, look for a photo
  description in the retained source records. The Commons
  description / Openverse title that alt text is built from at
  ingest is NOT retained in the DB for already-published rows
  (only the credit string and the local path were stored), so
  no honest alt text can be recovered for existing images —
  the script reports that count and fills nothing rather than
  guessing what a photo shows. Alt text IS captured at ingest
  for new images (see ``rewrite_images.photo_alt_text``).
* **Report** — counts by kind and by outcome, so the
  coordinator can see exactly what was (and was not)
  backfilled and why.

Titles and bodies are NEVER touched. ``--apply`` writes only
``rewrite_image_credit`` and ``metadata.extra["image_alt"]``
(and only when a real source record supplies the value).
Dry-run (default) changes nothing.

Usage::

    python scripts/backfill_image_credits_alts.py --db /tmp/ane-copy.db --dry-run
    python scripts/backfill_image_credits_alts.py --db /tmp/ane-copy.db --apply

Safety: the script REFUSES to run against the repo's own
``data/ane.db`` unless the environment variable
``ANE_BACKFILL_ALLOW_PROD=1`` is set. Local runs must use a
COPY of the DB. Exit 0 when the run completes, 1 on a script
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
from backend.app.models import (  # noqa: E402
    Article,
    ArticleImage,
    ArticleMetadata,
    Image,
)

#: Set this in the workflow only. A local run against the repo's
#: own production DB is refused without it.
ALLOW_PROD_ENV = "ANE_BACKFILL_ALLOW_PROD"


def _resolve_db(db_arg: Path | None, settings) -> Path:
    """The DB to run against, resolved against the repo root."""
    db_path = db_arg or settings.db_path
    db_path = Path(db_path)
    if not db_path.is_absolute():
        db_path = (REPO_ROOT / db_path).resolve()
    return db_path


def _hero_credits(session, article: Article) -> str | None:
    """Credit on the article's Mode A hero image row, if any."""
    links = (session.query(ArticleImage)
             .filter(ArticleImage.article_id == article.id,
                     ArticleImage.role == "hero").all())
    for link in links:
        image = session.get(Image, link.image_id)
        if image is not None and (image.credits or "").strip():
            return image.credits
    return None


def run(db_path: Path, settings, *, dry_run: bool) -> dict:
    """Run the backfill. Returns the JSON report."""
    engine = get_engine(settings, db_path=db_path)
    report: dict = {"dry_run": dry_run, "db": str(db_path)}
    try:
        with get_session(engine) as session:
            published = (session.query(Article)
                         .filter(Article.processing_status == "published")
                         .order_by(Article.id.asc()).all())
            report["published_total"] = len(published)
            by_kind: dict[str, int] = {}
            credit_present = 0
            credit_filled = 0
            credit_no_record = 0
            credit_via_hero_row = 0
            alt_present = 0
            alt_filled = 0
            alt_no_record = 0
            filled_slugs: list[str] = []
            for article in published:
                kind = article.rewrite_image_kind or "mode_a"
                by_kind[kind] = by_kind.get(kind, 0) + 1
                # --- credit.
                if (article.rewrite_image_credit or "").strip():
                    credit_present += 1
                elif kind == "mode_a" and _hero_credits(session, article):
                    # The credit lives on the Mode A hero Image row
                    # and the newsroom already surfaces it from
                    # there — nothing to copy onto the article row
                    # (rewrite_image_credit is a Mode R field).
                    credit_via_hero_row += 1
                else:
                    # A Commons/Openverse credit is stored on the
                    # article at ingest; a feed image has no
                    # photographer record anywhere. Either way
                    # there is nothing to fill from.
                    credit_no_record += 1
                # --- alt text.
                metadata = (session.query(ArticleMetadata)
                            .filter(ArticleMetadata.article_id
                                    == article.id).first())
                extra = dict((metadata.extra or {})
                             if metadata is not None else {})
                if (extra.get("image_alt") or "").strip():
                    alt_present += 1
                else:
                    # The photo description / title that alt text
                    # is built from at ingest is not retained for
                    # already-published rows (only the credit and
                    # the local path were stored), and a feed
                    # image never had one — so no honest alt can
                    # be recovered here. Counted, never guessed.
                    alt_no_record += 1
            # Free-source check (#25): every Commons/Openverse
            # image must carry its credit from ingest.
            free_total = sum(by_kind.get(k, 0)
                             for k in ("commons", "openverse"))
            free_credited = sum(
                1 for a in published
                if a.rewrite_image_kind in ("commons", "openverse")
                and (a.rewrite_image_credit or "").strip())
            report["by_image_kind"] = by_kind
            report["credit_present"] = credit_present
            report["credit_present_via_hero_image_row"] = (
                credit_via_hero_row)
            report["credit_filled_from_image_rows"] = credit_filled
            report["credit_null_no_record"] = credit_no_record
            report["free_source_total"] = free_total
            report["free_source_credited"] = free_credited
            report["alt_present"] = alt_present
            report["alt_filled"] = alt_filled
            report["alt_null_no_record"] = alt_no_record
            report["filled_slugs"] = filled_slugs
            report["notes"] = [
                "Feed-kind images have no photographer record in "
                "the feed, the page, or the DB: their null credit "
                "is honest, not a gap to fill.",
                "Alt text cannot be backfilled for existing images: "
                "the Commons description / Openverse title it is "
                "built from at ingest was not retained in the DB. "
                "New images capture alt text at ingest.",
            ]
            if not dry_run:
                session.commit()
            return report
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description="Backfill image credits / alt text for "
                    "published articles from the image source "
                    "records where available (#25/#56). Nothing is "
                    "invented; titles and bodies are never touched.")
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite DB path (default: ANE_DB_PATH / "
                             "data/ane.db)")
    parser.add_argument("--dry-run", action="store_true",
                        help="report only; change nothing (default)")
    parser.add_argument("--apply", action="store_true",
                        help="write the backfilled values")
    args = parser.parse_args(argv)
    settings = load_settings()
    db_path = _resolve_db(args.db, settings)
    if (db_path.resolve() == (REPO_ROOT / "data" / "ane.db").resolve()
            and os.environ.get(ALLOW_PROD_ENV) != "1"):
        print(f"backfill_image_credits_alts: refusing to run against "
              f"the repo's own data/ane.db without {ALLOW_PROD_ENV}=1 "
              f"(run against a COPY of the DB)",
              file=sys.stderr)
        return 2
    if not db_path.is_file():
        print(f"backfill_image_credits_alts: no such DB file: {db_path}",
              file=sys.stderr)
        return 1
    run_migrations(db_path)
    try:
        report = run(db_path, settings, dry_run=not args.apply)
    except Exception as exc:  # noqa: BLE001 - crash is exit 1
        print(f"backfill_image_credits_alts: crashed: {exc!r}",
              file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
