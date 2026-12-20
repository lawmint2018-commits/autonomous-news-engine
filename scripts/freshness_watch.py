#!/usr/bin/env python3
"""Freshness watch for usnews7.com (owner recovery order 2026-12-20).

Fresh commercial news stalled from 2026-12-18 while the daily
opinions kept publishing, so the site looked alive while news was
dead. This watch checks the LIVE newsroom JSON and fails loudly
(exit 1, red Actions run) when the newest NON-opinion story is
older than the threshold — a stall surfaces the same day instead
of two days later.

Stdlib only. Usage::

    python scripts/freshness_watch.py [--max-age-hours 6]
                                      [--url https://usnews7.com/data/newsroom.json]
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from datetime import datetime, timezone

DEFAULT_URL = "https://usnews7.com/data/newsroom.json"


def parse_ts(value: str) -> datetime | None:
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def newest_news_story(payload: dict) -> tuple[datetime, dict] | None:
    """Newest story that is not a Nadeem opinion piece."""
    best: tuple[datetime, dict] | None = None
    for story in payload.get("stories") or []:
        if (story.get("author") or "") == "nadeem":
            continue
        if (story.get("section") or "") == "opinion":
            continue
        dt = parse_ts(story.get("published") or "")
        if dt is None:
            continue
        if best is None or dt > best[0]:
            best = (dt, story)
    return best


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--max-age-hours", type=float, default=6.0)
    args = parser.parse_args(argv)

    try:
        request = urllib.request.Request(
            args.url, headers={"User-Agent": "usnews7-freshness-watch"})
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception as exc:  # network/parse failure is a stall signal
        print(f"freshness_watch: ERROR fetching {args.url}: {exc}",
              file=sys.stderr)
        return 1

    found = newest_news_story(payload)
    if found is None:
        print("freshness_watch: ERROR: no non-opinion story with a "
              "parseable published time in live newsroom JSON",
              file=sys.stderr)
        return 1

    newest_dt, story = found
    age_hours = (datetime.now(timezone.utc) - newest_dt).total_seconds() / 3600
    print(f"freshness_watch: newest news story "
          f"{newest_dt.isoformat()} ({age_hours:.1f}h old, "
          f"limit {args.max_age_hours:g}h): {story.get('title', '')}")
    if age_hours > args.max_age_hours:
        print("::error title=USNews7 fresh news stalled::"
              f"Newest non-opinion story is {age_hours:.1f}h old "
              f"(limit {args.max_age_hours:g}h). Check the Collect "
              "workflow and data/ane.db size.")
        return 1
    print("freshness_watch: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
