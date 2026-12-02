#!/usr/bin/env python3
"""Post newly published USNews7 articles to X (@USnews7official).

Thin CLI over ``backend.app.services.x_poster``. Run it after a
successful deploy (the Deploy workflow does this) or by hand:

    python3 scripts/post_to_x.py --db data/ane.db
    python3 scripts/post_to_x.py --db data/ane.db --dry-run --limit 5

* ``--dry-run`` prints the exact tweet text for the newest
  candidates WITHOUT posting and WITHOUT writing the store.
* ``--limit N`` posts at most N tweets this run (on top of the
  monthly/daily caps).
* ``--store`` defaults to ``data/x_posts.json`` next to the DB.

Credentials come only from the environment (``X_API_KEY``,
``X_API_SECRET``, ``X_ACCESS_TOKEN``, ``X_ACCESS_TOKEN_SECRET``).
When they are absent the poster prints a clear message and exits
0 — posting is skipped, the site build and deploy are unaffected.

Exit codes: 0 = the run finished (including "no credentials",
"cap reached" and X API errors — those are data, printed in the
summary, not crashes); 1 = the database could not be opened or
the run itself failed; 2 = bad arguments.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# The repo root is the parent of this script's directory, so the
# CLI works from any working directory and on the runner.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.services import x_poster  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Post newly published USNews7 articles to X.")
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite DB path (default: ANE_DB_PATH / "
                             "data/ane.db)")
    parser.add_argument("--store", type=Path, default=None,
                        help="dedup store path (default: "
                             "data/x_posts.json next to the DB)")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the tweet text for the candidates "
                             "without posting or writing the store")
    parser.add_argument("--limit", type=int, default=None,
                        help="post at most N tweets this run")
    parser.add_argument("--site-url", default=None,
                        help="article base URL "
                             "(default: settings.site_url)")
    args = parser.parse_args(argv)

    try:
        from backend.app.config import load_settings
        settings = load_settings()
    except Exception as exc:  # noqa: BLE001 - settings failure is fatal
        print(f"post_to_x: cannot start: invalid settings: {exc!r}",
              file=sys.stderr)
        return 1
    db_path = args.db or settings.db_path
    store_path = args.store or Path(db_path).parent / "x_posts.json"

    try:
        summary = x_poster.run_poster(
            db_path, store_path, dry_run=args.dry_run,
            limit=args.limit, site_url=args.site_url)
    except Exception as exc:  # noqa: BLE001 - DB unusable etc.
        print(f"post_to_x: run failed: {exc!r}", file=sys.stderr)
        return 1

    if args.dry_run:
        for result in summary["results"]:
            if result["status"] == "would_post":
                print("---")
                print(result["text"])
        print("---")
    print(f"post_to_x: status={summary['status']} "
          f"posted={summary['posted']} "
          f"would_post={summary['would_post']} "
          f"skipped={summary['skipped']} stale={summary['stale']} "
          f"month={summary['month_used']}/{summary['month_cap']} "
          f"day={summary['day_used']}/{summary['day_cap']} "
          f"est_spend_usd={summary['estimated_spend_usd']} "
          f"(this run: {summary['estimated_spend_this_run_usd']})")
    if summary.get("error"):
        print(f"post_to_x: note: {summary['error']}")
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
