#!/usr/bin/env python3
"""Owner-ordered data fixes, 2026-12-07.

Idempotently:
* deletes other outlets' branded editorials/recipe columns/reader
  callouts (published and unpublished, so none can publish later);
* merges the six-URL Nvidia-lawyer cluster into the longest
  post-testimony report and records 301s for the other five.

Dry-run by default. Use --apply to write the DB and redirects file.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from backend.app.config import load_settings  # noqa: E402
from backend.app.database import get_engine, get_session_factory  # noqa: E402
from backend.app.migrate import migrate as run_migrations  # noqa: E402
from backend.app.models import Article, ArticleMetadata, ProcessingJob  # noqa: E402
from backend.app.services.major import is_outlet_branded  # noqa: E402

NVIDIA_KEEPER_SLUG = (
    "lawmakers-say-top-nvidia-lawyer-contradicted-ceo-jensen-"
    "huang-in-candid")
NVIDIA_DUPLICATE_SLUGS = (
    "nvidias-top-lawyer-helped-shape-us-chip-policy-now-"
    "lawmakers-want-answers",
    "lawmaker-says-jensen-huang-admitted-nvidia-chips-were-"
    "diverted-to-china-us",
    "nvidia-ceo-back-on-us-capitol-hill-as-companys-top-"
    "lawyer-is-questioned",
    "us-lawmakers-say-nvidias-top-lawyer-absolutely-"
    "contradicted-huang-in-closed",
    "nvidias-top-lawyer-contradicted-ceo-huang-in-testimony-"
    "us-lawmakers-say",
)


def _categories(metadata) -> list:
    if metadata is None:
        return []
    return (metadata.extra or {}).get("categories") or []


def find_targets(session) -> dict:
    branded = []
    for article in session.query(Article).order_by(Article.id).all():
        metadata = session.query(ArticleMetadata).filter(
            ArticleMetadata.article_id == article.id).first()
        author = metadata.author if metadata is not None else None
        if is_outlet_branded(
                article.title or "", author=author,
                url=article.original_url or article.canonical_url,
                categories=_categories(metadata)):
            branded.append(article)
    duplicates = (session.query(Article)
                  .filter(Article.slug.in_(NVIDIA_DUPLICATE_SLUGS))
                  .order_by(Article.id).all())
    keeper = (session.query(Article)
              .filter(Article.slug == NVIDIA_KEEPER_SLUG).first())
    return {"branded": branded, "duplicates": duplicates,
            "keeper": keeper}


def _report(article) -> dict:
    return {"id": article.id, "slug": article.slug,
            "title": article.title,
            "status": article.processing_status,
            "url": f"/article/{article.slug}/"}


def _delete(session, articles) -> dict:
    ids = [a.id for a in articles]
    id_set = set(ids)
    cancelled = 0
    if id_set:
        pending = (session.query(ProcessingJob)
                   .filter(ProcessingJob.status.in_(
                       ("pending", "queued", "processing",
                        "retry_scheduled")))
                   .all())
        for job in pending:
            if (job.payload or {}).get("article_id") in id_set:
                job.status = "cancelled"
                cancelled += 1
        session.commit()
    deleted = 0
    for article_id in ids:
        article = session.get(Article, article_id)
        if article is not None:
            session.delete(article)
            deleted += 1
    session.commit()
    return {"deleted": deleted, "jobs_cancelled": cancelled}


def _update_redirects() -> int:
    path = REPO_ROOT / "data" / "redirects.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    rules = data.setdefault("redirects", [])
    existing = {rule.get("from") for rule in rules}
    added = 0
    for slug in NVIDIA_DUPLICATE_SLUGS:
        src = f"/article/{slug}/"
        if src in existing:
            continue
        rules.append({
            "from": src,
            "to": f"/article/{NVIDIA_KEEPER_SLUG}/",
            "status": 301,
            "note": ("Nvidia lawyer duplicate merge 2026-12-07: "
                     "six-URL cluster merged into the longest "
                     "post-testimony report."),
        })
        added += 1
    if added:
        path.write_text(json.dumps(data, indent=2) + "\n",
                        encoding="utf-8")
    return added


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=None)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    settings = load_settings()
    db_path = args.db or settings.db_path
    if not Path(db_path).is_absolute():
        db_path = (REPO_ROOT / db_path).resolve()
    run_migrations(db_path)
    session = get_session_factory(get_engine(settings, db_path=db_path))()
    try:
        targets = find_targets(session)
        keeper = targets["keeper"]
        report = {
            "apply": bool(args.apply),
            "branded": [_report(a) for a in targets["branded"]],
            "branded_published": sum(
                1 for a in targets["branded"]
                if a.processing_status == "published"),
            "nvidia_keeper": _report(keeper) if keeper else None,
            "nvidia_duplicates": [
                _report(a) for a in targets["duplicates"]],
        }
        if args.apply:
            if keeper is None:
                raise SystemExit("Nvidia keeper slug not found")
            # Delete duplicates first, then branded; sets are
            # disjoint in the audited corpus, but de-duplicate by id
            # defensively so a future overlap cannot double-delete.
            seen = set()
            to_delete = []
            for article in (targets["duplicates"]
                            + targets["branded"]):
                if article.id not in seen:
                    seen.add(article.id)
                    to_delete.append(article)
            report["delete_result"] = _delete(session, to_delete)
            report["redirects_added"] = _update_redirects()
        print(json.dumps(report, indent=2))
        return 0
    finally:
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())
