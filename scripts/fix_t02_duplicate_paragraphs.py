#!/usr/bin/env python3
"""T-02 data repair (2026-12-05): stored duplicate paragraphs in
``articles.rewrite_text`` — the rewrite body contains the article
twice (a second copy of every paragraph after the first run).

Idempotent — re-running skips rows that already have the target
paragraph count, so it can be re-applied to a fresh remote DB
after a rebase.

What it does (verified on a scratch DB copy; live DB never
written before approval):
- id 3311 (Trump/ICC): keep paragraphs 0-12, delete 13-23
  (second copy; paragraph 13 repeats the subhead "How the Rome
  Statute works"). Result: 13 paragraphs, 3 subheads, each once.
- id 2048 (flooded street): keep paragraphs 0-6, delete 7-12
  (second copy, verbatim; paragraph 7 repeats the subhead
  "A street shaped by rising water"). Result: 7 paragraphs,
  2 subheads, each once.

Only ``rewrite_text`` is touched. Title, slug, dek, summary and
every other column are untouched. No facts invented: the edit
deletes the duplicated second copy and keeps the article's own
first copy.

The five "needs a human read" rows (2126, 2127, 2718, 2856,
2883) repeat a subhead with DIFFERENT text underneath — they
are intentionally NOT touched.

Usage:
    python scripts/fix_t02_duplicate_paragraphs.py --db data/ane.db
        # (requires ANE_FIX_T02_ALLOW_PROD=1)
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

from backend.app.models import Article  # noqa: E402

# article id -> number of paragraphs to KEEP (the first copy).
KEEP = {3311: 13, 2048: 7}


def main() -> int:
    parser = argparse.ArgumentParser(description="T-02 stored-duplicate "
                                                 "paragraph repairs.")
    parser.add_argument("--db", required=True,
                        help="SQLite DB path (a copy, or the repo DB "
                             "with ANE_FIX_T02_ALLOW_PROD=1).")
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.is_file():
        print(f"DB not found: {db_path}")
        return 2
    repo_db = (REPO_ROOT / "data" / "ane.db").resolve()
    if db_path.resolve() == repo_db and \
            os.environ.get("ANE_FIX_T02_ALLOW_PROD") != "1":
        print("Refusing to run against the repo's own data/ane.db "
              "without ANE_FIX_T02_ALLOW_PROD=1. Use a copy.")
        return 2

    engine = create_engine(f"sqlite:///{db_path}")
    Session = sessionmaker(bind=engine)
    session = Session()
    changed = 0
    for article_id, keep in sorted(KEEP.items()):
        article = session.get(Article, article_id)
        if article is None:
            print(f"{article_id}: NOT FOUND, skipped")
            continue
        paras = (article.rewrite_text or "").split("\n\n")
        if len(paras) <= keep:
            print(f"{article_id}: already {len(paras)} paragraphs, skipped")
            continue
        first = paras[0]
        article.rewrite_text = "\n\n".join(paras[:keep])
        session.commit()
        after = article.rewrite_text.split("\n\n")
        assert len(after) == keep, f"{article_id}: got {len(after)} paras"
        assert after[0] == first, f"{article_id}: first paragraph changed!"
        print(f"{article_id}: {len(paras)} -> {keep} paragraphs")
        changed += 1
    session.close()
    print(f"done ({changed} changed)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
