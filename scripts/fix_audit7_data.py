#!/usr/bin/env python3
"""Audit-7 data repairs (2026-12-03): item 1 (Kim duplicate) + item 5
(the 4 AI-Search articles). Idempotent — re-running after a partial
run skips what is already done, so it can be re-applied to a fresh
remote DB after a rebase.

What it does:

1. **NIH endometriosis (id 1656, Mode A)** — inserts three ``## ``
   subhead markers into ``body_text`` at existing paragraph breaks
   (the Mode A ``_split_body`` fix turns them into subheads, which
   is what makes Q&A / FAQPage fire). Subheads are honest labels
   for the paragraphs that follow, from the article's own facts.
2. **Bipartisan victory (id 2681, Mode A)** — inserts five ``## ``
   subhead markers grouping the quote blocks (President and White
   House / Senate / House of Representatives / Governors / Unions
   and advocacy groups), at the first quote of each group.
3. **Ukraine seized-homes briefing (id 1346, Mode R)** — removes
   the duplicated tail from ``rewrite_text`` (paras 7-12 re-paste
   paras 1-6) and cleans the garbled para 6 (a repeated triplet
   of sentences, and a re-pasted lead glued to its end).
4. **NIH image (id 1656)** — replaces the wrong hero photo (ESO
   astronomy image, "Antarctic Air Visits Paranal") with a public
   domain NHGRI DNA double-helix photo, the article's actual
   subject (genomic regions in endometriosis). The new image is
   stored locally and linked as hero; the ESO hero link is
   removed. The NIH-logo image (600 px, below the HD bar) is
   left in place — it is not the feature.
5. **Kim duplicate (id 1286)** — deletes the ``-2`` copy (keep
   id 1313, plain slug), with explicit guards: 1286 must be the
   ``-2`` slug and 1313 the plain slug with the same title.
   The 301 (``-2`` -> plain) already lives in
   ``data/redirects.json``; deletion uses the established
   ``purge_duplicate.purge`` (cancels pending jobs, ORM delete,
   cascades apply).

MLB lockout (id 2832) is intentionally untouched: it already has
2 subheads + Q&A + real Key points and is a thin wire brief
(142 words) with no honest way to bulk it up from its body.

Titles are NEVER touched. No facts are invented: every subhead
and the replacement image come from the article's own subject.

Usage::

    python scripts/fix_audit7_data.py --db /tmp/ane-copy.db [--nih-image PATH]
    python scripts/fix_audit7_data.py --db data/ane.db --nih-image PATH
        # (requires ANE_FIX_AUDIT7_ALLOW_PROD=1)

``--nih-image`` is the local path of the NHGRI DNA photo
(downloaded from Wikimedia Commons). Omit it to skip the image
replacement (text edits + Kim removal still run).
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

from backend.app.models import Article, ArticleImage, Image  # noqa: E402
from backend.app.services.image_processor import process_image  # noqa: E402
from backend.app.services.image_store import store_image  # noqa: E402
from scripts.purge_duplicate import purge  # noqa: E402

#: The NHGRI DNA photo (Wikimedia Commons, public domain).
NIH_IMAGE_URL = (
    "https://upload.wikimedia.org/wikipedia/commons/1/13/"
    "DNA_Double_Helix_by_NHGRI.jpg")
NIH_IMAGE_CREDITS = (
    "National Human Genome Research Institute (NHGRI), public domain")


def _insert_subheads(body: str, markers: list[tuple[str, str]]) -> tuple[str, int]:
    """Insert ``## <subhead>`` lines before the paragraph whose text
    starts with ``anchor``. ``markers`` is a list of
    ``(anchor_prefix, subhead)`` in body order. A marker is skipped
    when its subhead is already present or its anchor is not found
    (reported, not fatal). Returns ``(new_body, inserted_count)``.
    """
    lines = body.splitlines()
    inserted = 0
    # Work from the end so earlier insertions do not shift later
    # anchor positions.
    for anchor, subhead in reversed(markers):
        marker = f"## {subhead}"
        if any(line.strip() == marker for line in lines):
            continue
        idx = None
        for i, line in enumerate(lines):
            if line.startswith(anchor):
                idx = i
                break
        if idx is None:
            print(f"  WARN: anchor not found, skipped: {anchor[:60]!r}")
            continue
        lines.insert(idx, marker)
        inserted += 1
    return "\n".join(lines), inserted


def _fix_nih(session) -> None:
    article = session.get(Article, 1656)
    if article is None:
        print("NIH 1656: not found, skipped")
        return
    markers = [
        ("In a large, international study analyzing data from over 1 million people",
         "A study of more than 1 million people"),
        ("In the new study, the research team conducted a meta-analysis",
         "What the study found"),
        ("About the Eunice Kennedy Shriver National Institute of Child Health",
         "About the institutes behind the study"),
    ]
    new_body, n = _insert_subheads(article.body_text or "", markers)
    if n:
        article.body_text = new_body
        session.commit()
    print(f"NIH 1656: inserted {n} subhead(s)")


def _fix_bipartisan(session) -> None:
    article = session.get(Article, 2681)
    if article is None:
        print("Bipartisan 2681: not found, skipped")
        return
    markers = [
        ("President Donald J. Trump:", "President and White House"),
        ("Senate Majority Whip John Barrasso:", "Senate"),
        ("Speaker Mike Johnson:", "House of Representatives"),
        ("Idaho Gov. Brad Little:", "Governors"),
        ("Teamsters General President Sean M. O\u2019Brien:",
         "Unions and advocacy groups"),
    ]
    new_body, n = _insert_subheads(article.body_text or "", markers)
    if n:
        article.body_text = new_body
        session.commit()
    print(f"Bipartisan 2681: inserted {n} subhead(s)")


def _fix_ukraine(session) -> None:
    article = session.get(Article, 1346)
    if article is None:
        print("Ukraine 1346: not found, skipped")
        return
    text = article.rewrite_text or ""
    paras = [p for p in text.split("\n\n") if p.strip()]
    removed_tail = False
    # The duplicated tail starts at the second homes subhead.
    dup_start = None
    for i, para in enumerate(paras):
        if para.strip() == "Homes transferred or declared ownerless":
            dup_start = i
            break
    if dup_start is not None:
        paras = paras[:dup_start]
        removed_tail = True
    # Clean the (now last) Merz paragraph: it contains a repeated
    # triplet of sentences and a re-pasted lead glued to its end.
    cleaned_para6 = False
    if paras:
        last = paras[-1]
        triplet = ("Germany's chancellor cautioned Ukraine not to "
                   "expand its attacks to Russian vessels. "
                   "The Estonian government has shut all border "
                   "crossings with Russia. "
                   "The war continues to reshape the region.")
        if last.count(triplet) >= 2:
            # Drop the second occurrence (it directly follows the
            # first), keeping one copy.
            first = last.find(triplet)
            second = last.find(triplet, first + len(triplet))
            last = last[:second] + last[second + len(triplet):]
            cleaned_para6 = True
        lead = "Russia is seizing homes belonging to displaced Ukrainians"
        cut = last.find(lead)
        if cut != -1:
            last = last[:cut].rstrip()
            # The sentence before the cut lost its trailing space
            # ("power.Russia is seizing...") — it ends with a period.
            cleaned_para6 = True
        paras[-1] = last
    new_text = "\n\n".join(paras)
    if new_text != text:
        article.rewrite_text = new_text
        session.commit()
    print(f"Ukraine 1346: removed duplicated tail={removed_tail}, "
          f"cleaned garbled para={cleaned_para6}")


def _fix_nih_image(session, image_path: Path | None) -> None:
    if image_path is None:
        print("NIH image: --nih-image not given, skipped")
        return
    article = session.get(Article, 1656)
    if article is None:
        print("NIH image: article 1656 not found, skipped")
        return
    raw = image_path.read_bytes()
    derivatives = process_image(raw)
    result = store_image(
        article,
        {"url": NIH_IMAGE_URL,
         "width": derivatives["original_width"],
         "height": derivatives["original_height"],
         "kind": "photo",
         "credits": NIH_IMAGE_CREDITS,
         "content_type": "image/jpeg",
         "file_size_bytes": derivatives["original_size_bytes"]},
        derivatives=derivatives, session=session, role="hero")
    if not result.get("stored"):
        print(f"NIH image: store_image did not store "
              f"(reason={result.get('reason')}) — NOT replaced")
        return
    # Remove the wrong ESO hero link (image 283, "Antarctic Air
    # Visits Paranal"); the new hero link was added by store_image.
    removed = 0
    for link in session.query(ArticleImage).filter(
            ArticleImage.article_id == 1656,
            ArticleImage.role == "hero").all():
        image = session.get(Image, link.image_id)
        if image is not None and "Antarctic_Air_Visits_Paranal" in (
                image.url or ""):
            session.delete(link)
            removed += 1
    session.commit()
    print(f"NIH image: stored {result.get('local_path')} "
          f"(image_id={result.get('image_id')}), "
          f"removed {removed} ESO hero link(s)")


def _fix_kim(session) -> None:
    keep = session.get(Article, 1313)
    remove = session.get(Article, 1286)
    if remove is None:
        print("Kim 1286: already gone, skipped")
        return
    if keep is None:
        print("Kim: keep id 1313 not found — REFUSING to remove 1286")
        return
    if not remove.slug.endswith("-2"):
        print(f"Kim: 1286 slug is {remove.slug!r}, not a -2 copy — "
              f"REFUSING")
        return
    if keep.slug != remove.slug[:-2]:
        print(f"Kim: 1313 slug {keep.slug!r} is not the plain form of "
              f"1286 slug {remove.slug!r} — REFUSING")
        return
    if (keep.title or "") != (remove.title or ""):
        print("Kim: titles differ — REFUSING")
        return
    result = purge(session, [remove])
    print(f"Kim: removed id 1286 ({result['deleted']} deleted, "
          f"{result['jobs_cancelled']} jobs cancelled); "
          f"keep id 1313 {keep.slug!r}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Audit-7 data repairs (item 1 Kim + item 5 articles).")
    parser.add_argument("--db", required=True,
                        help="SQLite DB path (a copy, or the repo DB "
                             "with ANE_FIX_AUDIT7_ALLOW_PROD=1).")
    parser.add_argument("--nih-image", default=None,
                        help="Local path of the NHGRI DNA photo.")
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.is_file():
        print(f"DB not found: {db_path}")
        return 2
    repo_db = (REPO_ROOT / "data" / "ane.db").resolve()
    if db_path.resolve() == repo_db and \
            os.environ.get("ANE_FIX_AUDIT7_ALLOW_PROD") != "1":
        print("Refusing to run against the repo's own data/ane.db "
              "without ANE_FIX_AUDIT7_ALLOW_PROD=1. Use a copy.")
        return 2

    engine = create_engine(f"sqlite:///{db_path}")
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        _fix_nih(session)
        _fix_bipartisan(session)
        _fix_ukraine(session)
        _fix_nih_image(
            session,
            Path(args.nih_image) if args.nih_image else None)
        _fix_kim(session)
    finally:
        session.close()
        engine.dispose()
    print("done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
