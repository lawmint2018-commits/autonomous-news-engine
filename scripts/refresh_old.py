#!/usr/bin/env python3
"""Refresh-old / unstick driver for usnews7.com.

Strategies covered:
- #7 REFRESH-OLD — flag live pages older than 7 days for refresh and
  keep the refresh record in ``data/refresh-log.json``.
- #27 UNSTICK-5-7 — keep the stuck-page record in the SAME log file
  (entry type ``"stuck"``) and surface re-checks that fall due 5-7
  days after a paragraph was added.

The log is the record of truth. This script never edits article
titles, bodies, or any live page — it only reads ``data/newsroom.json``
(the live corpus; every story in it is in the sitemap, i.e. the
indexed set) and reads/writes ``data/refresh-log.json``.

Commands::

    python scripts/refresh_old.py flag [--as-of YYYY-MM-DD] [--write-log]
        List live pages older than 7 days. With --write-log, append a
        "refresh" entry per flagged slug (skips slugs already logged
        and still pending).

    python scripts/refresh_old.py stuck-due [--as-of YYYY-MM-DD]
        List stuck entries whose 5-7 day re-check is due (flagged
        date + 5..7 days) and whose outcome is still pending.

    python scripts/refresh_old.py add-stuck --slug SLUG --reason TEXT [--as-of YYYY-MM-DD]
        Add a "stuck" entry from the SEM-supplied Search Console list
        (indexed, no clicks, >30 days). recheck_due = flagged + 7 days;
        earliest re-check is flagged + 5 days.

    python scripts/refresh_old.py record-recheck --slug SLUG --outcome improved --note "clicks resumed" [--as-of YYYY-MM-DD]
        Record the day 5-7 re-check for a stuck entry: sets
        recheck_date, recheck_outcome (the note), date_completed and
        outcome (one of: improved | no-change | dropped | merged).

Exit 0 on success (including an empty flagged list — an empty list is
a correct result when no page is old enough). Exit 2 on bad arguments,
1 on a file error.

Safety: --log / add-stuck / record-recheck write ONLY
``data/refresh-log.json``. They never touch data/ane.db, newsroom.json,
or any deployed output.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_NEWSROOM = REPO_ROOT / "data" / "newsroom.json"
DEFAULT_LOG = REPO_ROOT / "data" / "refresh-log.json"

REFRESH_AGE_DAYS = 7
RECHECK_EARLIEST_DAYS = 5
RECHECK_DUE_DAYS = 7


def parse_date(value: str) -> date:
    """Parse a YYYY-MM-DD date (or an ISO datetime — date part only)."""
    return datetime.fromisoformat(value.replace("Z", "+00:00")).date() \
        if "T" in value else date.fromisoformat(value)


def today_utc() -> date:
    return datetime.now(timezone.utc).date()


def load_newsroom(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return data["stories"] if isinstance(data, dict) else data


def flag_old(stories: list[dict], as_of: date,
             age_days: int = REFRESH_AGE_DAYS) -> list[dict]:
    """Live pages published more than ``age_days`` before ``as_of``.

    Returns one dict per flagged page, newest-first by published date.
    A page is identified by its slug — the ``id`` in newsroom.json,
    i.e. the part after ``/article/`` in its URL. Titles are never used
    as identifiers and are never modified.
    """
    flagged = []
    for story in stories:
        published_raw = story.get("published")
        if not published_raw:
            continue
        published = parse_date(published_raw)
        age = (as_of - published).days
        if age > age_days:
            flagged.append({
                "slug": story.get("id"),
                "title": story.get("title"),
                "section": story.get("section"),
                "published": published_raw,
                "age_days": age,
            })
    flagged.sort(key=lambda item: item["published"], reverse=True)
    return flagged


def load_log(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def save_log(path: Path, log: dict) -> None:
    log["updated"] = today_utc().isoformat()
    path.write_text(json.dumps(log, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8")


def log_flagged(log: dict, flagged: list[dict], as_of: date) -> int:
    """Append a pending 'refresh' entry per flagged slug.

    Skips slugs already present with outcome 'pending' (idempotent —
    re-running flag --log does not duplicate entries).
    Returns the number of entries added.
    """
    existing = {e["slug"] for e in log.get("entries", [])
                if e.get("outcome") == "pending"}
    added = 0
    for item in flagged:
        if item["slug"] in existing:
            continue
        log.setdefault("entries", []).append({
            "slug": item["slug"],
            "type": "refresh",
            "reason": "older-than-7-days",
            "date_flagged": as_of.isoformat(),
            "action_taken": "",
            "date_completed": None,
            "outcome": "pending",
        })
        added += 1
    return added


def stuck_due(log: dict, as_of: date) -> list[dict]:
    """Stuck entries whose 5-7 day re-check window has opened.

    A re-check is due once the flagged date + 5 days has passed; the
    window closes at flagged date + 7 days, so anything past +5 days
    with no recheck_date recorded is listed.
    """
    due = []
    for entry in log.get("entries", []):
        if entry.get("type") != "stuck":
            continue
        if entry.get("outcome") != "pending":
            continue
        if entry.get("recheck_date"):
            continue
        flagged = parse_date(entry["date_flagged"])
        earliest = flagged + timedelta(days=RECHECK_EARLIEST_DAYS)
        if as_of >= earliest:
            due.append({
                **entry,
                "recheck_window": f"{earliest.isoformat()} to "
                f"{(flagged + timedelta(days=RECHECK_DUE_DAYS)).isoformat()}",
            })
    return due


def add_stuck(log: dict, slug: str, reason: str, as_of: date) -> dict:
    """Add a 'stuck' entry (SEM-supplied GSC list)."""
    for entry in log.get("entries", []):
        if entry.get("slug") == slug and entry.get("type") == "stuck" \
                and entry.get("outcome") == "pending":
            raise ValueError(f"stuck entry already pending for {slug!r}")
    entry = {
        "slug": slug,
        "type": "stuck",
        "reason": reason,
        "date_flagged": as_of.isoformat(),
        "action_taken": "",
        "date_completed": None,
        "outcome": "pending",
        "recheck_due": (as_of + timedelta(days=RECHECK_DUE_DAYS)).isoformat(),
        "recheck_date": None,
        "recheck_outcome": None,
    }
    log.setdefault("entries", []).append(entry)
    return entry


def record_recheck(log: dict, slug: str, outcome: str, note: str,
                   as_of: date) -> dict:
    """Record the day 5-7 re-check for a stuck entry."""
    for entry in log.get("entries", []):
        if entry.get("slug") == slug and entry.get("type") == "stuck" \
                and entry.get("outcome") == "pending":
            entry["recheck_date"] = as_of.isoformat()
            entry["recheck_outcome"] = note
            entry["date_completed"] = as_of.isoformat()
            entry["outcome"] = outcome
            return entry
    raise ValueError(f"no pending stuck entry for {slug!r}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Flag old pages for refresh and track stuck-page "
                    "re-checks (#7 REFRESH-OLD, #27 UNSTICK-5-7).")
    parser.add_argument("--newsroom", type=Path, default=DEFAULT_NEWSROOM)
    parser.add_argument("--log", type=Path, default=DEFAULT_LOG)
    parser.add_argument("--as-of", default=None,
                        help="Reference date YYYY-MM-DD (default: today, UTC).")
    sub = parser.add_subparsers(dest="command", required=True)

    p_flag = sub.add_parser("flag", help="List pages older than 7 days.")
    p_flag.add_argument("--write-log", action="store_true",
                        help="Append pending refresh entries to the log.")

    sub.add_parser("stuck-due", help="List stuck entries due a re-check.")

    p_add = sub.add_parser("add-stuck", help="Add a stuck entry (SEM input).")
    p_add.add_argument("--slug", required=True)
    p_add.add_argument("--reason", required=True,
                       help="e.g. 'indexed-no-clicks-30d (GSC 2026-12-03)'")

    p_rec = sub.add_parser("record-recheck",
                           help="Record the day 5-7 re-check of a stuck entry.")
    p_rec.add_argument("--slug", required=True)
    p_rec.add_argument("--outcome", required=True,
                       choices=["improved", "no-change", "dropped", "merged"])
    p_rec.add_argument("--note", default="",
                       help="Free-text re-check finding, e.g. 'clicks resumed'")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    as_of = parse_date(args.as_of) if args.as_of else today_utc()

    try:
        if args.command == "flag":
            stories = load_newsroom(args.newsroom)
            flagged = flag_old(stories, as_of)
            print(f"as_of={as_of.isoformat()} live_pages={len(stories)} "
                  f"older_than_{REFRESH_AGE_DAYS}d={len(flagged)}")
            for item in flagged:
                print(f"  {item['slug']}  published={item['published']} "
                      f"age={item['age_days']}d  section={item['section']}")
            if args.write_log:
                log = load_log(args.log)
                added = log_flagged(log, flagged, as_of)
                log.setdefault("runs", []).append({
                    "date": as_of.isoformat(),
                    "as_of": as_of.isoformat(),
                    "command": "flag",
                    "pages_older_than_7_days": len(flagged),
                    "entries_added": added,
                })
                save_log(args.log, log)
                print(f"log: {added} entries added to {args.log}")
            return 0

        if args.command == "stuck-due":
            log = load_log(args.log)
            due = stuck_due(log, as_of)
            print(f"as_of={as_of.isoformat()} stuck_due_recheck={len(due)}")
            for entry in due:
                print(f"  {entry['slug']}  flagged={entry['date_flagged']} "
                      f"recheck_window={entry['recheck_window']} "
                      f"reason={entry['reason']}")
            return 0

        if args.command == "add-stuck":
            log = load_log(args.log)
            entry = add_stuck(log, args.slug, args.reason, as_of)
            save_log(args.log, log)
            print(f"added stuck entry: {entry['slug']} "
                  f"recheck_due={entry['recheck_due']}")
            return 0

        if args.command == "record-recheck":
            log = load_log(args.log)
            entry = record_recheck(log, args.slug, args.outcome,
                                   args.note, as_of)
            save_log(args.log, log)
            print(f"re-check recorded: {entry['slug']} "
                  f"recheck_date={entry['recheck_date']} "
                  f"outcome={entry['outcome']}")
            return 0
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
