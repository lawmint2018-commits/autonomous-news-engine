"""Phase 12 pass-2 verification of the 20 ``unverified_vm`` sources.

Re-fetches each feed URL live from THIS VM (using the Phase 3 seed
verifier, :func:`backend.app.seed_sources._verify_one`, so the
classification rules are identical to pass 1) and records the outcome
in ``data/seed_verification_pass2.json``.

Rules (Phase 3 §2, Phase 12 brief):

* A source that now verifies gets status ``verified`` and its source
  row's ``publication_rules.verification`` is updated to the fresh
  result.
* A source that still fails STAYS ``unverified_vm`` with the fresh
  error recorded on the row — it is NEVER marked ``failed`` from
  this VM (VM egress 403s / DNS flakiness are not evidence a feed
  is dead).
* The definitive re-check from a GitHub Actions runner is still
  blocked on repo creation (Phase 13) — this pass is VM-only.

Usage (from the project root)::

    /tmp/ane-phase9-venv/bin/python backend/app/verify_unverified.py [--db data/ane.db]

The ``--db`` default is the live database: this script's job is to
update the verification rows on the live registry. It writes nothing
else (no articles, no jobs, no source rows created or deleted).
``--out`` overrides the JSON record path.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.config import load_settings  # noqa: E402
from backend.app.database import get_engine, get_session  # noqa: E402
from backend.app.models import Source  # noqa: E402
from backend.app.seed_sources import SOURCES, _verify_one  # noqa: E402
from backend.app.services.feed_fetcher import FeedFetcher  # noqa: E402

#: Slugs whose pass-1 status (``data/seed_verification.json``) was
#: ``unverified_vm``. The authoritative list is read from that file
#: at runtime; this constant is the cross-check, not the source.
PASS1_UNVERIFIED_SLUGS = (
    "reuters-world", "ap-top-news", "cnn-top-stories", "france-24",
    "euronews", "politico", "usa-today", "us-state-dept", "nih-news",
    "usgs-news", "dol-news", "treasury-news", "hhs-news", "usda-news",
    "hud-news", "epa-news", "ftc-news", "fbi-news", "europarl-news",
    "wikinews",
)


def load_pass1_slugs() -> list[str]:
    """Slugs recorded ``unverified_vm`` in pass 1 (the live record)."""
    path = PROJECT_ROOT / "data" / "seed_verification.json"
    with open(path, encoding="utf-8") as fh:
        records = json.load(fh)
    slugs = [r["slug"] for r in records if r.get("status") == "unverified_vm"]
    missing = set(PASS1_UNVERIFIED_SLUGS) - set(slugs)
    extra = set(slugs) - set(PASS1_UNVERIFIED_SLUGS)
    if missing or extra:
        raise RuntimeError(
            f"pass-1 unverified list drifted from the hardcoded "
            f"cross-check: missing={sorted(missing)} extra={sorted(extra)}")
    return slugs


def verify_unverified(db_path: Path, out_path: Path) -> dict:
    """Run pass 2. Returns the record dict (also written to out_path)."""
    slugs = load_pass1_slugs()
    specs = {s["slug"]: s for s in SOURCES}
    unknown = [s for s in slugs if s not in specs]
    if unknown:
        raise RuntimeError(f"unverified slug(s) not in seed registry: {unknown}")
    settings = load_settings()
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    results: list[dict] = []
    engine = get_engine(settings, db_path=db_path)
    fetcher = FeedFetcher(settings)
    try:
        for slug in slugs:
            result = _verify_one(fetcher, specs[slug])
            # The classifier NEVER returns "failed" for a VM fetch
            # failure — enforce it here rather than trusting the call.
            assert result["status"] in ("verified", "unverified_vm"), result
            results.append(result)
            status = result["status"]
            with get_session(engine) as session:
                source = session.query(Source).filter(
                    Source.slug == slug).first()
                if source is None:
                    raise RuntimeError(f"source {slug!r} missing from {db_path}")
                rules = dict(source.publication_rules or {})
                rules["verification"] = result
                rules["verification_pass2"] = {
                    "checked_at": result["checked_at"],
                    "status": status,
                }
                source.publication_rules = rules
            print(f"{slug}: {status} http={result.get('http_status')} "
                  f"items={result.get('items_found')} "
                  f"error={(result.get('error') or '')[:120]}", flush=True)
    finally:
        fetcher.close()
        engine.dispose()
    finished = datetime.now(timezone.utc).isoformat(timespec="seconds")
    record = {
        "pass": 2,
        "started_utc": started,
        "finished_utc": finished,
        "environment": "vm-only",
        "note": ("Definitive re-check from a GitHub Actions runner is "
                 "still blocked on repo creation (Phase 13). This pass "
                 "ran live from this VM only; a VM failure is recorded "
                 "as unverified_vm, never as failed."),
        "sources_checked": len(results),
        "verified_now": sum(1 for r in results if r["status"] == "verified"),
        "still_unverified_vm": sum(
            1 for r in results if r["status"] == "unverified_vm"),
        "results": results,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(record, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    return record


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite DB path (default: ANE_DB_PATH / data/ane.db)")
    parser.add_argument("--out", type=Path, default=None,
                        help="JSON record path (default: data/seed_verification_pass2.json)")
    args = parser.parse_args(argv)
    settings = load_settings()
    db_path = Path(args.db) if args.db else settings.db_path
    out_path = (Path(args.out) if args.out
                else PROJECT_ROOT / "data" / "seed_verification_pass2.json")
    record = verify_unverified(db_path, out_path)
    print(f"pass 2 complete: {record['verified_now']} verified now, "
          f"{record['still_unverified_vm']} still unverified_vm, "
          f"of {record['sources_checked']} checked -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
