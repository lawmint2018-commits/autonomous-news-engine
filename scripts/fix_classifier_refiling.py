#!/usr/bin/env python3
"""Classifier re-filing (2026-12-05, Phase 8 round 3): manual topic
overrides for 9 articles whose computed topics are wrong.

The classifier files topics by regex (both sides of a conflict
must be named in the headline/body). These 9 are misfiled and no
rule change is warranted, so each gets a manual
``topics_override`` in ``article_metadata.extra`` — the same
mechanism as ``section_override`` (Phase 38). An override
replaces the computed list outright; an empty list clears all
topics. The sitegen build carries it into the article dict and
``classify_topics`` honours it before any signal.

Idempotent — re-running skips rows that already carry the target
override, so it can be re-applied to a fresh remote DB after a
rebase.

What it does:
- 3237 (petrol prices): [] — the "US-Israel conflict with Iran"
  mention files it under iran-us + iran-israel; it is not a war
  story.
- 3213 (Melania Trump / Blair House): [] — a "Ukraine" mention
  files it under ukraine-russia; it is not a war story.
- 3223, 2745 (Sudan famine / ruins): ["sudan-rsf"] — Sudan
  stories the regex misses (no RSF side named).
- 3188, 3142, 3103, 2096, 1167 (Syria stories): ["syria-rebels"]
  — Syria stories the regex misses (no rebel side named).

Titles, bodies and every other column are untouched. No facts
invented: the edit only changes which topic page lists the story.

Usage:
    python scripts/fix_classifier_refiling.py --db data/ane.db
        # (requires ANE_FIX_TOPICS_ALLOW_PROD=1)
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from backend.app.models import Article, ArticleMetadata  # noqa: E402
from backend.app.services.classifier import classify_topics  # noqa: E402

# article id -> the topics_override list to set.
OVERRIDES = {
    3237: [],
    3213: [],
    3223: ["sudan-rsf"],
    2745: ["sudan-rsf"],
    3188: ["syria-rebels"],
    3142: ["syria-rebels"],
    3103: ["syria-rebels"],
    2096: ["syria-rebels"],
    1167: ["syria-rebels"],
}


def main() -> int:
    parser = argparse.ArgumentParser(description="Classifier topic "
                                                 "re-filing.")
    parser.add_argument("--db", required=True,
                        help="SQLite DB path (a copy, or the repo DB "
                             "with ANE_FIX_TOPICS_ALLOW_PROD=1).")
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.is_file():
        print(f"DB not found: {db_path}")
        return 2
    repo_db = (REPO_ROOT / "data" / "ane.db").resolve()
    if db_path.resolve() == repo_db and \
            os.environ.get("ANE_FIX_TOPICS_ALLOW_PROD") != "1":
        print("Refusing to run against the repo's own data/ane.db "
              "without ANE_FIX_TOPICS_ALLOW_PROD=1. Use a copy.")
        return 2

    engine = create_engine(f"sqlite:///{db_path}")
    Session = sessionmaker(bind=engine)
    session = Session()
    changed = 0
    for article_id, target in sorted(OVERRIDES.items()):
        article = session.get(Article, article_id)
        if article is None:
            print(f"{article_id}: NOT FOUND, skipped")
            continue
        meta = session.query(ArticleMetadata).filter(
            ArticleMetadata.article_id == article_id).first()
        if meta is None:
            meta = ArticleMetadata(article_id=article_id, extra={})
            session.add(meta)
        extra = dict(meta.extra or {})
        if extra.get("topics_override") == target:
            print(f"{article_id}: override already {target!r}, skipped")
            continue
        extra["topics_override"] = target
        meta.extra = extra
        session.commit()
        # Verify through the real classifier, using the stored text.
        art = {"title": article.title, "summary": article.summary,
               "body_text": article.body_text,
               "rewrite_text": article.rewrite_text,
               "topics_override": target}
        got = classify_topics(art)
        assert got == target, f"{article_id}: classifier gave {got}"
        print(f"{article_id}: topics_override = {target!r} "
              f"(classifier now {got})")
        changed += 1
    session.close()
    print(f"done ({changed} changed)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
