"""Freshness watch: opinions must not mask a news stall."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "freshness_watch", ROOT / "scripts" / "freshness_watch.py")
fw = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fw)


def test_newest_news_ignores_opinions():
    payload = {"stories": [
        {"author": "nadeem", "section": "opinion",
         "published": "2026-12-20T03:52:53Z", "title": "Opinion"},
        {"author": "usnews7-newsroom", "section": "world",
         "published": "2026-12-18T07:20:47Z", "title": "News"},
        {"author": "usnews7-newsroom", "section": "opinion",
         "published": "2026-12-19T00:00:00Z", "title": "Wire column"},
    ]}
    dt, story = fw.newest_news_story(payload)
    assert story["title"] == "News"
    assert dt.isoformat() == "2026-12-18T07:20:47+00:00"


def test_parse_ts_naive_is_utc():
    assert fw.parse_ts("2026-12-20 03:52:53").isoformat() == \
        "2026-12-20T03:52:53+00:00"
    assert fw.parse_ts("junk") is None
    assert fw.parse_ts("") is None


def test_no_news_story_returns_none():
    assert fw.newest_news_story({"stories": []}) is None
    assert fw.newest_news_story({}) is None
