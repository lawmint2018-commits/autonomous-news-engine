#!/usr/bin/env python3
"""Wrong-image fixes (2026-12-05, Phase 8 round 3): replace the
wrong lead photos the design audit named, with real photos that
were viewed and verified by hand (Openverse, commercial-use
licences), or reuse an already-verified correct photo.

Verified wrong (by credit + viewing the stored file):
- 4421 (F-16 crash, Strait of Hormuz): a DC-3 museum wreck
  ("DC-3 wreck at the Swedish Air Force Museum").
- 4458 (F-16 crash): an F/A-18 Hornet (twin-engine, twin-tail),
  not an F-16.
- 3805, 4286 (Democrats secure 260 House seats): a 2015 photo
  of Bobby Jindal (Republican ex-governor of Louisiana).
- 4092 (LA council / black representation): a 1954 Jensen car.
- 4101 (Lebanon protesters, 2026): a 2013 Democracy Monument
  photo — the monument is in Bangkok, not Lebanon.
- 4048 (Democrats / Nvidia roundup): a 2015 Scott Walker photo
  (Republican ex-governor of Wisconsin).
- 4186 (UK-EU youth travel scheme): "Bruntsfield Links in 2009"
  (a golf course in Edinburgh).
- 2356 (Sri Lanka tea country): a TV still with the CNN
  "QUEST'S WORLD OF WONDER" logo burned in.
- 2310 (Russia's shadow fleet): a BBC Verify branded graphic
  (BBC logo burned in).

Replacements (all viewed, all >= 1000 px wide, all
commercial-use licences; credits from the source record):
- 4421 -> F-16 on the tarmac at Prince Sultan Air Base (CC0,
  S.C. Air National Guard).
- 4458 -> reuses 4429's verified-correct F-16 in flight (the
  same aircraft type; a feed image, no credit).
- 3805, 4286, 4048 -> the US Capitol building (CC BY-SA 3.0,
  David Maiolo). 3805/4286 are the same event, so sharing is
  natural; 4048 is a Democrats/Congress roundup.
- 4092 -> Los Angeles City Hall, front view 2014 (CC BY-SA 2.0,
  Neon Tommy).
- 4101 -> a Beirut protest at night, Lebanese flags and candles
  (CC BY-SA 4.0, Nadim Kobeissi, Oct 2019).
- 4186 -> a young backpacker looking over Rome (CC0, Marsel
  Minga). The photo's own title is HTML garbage, so no alt text
  is stored (the code stores nothing rather than a guess).
- 2356 -> Sri Lanka tea plantations, Nuwara Eliya (CC BY 4.0,
  Vyacheslav Argenberg). No logo.
- 2310 -> the crude oil tanker Eagle S at Porvoo (CC BY-SA 4.0,
  Htm) — Eagle S is a documented shadow-fleet tanker.

NOT touched: 4249's tanker (a real tanker at sea, hazy but
correct), 4429's F-16 (correct), the current /science/ and
/topic/israel-vs-gaza/ leads (the audit's "blank beige/grey-sky"
description no longer matches what is live — the leads have
turned over to newer stories).

All 10 articles are Mode B with rewrite done (effective mode
R), so the deploy gate requires a stored image >= 1000 px —
clearing the image would drop the article from the site, which
is why every one gets a replacement, not a clear.

Idempotent: re-running skips articles already pointing at the
replacement file. The staged source files live in
storage/images/staging/; the stored files go to
storage/images/rewrite-<subject>-<hash>.jpg with a -thumb
sibling, the same convention as the rewrite worker.

Usage:
    python scripts/fix_wrong_images.py --db data/ane.db
        # (requires ANE_FIX_IMAGES_ALLOW_PROD=1)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from backend.app.models import Article, ArticleMetadata  # noqa: E402
from backend.app.services.rewrite_images import (  # noqa: E402
    _measure_and_store, _write_thumb, photo_alt_text)

STAGING = REPO_ROOT / "storage" / "images" / "staging"
IMAGES_DIR = REPO_ROOT / "storage" / "images"
PICKS = json.loads((STAGING / "picks.json").read_text())

# article id -> (staging file stem, subject stem, kind, credit key)
# credit key is the picks.json entry; None means reuse 4429's
# feed image (no credit).
REPLACEMENTS = {
    4421: ("f16-0", "f16", "openverse", "f16-0"),
    3805: ("capitol-2", "capitol", "openverse", "capitol-2"),
    4286: ("capitol-2", "capitol", "openverse", "capitol-2"),
    4048: ("capitol-2", "capitol", "openverse", "capitol-2"),
    4092: ("la-city-hall-0", "la-city-hall", "openverse",
           "la-city-hall-0"),
    4101: ("beirut-protest-1", "beirut-protest", "openverse",
           "beirut-protest-1"),
    4186: ("backpacker-0", "backpacker-rome", "openverse",
           "backpacker-0"),
    2356: ("sri-lanka-tea-1", "sri-lanka-tea", "openverse",
           "sri-lanka-tea-1"),
    2310: ("tanker2-0", "eagle-s-tanker", "openverse", "tanker2-0"),
}

# 4458 reuses 4429's verified-correct F-16 (feed image, no credit).
REUSE_4429 = {4458: 4429}

_TAG_RE = re.compile(r"<[^>]*>")


def _clean_credit(credit: str | None) -> str | None:
    """Strip HTML tags out of an attribution (the backpacker
    photo's title carries markup)."""
    if not credit:
        return None
    return _TAG_RE.sub("", credit).strip() or None


def _set_alt(session, article_id: int, alt: str | None) -> None:
    meta = session.query(ArticleMetadata).filter(
        ArticleMetadata.article_id == article_id).first()
    if meta is None:
        meta = ArticleMetadata(article_id=article_id, extra={})
        session.add(meta)
    extra = dict(meta.extra or {})
    if alt is None:
        extra.pop("image_alt", None)
    else:
        extra["image_alt"] = alt
    meta.extra = extra


def main() -> int:
    parser = argparse.ArgumentParser(description="Wrong-image fixes.")
    parser.add_argument("--db", required=True,
                        help="SQLite DB path (a copy, or the repo DB "
                             "with ANE_FIX_IMAGES_ALLOW_PROD=1).")
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.is_file():
        print(f"DB not found: {db_path}")
        return 2
    repo_db = (REPO_ROOT / "data" / "ane.db").resolve()
    if db_path.resolve() == repo_db and \
            os.environ.get("ANE_FIX_IMAGES_ALLOW_PROD") != "1":
        print("Refusing to run against the repo's own data/ane.db "
              "without ANE_FIX_IMAGES_ALLOW_PROD=1. Use a copy.")
        return 2

    engine = create_engine(f"sqlite:///{db_path}")
    Session = sessionmaker(bind=engine)
    session = Session()
    changed = 0
    stored: dict[str, str] = {}
    for article_id, (stage_key, subject, kind, pick_key) in sorted(
            REPLACEMENTS.items()):
        article = session.get(Article, article_id)
        if article is None:
            print(f"{article_id}: NOT FOUND, skipped")
            continue
        pick = PICKS[pick_key]
        src = STAGING / f"{stage_key}.jpg"
        data = src.read_bytes()
        stem = ("rewrite-" + subject + "-"
                + hashlib.sha256(
                    pick["source_url"].encode("utf-8")).hexdigest()[:16])
        rel_path = f"storage/images/{stem}.jpg"
        if article.rewrite_image_local_path == rel_path:
            print(f"{article_id}: already {rel_path}, skipped")
            continue
        if stem not in stored:
            result = _measure_and_store(data, IMAGES_DIR, stem,
                                        min_width=1000)
            assert result is not None, f"{stage_key}: unusable image"
            _write_thumb(IMAGES_DIR, stem)
            stored[stem] = rel_path
            print(f"{article_id}: stored {rel_path} "
                  f"({result.width}x{result.height})")
        credit = _clean_credit(pick["credit"])
        article.rewrite_image_kind = kind
        article.rewrite_image_local_path = rel_path
        article.rewrite_image_url = None
        article.rewrite_image_credit = credit
        # Alt text from the photo's own title — except the
        # backpacker photo, whose title is HTML garbage.
        alt = (None if pick_key == "backpacker-0"
               else photo_alt_text(pick["title"]))
        _set_alt(session, article_id, alt)
        session.commit()
        print(f"{article_id}: image -> {rel_path} | credit: "
              f"{(credit or '')[:60]} | alt: {alt}")
        changed += 1
    for article_id, source_id in sorted(REUSE_4429.items()):
        article = session.get(Article, article_id)
        source = session.get(Article, source_id)
        if article is None or source is None:
            print(f"{article_id}: NOT FOUND, skipped")
            continue
        if article.rewrite_image_local_path == \
                source.rewrite_image_local_path:
            print(f"{article_id}: already reuses {source_id}, skipped")
            continue
        article.rewrite_image_kind = source.rewrite_image_kind
        article.rewrite_image_local_path = \
            source.rewrite_image_local_path
        article.rewrite_image_url = None
        article.rewrite_image_credit = source.rewrite_image_credit
        _set_alt(session, article_id, None)
        session.commit()
        print(f"{article_id}: image -> reuse {source_id}'s "
              f"{source.rewrite_image_local_path}")
        changed += 1
    session.close()
    print(f"done ({changed} changed)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
