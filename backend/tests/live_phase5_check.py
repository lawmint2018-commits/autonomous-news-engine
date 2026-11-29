"""Live Phase 5 integration check (NOT a pytest test — run by hand).

Fetches current feed items live from White House / NASA (Mode A) and
BBC (Mode B), discovers them into a SCRATCH database, extracts each
article through the real ladder (trafilatura -> readability -> Jina),
and records the actual word counts, extractors and images.

Usage (from the project root, with the VM egress CA when on this VM)::

    SSL_CA_BUNDLE=/usr/local/share/ca-certificates/hatch-egress-ca.crt \\
        /tmp/ane-phase5-venv/bin/python \\
        backend/tests/live_phase5_check.py [--db /tmp/ane-phase5-live.db]

NEVER run this against the production ``data/ane.db`` — the default
``--db`` is a scratch file under /tmp, and the script refuses any
path that resolves to ``data/ane.db``. Results are written to
``data/phase5_live_results.json`` (a record, not the production DB).
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

from backend.app import migrate as migrate_mod  # noqa: E402
from backend.app.config import PROJECT_ROOT as ROOT  # noqa: E402
from backend.app.config import load_settings  # noqa: E402
from backend.app.database import get_engine, get_session  # noqa: E402
from backend.app.models import Article, ArticleVersion  # noqa: E402
from backend.app.services import article_extractor as extractor_svc  # noqa: E402
from backend.app.services.article_discovery import discover  # noqa: E402
from backend.app.services.feed_fetcher import FeedFetcher  # noqa: E402
from backend.app.services.feed_parser import parse_feed  # noqa: E402
from backend.app.services.source_manager import add_source  # noqa: E402

# (slug, feed URL, mode A?, basis, items to take)
SOURCES = [
    ("white-house-live", "https://www.whitehouse.gov/news/feed/",
     True, "public_domain", 2),
    ("nasa-breaking-live", "https://www.nasa.gov/rss/dyn/breaking_news.rss",
     True, "public_domain", 1),
    ("bbc-news-live", "https://feeds.bbci.co.uk/news/rss.xml",
     False, "terms", 2),
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path,
                        default=Path("/tmp/ane-phase5-live.db"),
                        help="Scratch SQLite DB path (never data/ane.db)")
    args = parser.parse_args(argv)
    db_path = args.db.resolve()
    if db_path == (ROOT / "data" / "ane.db").resolve():
        print("REFUSED: live check must not run against data/ane.db",
              file=sys.stderr)
        return 2
    if db_path.exists():
        db_path.unlink()
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(db_path) + suffix)
        if sidecar.exists():
            sidecar.unlink()

    settings = load_settings()
    migrate_mod.migrate(db_path)
    engine = get_engine(settings, db_path=db_path)
    extractor_svc.reset_jina_budget()
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    results: list[dict] = []
    fetcher = FeedFetcher(settings)
    try:
        with get_session(engine) as session:
            for slug, feed_url, full_text, basis, take in SOURCES:
                source = add_source(
                    session, name=f"Live {slug}", slug=slug,
                    feed_url=feed_url,
                    permission_full_text=full_text,
                    permission_images=full_text,
                    permission_basis=basis,
                    permission_notes=("US federal public domain." if full_text
                                      else "Commercial publisher: Mode B only."))
                fetched = fetcher.fetch(feed_url)
                if fetched.error is not None or fetched.http_status != 200:
                    results.append({"source": slug, "stage": "feed_fetch",
                                    "error": fetched.error,
                                    "http_status": fetched.http_status})
                    continue
                parsed = parse_feed(fetched.content)
                taken = 0
                for item in parsed.items:
                    if taken >= take:
                        break
                    found = discover(item, source, session)
                    if found["outcome"] != "new":
                        continue
                    article = found["article"]
                    extracted = extractor_svc.extract_article(
                        article, source, session, settings=settings)
                    row = session.query(Article).filter(
                        Article.id == article.id).first()
                    versions = session.query(ArticleVersion).filter(
                        ArticleVersion.article_id == article.id).count()
                    results.append({
                        "source": slug,
                        "mode": extracted.get("mode"),
                        "title": row.title,
                        "url": row.canonical_url,
                        "status": extracted["status"],
                        "words": extracted["words"],
                        "extractor": extracted["extractor"],
                        "image": extracted["image"],
                        "image_stored": extracted.get("image_stored"),
                        "stored": extracted.get("stored"),
                        "blocked": extracted["blocked"],
                        "evidence": extracted["evidence"],
                        "error": extracted["error"],
                        "fetch_status": extracted.get("fetch_status"),
                        "body_stored": row.body_text is not None,
                        "body_words": row.word_count,
                        "version_rows": versions,
                        "article_status": row.processing_status,
                    })
                    taken += 1
    finally:
        fetcher.close()

    # Mode B proof: no BBC body may be stored, whatever the fetch did.
    bbc = [r for r in results if r.get("source") == "bbc-news-live"]
    mode_a = [r for r in results if r.get("mode") == "A"]
    checks = {
        "bbc_articles_seen": len(bbc),
        "bbc_body_stored_any": any(r.get("body_stored") for r in bbc),
        "mode_a_extracted": sum(1 for r in mode_a
                                if r.get("status") == "extracted"),
        "mode_a_total": len(mode_a),
    }
    record = {"started_utc": started,
              "finished_utc": datetime.now(timezone.utc).isoformat(
                  timespec="seconds"),
              "db": str(db_path), "jina_budget_used": extractor_svc.jina_budget_used(),
              "checks": checks, "results": results}
    out_path = ROOT / "data" / "phase5_live_results.json"
    out_path.write_text(json.dumps(record, indent=2), encoding="utf-8")
    print(json.dumps(record, indent=2))
    if checks["bbc_body_stored_any"]:
        print("FAIL: a Mode B body was stored", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
