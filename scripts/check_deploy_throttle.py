#!/usr/bin/env python3
"""Deploy throttle check (Cloudflare Pages free-tier cap guard).

Reads ``data/last_deploy.json`` (written by
``scripts/cf_pages_deploy.py`` on every successful deploy) and
decides whether a deploy run may proceed. A deploy is throttled
when the last successful deploy was less than ``--min-minutes``
(default 90) ago, so the total deploy rate stays bounded no matter
how often the Deploy workflow is triggered (2-hourly schedule plus
dispatches from the Collect workflow):

    24 h / 90 min = 16 deploys/day worst case
    16 x 31 days = 496/month < 500/month (Pages free tier)

The decision is printed as ``throttled=true|false`` and, when
``GITHUB_OUTPUT`` is set, written there as the ``throttled`` output
for the workflow to gate on. The exit code is always 0 — throttling
is a normal outcome, not an error. A missing, unparseable, or
timestamp-less deploy record means "proceed" (fail open: the first
deploy must never be blocked by a missing record).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

#: Default minimum gap between successful deploys (minutes).
DEFAULT_MIN_MINUTES = 90


def _parse_deployed_at(path: str | Path) -> datetime | None:
    """The ``deployed_at`` timestamp from a deploy record, or None
    when the file is missing, unparseable, or has no usable
    timestamp. Naive timestamps are read as UTC."""
    try:
        record = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(record, dict):
        return None
    raw = record.get("deployed_at")
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def should_throttle(deploy_json_path: str | Path,
                    min_minutes: int = DEFAULT_MIN_MINUTES,
                    now: datetime | None = None) -> bool:
    """True when the last successful deploy (from ``deploy_json_path``)
    was less than ``min_minutes`` ago. False when there is no usable
    record (proceed) or the gap is at least ``min_minutes``."""
    deployed_at = _parse_deployed_at(deploy_json_path)
    if deployed_at is None:
        return False
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    gap_seconds = (now - deployed_at).total_seconds()
    return gap_seconds < min_minutes * 60


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check whether a deploy is throttled "
                    "(last successful deploy < --min-minutes ago).")
    parser.add_argument("--deploy-json", type=Path,
                        default=Path("data/last_deploy.json"),
                        help="deploy record written by cf_pages_deploy.py "
                             "(default: data/last_deploy.json)")
    parser.add_argument("--min-minutes", type=int,
                        default=DEFAULT_MIN_MINUTES,
                        help=f"minimum gap between deploys in minutes "
                             f"(default {DEFAULT_MIN_MINUTES})")
    parser.add_argument("--now", default=None,
                        help="override 'now' as an ISO-8601 timestamp "
                             "(for testing; default: current UTC time)")
    args = parser.parse_args(argv)
    now = None
    if args.now:
        try:
            now = datetime.fromisoformat(
                args.now.replace("Z", "+00:00"))
        except ValueError:
            print(f"check_deploy_throttle: --now {args.now!r} is not a "
                  "valid ISO-8601 timestamp", file=sys.stderr)
            return 2
    throttled = should_throttle(args.deploy_json, args.min_minutes,
                                now=now)
    value = "true" if throttled else "false"
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with open(output_path, "a", encoding="utf-8") as f:
            f.write(f"throttled={value}\n")
    print(f"throttled={value}")
    if throttled:
        print("last successful deploy was less than "
              f"{args.min_minutes} minutes ago; skipping this run")
    else:
        print("deploy allowed (no recent successful deploy on record)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
