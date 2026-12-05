#!/usr/bin/env python3
"""Section re-filing (2026-12-05, Phase 8 round 3): manual section
overrides for 6 articles whose computed section is wrong, plus a
topics clear for one petrol-prices story.

The classifier files by content signals, and a single keyword
steers it wrong: "technology" in the Olivia summary files a
military-sexual-violence inquiry under tech; "DNA testing" in
the Bundy / Florida cold-case summaries files two US crime
stories under science; "ICE" + "hospital" files a San Antonio
shooting under health; a Fort Hood survivor interview lands
under business; a Minnesota House race lands under sports.
No rule change is warranted — each gets a manual
``section_override`` in ``article_metadata.extra`` (the Phase 38
mechanism), verified through the real classifier.

Idempotent — re-running skips rows that already carry the target
override, so it can be re-applied to a fresh remote DB after a
rebase.

What it does:
- 4382 (ICE officer shoots man, San Antonio): health -> us.
- 4260 (Fort Hood survivor barred from execution): business -> us.
- 2902 (Olivia, Australian military sexual-violence inquiry):
  tech -> world (Australian army base, inquiry led by former
  senator Natasha Stott Despoja).
- 1864 (Ted Bundy, DNA linking victims): science -> us.
- 2535 (Florida 44-year-old cold case): science -> us.
- 4077 (Democrats flip Minnesota House seat): sports -> politics.
  (The audit named it "Virginia"; the story is Minnesota.)
- 3319 (UK petrol prices fall by record 16p): topics_override []
  — the same "US-Israel conflict with Iran" mention that
  misfiled 3237; section business stays.

Titles, bodies and every other column are untouched. No facts
invented: the edit only changes which section/topic page lists
the story.

Usage:
    python scripts/fix_section_refiling.py --db data/ane.db
        # (requires ANE_FIX_SECTIONS_ALLOW_PROD=1)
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
from backend.app.services.classifier import (  # noqa: E402
    classify_section, classify_topics)

# article id -> the section_override to set.
SECTION_OVERRIDES = {
    4382: "us",
    4260: "us",
    2902: "world",
    1864: "us",
    2535: "us",
    4077: "politics",
}

# article id -> the topics_override list to set.
TOPICS_OVERRIDES = {
    3319: [],
}


def main() -> int:
    parser = argparse.ArgumentParser(description="Section re-filing.")
    parser.add_argument("--db", required=True,
                        help="SQLite DB path (a copy, or the repo DB "
                             "with ANE_FIX_SECTIONS_ALLOW_PROD=1).")
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.is_file():
        print(f"DB not found: {db_path}")
        return 2
    repo_db = (REPO_ROOT / "data" / "ane.db").resolve()
    if db_path.resolve() == repo_db and \
            os.environ.get("ANE_FIX_SECTIONS_ALLOW_PROD") != "1":
        print("Refusing to run against the repo's own data/ane.db "
              "without ANE_FIX_SECTIONS_ALLOW_PROD=1. Use a copy.")
        return 2

    engine = create_engine(f"sqlite:///{db_path}")
    Session = sessionmaker(bind=engine)
    session = Session()
    changed = 0
    for article_id, target in sorted(SECTION_OVERRIDES.items()):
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
        if extra.get("section_override") == target:
            print(f"{article_id}: section_override already {target!r}, "
                  f"skipped")
            continue
        extra["section_override"] = target
        meta.extra = extra
        session.commit()
        # Verify through the real classifier, using the stored text.
        art = {"title": article.title, "summary": article.summary,
               "body_text": article.body_text,
               "rewrite_text": article.rewrite_text,
               "section_override": target}
        got = classify_section(art)
        assert got == target, f"{article_id}: classifier gave {got}"
        print(f"{article_id}: section_override = {target!r} "
              f"(classifier now {got})")
        changed += 1
    for article_id, target in sorted(TOPICS_OVERRIDES.items()):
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
            print(f"{article_id}: topics_override already {target!r}, "
                  f"skipped")
            continue
        extra["topics_override"] = target
        meta.extra = extra
        session.commit()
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
