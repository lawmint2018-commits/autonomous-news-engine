#!/usr/bin/env python3
"""QA-03 data repairs (2026-12-03): stored junk text that ships
live in article bodies, summaries and meta descriptions.
Idempotent — re-running after a partial run skips what is already
clean, so it can be re-applied to a fresh remote DB after a
rebase.

What it does (exact junk spans, found by read-only sweep of the
live DB on 2026-12-03; nothing else is touched):

1. **Fed rule (id 2537, Mode A, published)** — ``body_text``
   opens with a 639-char federalreserve.gov site-chrome prefix
   (the ``.gov`` banner + nav chrome, through
   ``"Search Submit Button Submit 2. News & Events "``) and ends
   with a Fed footer suffix (from ``"For media inquiries, please
   email media@frb.gov ..."`` to the end). Both are stripped;
   the stored ``seo_description`` (on the ``ArticleMetadata``
   row) starts with the same banner, so it is set to NULL and
   the build derives the meta description from the cleaned body
   (``_seo_description`` falls back to body sentences when the
   stored value is NULL).
2. **Flood article (id 2048, Mode B -> R, published)** —
   ``rewrite_text`` contains one literal ``"\\U0005ffff\\n<style>"``
   (a stray U+5FFFF char + an unclosed style tag) between two
   real sentences. The exact 9-char span is removed; the live
   page already renders clean (the renderer strips the tag),
   but the stored text must not carry it.
3. **Newsletter-prompt junk in ``summary`` (ids 1477, 2076,
   2271, 2842, 2913)** — Guardian live-blog / newsletter
   sign-up prompts that leaked into the stored summary and
   (via the publisher) into ``seo_description``, so they ship
   in the live meta description:
   - 1477: prefix ``"This live blog is now closed. Sign up for
     the Breaking News US email "`` stripped.
   - 2076: mid-text ``" Sign up for the Breaking News US email
     Hello and welcome to the US politics live blog. "`` removed.
   - 2271: everything from ``" Plus, this month's regional
     spotlight"`` to the end cut (the Cotton Capital sign-up
     prompt follows it).
   - 2842: everything from ``" • Don't get the Close Up
     delivered to your inbox? Sign up…"`` to the end cut.
   - 2913: everything from ``" • Don't get The Long Wave
     delivered to your inbox? Sign up…"`` to the end cut.
   In each case the stored ``seo_description`` is set to NULL
   (same derivation as #1).

Titles are NEVER touched. No facts are invented: every edit
deletes a junk span and keeps the article's own remaining text.
The 10+ other ``.gov``-banner rows found by the sweep (USGS,
DOL, Army, FTC, Pentagon) are ``rejected`` / ``extracted``,
not published — they are intentionally untouched.

Usage::

    python scripts/fix_qa03_junk_data.py --db /tmp/ane-copy.db
    python scripts/fix_qa03_junk_data.py --db data/ane.db
        # (requires ANE_FIX_QA03_ALLOW_PROD=1)

The site team runs it against the production DB, then the next
build + deploy ships the cleaned text. Verify live afterwards
with ``python3 scripts/live_regression_check.py`` (the Fed pin
asserts the banner is gone from the live page).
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

#: Fed .gov-banner prefix ends at this anchor (inclusive).
FED_PREFIX_ANCHOR = "Search Submit Button Submit 2. News & Events "
#: Fed footer suffix starts at this anchor (to end of body).
FED_SUFFIX_ANCHOR = (
    "For media inquiries, please email media@frb.gov or call "
    "(202) 452-2955. Last Update: December 01, 2026 Board of "
    "Governors of the Federal Reserve System 20th Street and "
    "Constitution Avenue N.W., Washington, DC 20551")
#: Stray characters in id 2048's rewrite_text.
STRAY_2048 = "\U0005ffff\n<style>"

#: (article id, kind, anchor) — kind "prefix" strips the anchor
#: and everything before it; "span" removes the anchor itself;
#: "tail" cuts from the anchor to the end.
SUMMARY_FIXES = [
    (1477, "prefix",
     "This live blog is now closed. Sign up for the Breaking "
     "News US email "),
    (2076, "span",
     " Sign up for the Breaking News US email Hello and welcome "
     "to the US politics live blog. "),
    (2271, "tail",
     " Plus, this month\u2019s regional spotlight"),
    (2842, "tail",
     # Anchor stops at "Sign" — the live row ends "Sign up…"
     # while an older snapshot ends "Sign…"; the tail is junk
     # either way, so cut from the newsletter prompt onward.
     " \u2022 Don\u2019t get the Close Up delivered to your inbox? "
     "Sign"),
    (2913, "tail",
     # Same "Sign" vs "Sign up…" truncation variant as 2842.
     " \u2022 Don\u2019t get The Long Wave delivered to your inbox? "
     "Sign"),
]


def _clear_seo(session, article_id: int) -> bool:
    """Set the stored seo_description to NULL (build derives
    from the body). Returns True when a value was cleared."""
    meta = session.query(ArticleMetadata).filter(
        ArticleMetadata.article_id == article_id).first()
    if meta is None:
        print(f"  id {article_id}: no metadata row, seo untouched")
        return False
    if meta.seo_description is None:
        return False
    meta.seo_description = None
    return True


def _fix_fed(session) -> None:
    article = session.get(Article, 2537)
    if article is None:
        print("Fed 2537: not found, skipped")
        return
    body = article.body_text or ""
    changed = False
    if FED_PREFIX_ANCHOR in body:
        body = body.split(FED_PREFIX_ANCHOR, 1)[1]
        changed = True
        print("  Fed 2537: stripped .gov-banner + site-chrome prefix")
    else:
        print("  Fed 2537: prefix already gone")
    if FED_SUFFIX_ANCHOR in body:
        body = body.split(FED_SUFFIX_ANCHOR, 1)[0].rstrip()
        changed = True
        print("  Fed 2537: stripped Fed footer suffix")
    else:
        print("  Fed 2537: footer suffix already gone")
    if changed:
        article.body_text = body
    if _clear_seo(session, 2537):
        print("  Fed 2537: cleared stored seo_description (NULL)")
        changed = True
    if changed:
        session.commit()
    print(f"Fed 2537: {'cleaned' if changed else 'already clean'}")


def _fix_2048(session) -> None:
    article = session.get(Article, 2048)
    if article is None:
        print("Flood 2048: not found, skipped")
        return
    text = article.rewrite_text or ""
    if STRAY_2048 not in text:
        print("Flood 2048: stray span already gone")
        return
    article.rewrite_text = text.replace(STRAY_2048, "", 1)
    session.commit()
    print("Flood 2048: removed stray U+5FFFF + <style> span")


def _fix_summary(session, article_id: int, kind: str,
                 anchor: str) -> None:
    article = session.get(Article, article_id)
    if article is None:
        print(f"Summary {article_id}: not found, skipped")
        return
    summary = article.summary or ""
    changed = False
    if kind == "prefix":
        if summary.startswith(anchor):
            article.summary = summary[len(anchor):]
            changed = True
    elif kind == "span":
        if anchor in summary:
            # Replace with one space, not "" — the span sits
            # between two sentences ("...today <junk> Nvidia's...")
            # and deleting it outright would glue them
            # ("todayNvidia's").
            article.summary = summary.replace(anchor, " ", 1)
            changed = True
    elif kind == "tail":
        if anchor in summary:
            article.summary = summary.split(anchor, 1)[0].rstrip()
            changed = True
    if changed:
        print(f"  Summary {article_id}: stripped {kind} junk")
    else:
        print(f"  Summary {article_id}: junk already gone")
    if _clear_seo(session, article_id):
        print(f"  Summary {article_id}: cleared seo_description")
        changed = True
    if changed:
        session.commit()
    print(f"Summary {article_id}: {'cleaned' if changed else 'already clean'}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="QA-03 stored-junk data repairs.")
    parser.add_argument("--db", required=True,
                        help="SQLite DB path (a copy, or the repo DB "
                             "with ANE_FIX_QA03_ALLOW_PROD=1).")
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.is_file():
        print(f"DB not found: {db_path}")
        return 2
    repo_db = (REPO_ROOT / "data" / "ane.db").resolve()
    if db_path.resolve() == repo_db and \
            os.environ.get("ANE_FIX_QA03_ALLOW_PROD") != "1":
        print("Refusing to run against the repo's own data/ane.db "
              "without ANE_FIX_QA03_ALLOW_PROD=1. Use a copy.")
        return 2

    engine = create_engine(f"sqlite:///{db_path}")
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        _fix_fed(session)
        _fix_2048(session)
        for article_id, kind, anchor in SUMMARY_FIXES:
            _fix_summary(session, article_id, kind, anchor)
    finally:
        session.close()
        engine.dispose()
    print("done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
