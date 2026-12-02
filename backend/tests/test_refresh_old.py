"""Refresh-old / unstick tests (2026-12-03).

``scripts/refresh_old.py`` is the #7 REFRESH-OLD / #27 UNSTICK-5-7
driver: it flags live pages older than 7 days for refresh and keeps
the shared record in ``data/refresh-log.json`` (a "stuck" entry type
covers #27). All tests are local: the script is loaded from the repo
path and its pure functions are exercised directly, plus the CLI
against temp copies — the real ``data/refresh-log.json`` is never
touched.

Titles are never an input or an output here: pages are identified
only by slug.
"""

import importlib.util
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = PROJECT_ROOT / "scripts" / "refresh_old.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("refresh_old", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _stories():
    # as_of 2026-12-03: >7 days means published before 2026-11-26.
    return [
        {"id": "old-page", "title": "Old Page", "section": "world",
         "published": "2026-11-25T19:00:01Z"},      # 8 days old -> flagged
        {"id": "boundary-page", "title": "Boundary Page", "section": "us",
         "published": "2026-11-26T12:00:00Z"},      # exactly 7 days -> not flagged
        {"id": "fresh-page", "title": "Fresh Page", "section": "ai",
         "published": "2026-12-02T20:03:05Z"},      # 1 day old -> not flagged
        {"id": "undated-page", "title": "Undated Page", "section": "tech",
         "published": None},                        # no date -> skipped
    ]


def _empty_log():
    return {"version": 1, "entries": [], "runs": []}


def test_flag_old_only_flags_pages_older_than_7_days():
    mod = _load_script()
    flagged = mod.flag_old(_stories(), date(2026, 12, 3))
    assert [item["slug"] for item in flagged] == ["old-page"]
    assert flagged[0]["age_days"] == 8
    assert flagged[0]["section"] == "world"


def test_flag_old_empty_when_nothing_is_old_enough():
    mod = _load_script()
    # Live corpus at first run: 2026-11-30 to 2026-12-02, all < 7 days.
    stories = [
        {"id": "a", "published": "2026-11-30T19:00:01Z"},
        {"id": "b", "published": "2026-12-02T20:03:05Z"},
    ]
    assert mod.flag_old(stories, date(2026, 12, 3)) == []


def test_log_flagged_is_idempotent():
    mod = _load_script()
    log = _empty_log()
    flagged = mod.flag_old(_stories(), date(2026, 12, 3))
    assert mod.log_flagged(log, flagged, date(2026, 12, 3)) == 1
    assert mod.log_flagged(log, flagged, date(2026, 12, 3)) == 0
    assert len(log["entries"]) == 1
    entry = log["entries"][0]
    assert entry["slug"] == "old-page"
    assert entry["type"] == "refresh"
    assert entry["reason"] == "older-than-7-days"
    assert entry["outcome"] == "pending"
    assert entry["date_completed"] is None


def test_stuck_lifecycle_add_due_recheck():
    mod = _load_script()
    log = _empty_log()
    entry = mod.add_stuck(log, "stuck-page",
                          "indexed-no-clicks-30d (GSC 2026-12-03)",
                          date(2026, 12, 3))
    assert entry["type"] == "stuck"
    assert entry["recheck_due"] == "2026-12-10"  # flagged + 7 days
    # Before day 5: not due.
    assert mod.stuck_due(log, date(2026, 12, 7)) == []
    # Day 5 (earliest re-check): due.
    due = mod.stuck_due(log, date(2026, 12, 8))
    assert [item["slug"] for item in due] == ["stuck-page"]
    assert due[0]["recheck_window"] == "2026-12-08 to 2026-12-10"
    # Record the re-check; no longer due.
    done = mod.record_recheck(log, "stuck-page", "improved",
                              "clicks resumed", date(2026, 12, 9))
    assert done["recheck_date"] == "2026-12-09"
    assert done["outcome"] == "improved"
    assert mod.stuck_due(log, date(2026, 12, 9)) == []


def test_add_stuck_rejects_duplicate_pending():
    mod = _load_script()
    log = _empty_log()
    mod.add_stuck(log, "stuck-page", "indexed-no-clicks-30d",
                  date(2026, 12, 3))
    with pytest.raises(ValueError):
        mod.add_stuck(log, "stuck-page", "indexed-no-clicks-30d",
                      date(2026, 12, 3))


def test_record_recheck_rejects_unknown_slug():
    mod = _load_script()
    with pytest.raises(ValueError):
        mod.record_recheck(_empty_log(), "no-such-page", "improved",
                           "clicks resumed", date(2026, 12, 9))


def test_cli_flag_against_real_newsroom_is_empty_today(tmp_path):
    """First-run behaviour on the real corpus: 0 flagged on 2026-12-03."""
    log_path = tmp_path / "refresh-log.json"
    log_path.write_text(json.dumps(_empty_log()), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(SCRIPT),
         "--as-of", "2026-12-03",
         "--newsroom", str(PROJECT_ROOT / "data" / "newsroom.json"),
         "--log", str(log_path),
         "flag", "--write-log"],
        capture_output=True, text=True, cwd=PROJECT_ROOT)
    assert result.returncode == 0, result.stderr
    assert "older_than_7d=0" in result.stdout
    log = json.loads(log_path.read_text(encoding="utf-8"))
    assert log["entries"] == []
    assert log["runs"][0]["pages_older_than_7_days"] == 0
