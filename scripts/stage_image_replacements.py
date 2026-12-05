#!/usr/bin/env python3
"""Stage replacement-photo candidates for the round-3 wrong-image
fixes (Phase 8, 2026-12-05).

For each wrong-image article, search Openverse (commercial-use
real photos) with a targeted query and download the top
candidates into storage/images/staging/ so a human can view and
pick the correct one. Nothing is written to the DB — this only
stages files. The picker then stores the chosen photo via the
rewrite-image store and updates the article's image fields.

Queries are chosen to match the STORY, not the wrong photo:
- F-16 crash (4421, 4458): a real F-16 in flight.
- Democrats 260 House seats (3805, 4286): the US Capitol.
- LA council (4092): Los Angeles City Hall.
- Lebanon protesters (4101): a Beirut protest.
- Sri Lanka tea country (2356): a Sri Lanka tea plantation.
- UK-EU youth travel (4186): young travellers.
- Shadow fleet (2310): an oil tanker at sea.

Usage:
    python scripts/stage_image_replacements.py
"""
from __future__ import annotations

import sys
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from backend.app.services import openverse_images  # noqa: E402

STAGING = REPO_ROOT / "storage" / "images" / "staging"

QUERIES = {
    "f16": "F-16 Fighting Falcon fighter jet",
    "capitol": "United States Capitol building",
    "la-city-hall": "Los Angeles City Hall",
    "beirut-protest": "Beirut protest Lebanon",
    "sri-lanka-tea": "Sri Lanka tea plantation",
    "youth-travel": "young travellers backpackers travel",
    "oil-tanker": "oil tanker ship sea",
}


def main() -> int:
    STAGING.mkdir(parents=True, exist_ok=True)
    for key, query in QUERIES.items():
        photos = openverse_images.search_openverse(
            query, limit=3, min_width=1000)
        print(f"--- {key}: {query} ({len(photos)} candidates) ---")
        for i, p in enumerate(photos):
            ext = ".jpg"
            dest = STAGING / f"{key}-{i}{ext}"
            try:
                req = urllib.request.Request(
                    p.image_url,
                    headers={"User-Agent": "USNews7-image-fix/1.0"})
                with urllib.request.urlopen(req, timeout=30) as resp:
                    data = resp.read()
                dest.write_bytes(data)
                print(f"  {i}: {p.width}x{p.height} | {p.title[:60]} | "
                      f"{p.licence} | {dest.name} ({len(data)} bytes)")
                print(f"      credit: {(p.credit or '')[:100]}")
            except Exception as exc:  # noqa: BLE001
                print(f"  {i}: DOWNLOAD FAILED: {exc!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
