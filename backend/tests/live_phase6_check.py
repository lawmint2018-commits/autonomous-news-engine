"""Live Phase 6 integration check (NOT a pytest test — run by hand).

Processes the images of the SAME five articles from the Phase 5 live
run (White House x2, NASA APOD, BBC x2 — fixed URLs from
``data/phase5_live_results.json``) through the real Phase 6 pipeline:
extract with the relevance picker, validate the picked image over
the network, process it into standard + thumbnail derivatives, and
store it (Mode A) or measure-only record it (Mode B).

Usage (from the project root, with the VM egress CA when on this VM)::

    SSL_CA_BUNDLE=/usr/local/share/ca-certificates/hatch-egress-ca.crt \\
        /tmp/ane-phase5-venv/bin/python \\
        backend/tests/live_phase6_check.py [--db /tmp/ane-phase6-live.db]

NEVER run this against the production ``data/ane.db`` — the default
``--db`` is a scratch file under /tmp, and the script refuses any
path that resolves to ``data/ane.db``. Images go to a scratch dir
under /tmp, never to the repo's ``storage/images``. Results are
written to ``data/phase6_live_results.json`` (a record, not the
production DB).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

from backend.app import migrate as migrate_mod  # noqa: E402
from backend.app.config import PROJECT_ROOT as ROOT  # noqa: E402
from backend.app.config import load_settings  # noqa: E402
from backend.app.database import get_engine, get_session  # noqa: E402
from backend.app.models import Article, ArticleMetadata, Image  # noqa: E402
from backend.app.services import article_extractor as extractor_svc  # noqa: E402
from backend.app.services.article_discovery import make_slug  # noqa: E402
from backend.app.services.feed_fetcher import fetch_feed  # noqa: E402
from backend.app.services.fingerprints import exact_fingerprint  # noqa: E402
from backend.app.services import image_processor, image_store  # noqa: E402
from backend.app.services.image_validator import validate_image  # noqa: E402
from backend.app.services.source_manager import add_source  # noqa: E402

# The five Phase 5 live articles: (slug, title, url, mode A?, basis).
ARTICLES = [
    ("white-house-live",
     "President Trump Unleashes Whole-of-Government Effort to Protect "
     "America\u2019s Critical Infrastructure",
     "https://www.whitehouse.gov/releases/2026/11/president-trump-"
     "unleashes-whole-of-government-effort-to-protect-americas-critical-"
     "infrastructure",
     True, "public_domain"),
    ("white-house-live",
     "Trump Administration Leads Whole-of-Government Effort to Safely "
     "Neutralize Obama-Era Explosives Threat in Iowa",
     "https://www.whitehouse.gov/releases/2026/11/trump-administrations-"
     "whole-of-government-effort-safely-neutralizes-obama-era-explosives-"
     "threat-in-iowa",
     True, "public_domain"),
    ("nasa-breaking-live",
     "APOD: 2026 November 29 \u2013 Barnard 68: Dark Molecular Cloud",
     "https://science.nasa.gov/image-article/apod-2026-november-29-"
     "barnard-68-dark-molecular-cloud",
     True, "public_domain"),
    ("bbc-news-live",
     "Israeli leadership rivals hold talks to break election deadlock",
     "https://www.bbc.co.uk/news/articles/c862pnqlx73wo",
     False, "terms"),
    ("bbc-news-live",
     "Spaniards vote in general election with PM Sanchez in tight race",
     "https://www.bbc.co.uk/news/articles/cxvg29m9393do",
     False, "terms"),
]

IMAGES_DIR = Path("/tmp/ane-phase6-live-images")


class _OneShotFetcher:
    """A fetcher wrapper around one already-fetched FetchResult, so
    the validator's fetch path is exercised with a real response
    (real status, real Content-Type, real bytes) without a second
    download — the raw bytes are then reused for processing."""

    def __init__(self, result):
        self._result = result

    def fetch(self, url):
        return self._result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path,
                        default=Path("/tmp/ane-phase6-live.db"),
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
    if IMAGES_DIR.exists():
        for child in IMAGES_DIR.iterdir():
            child.unlink()

    settings = load_settings(env={"ANE_IMAGES_DIR": str(IMAGES_DIR)})
    migrate_mod.migrate(db_path)
    engine = get_engine(settings, db_path=db_path)
    extractor_svc.reset_jina_budget()
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    results: list[dict] = []
    sources: dict[str, object] = {}
    with get_session(engine) as session:
        for slug, _title, _url, full_text, basis in ARTICLES:
            if slug not in sources:
                sources[slug] = add_source(
                    session, name=f"Live {slug}", slug=slug,
                    feed_url=f"https://example.com/{slug}.xml",
                    permission_full_text=full_text,
                    permission_images=full_text,
                    permission_basis=basis,
                    permission_notes=("US federal public domain." if full_text
                                      else "Commercial publisher: Mode B only."))
        for slug, title, url, _full_text, _basis in ARTICLES:
            source = sources[slug]
            article = Article(
                source_id=source.id, canonical_url=url, normalized_url=url,
                original_url=url, slug=make_slug(title, url), title=title,
                fingerprint=exact_fingerprint(url, title),
                public_id=uuid.uuid4().hex,
                processing_status="discovered",
                content_mode="A" if _full_text else "B")
            session.add(article)
            session.flush()
            session.add(ArticleMetadata(article_id=article.id))
            session.flush()
            extracted = extractor_svc.extract_article(
                article, source, session, settings=settings)
            record: dict = {
                "source": slug, "mode": extracted.get("mode"),
                "title": title, "url": url,
                "status": extracted.get("status"),
                "words": extracted.get("words"),
                "extractor": extracted.get("extractor"),
                "image": extracted.get("image"),
                "image_stored_by_extractor": extracted.get("image_stored"),
                "error": extracted.get("error"),
            }
            picked = extracted.get("image")
            if picked and picked.get("url"):
                # Validate through the validator's fetch path, with the
                # real response; reuse its bytes for processing.
                fetched = fetch_feed(picked["url"], settings=settings)
                validated = validate_image(
                    picked["url"], fetcher=_OneShotFetcher(fetched),
                    settings=settings)
                record["validation"] = validated
                record["tried_urls"] = [
                    t.get("url") for t in (picked.get("tried") or [])]
                if validated["ok"]:
                    derivatives = image_processor.process_image(
                        fetched.content, settings=settings)
                    record["derivatives"] = {
                        "original_sha256": derivatives["original_sha256"],
                        "original_size_bytes": derivatives["original_size_bytes"],
                        "original_format": derivatives["original_format"],
                        "original_dims": [derivatives["original_width"],
                                          derivatives["original_height"]],
                        "standard": {
                            "width": derivatives["standard"]["width"],
                            "height": derivatives["standard"]["height"],
                            "size_bytes": derivatives["standard"]["size_bytes"]},
                        "thumbnail": {
                            "width": derivatives["thumbnail"]["width"],
                            "height": derivatives["thumbnail"]["height"],
                            "size_bytes": derivatives["thumbnail"]["size_bytes"]},
                    }
                    stored = image_store.store_image(
                        article, picked, derivatives,
                        session=session, settings=settings)
                    record["store"] = stored
                    row = session.query(Image).filter(
                        Image.url == picked["url"]).first()
                    record["image_row"] = (
                        {"id": row.id, "width": row.width,
                         "height": row.height,
                         "local_path": row.local_path,
                         "permission_status": row.permission_status}
                        if row is not None else None)
                else:
                    record["derivatives"] = None
                    record["store"] = None
            results.append(record)

    nasa = [r for r in results if r["source"] == "nasa-breaking-live"]
    nasa_pick = nasa[0]["image"]["url"] if nasa and nasa[0].get("image") else ""
    checks = {
        "articles_processed": len(results),
        "extracted": sum(1 for r in results if r.get("status") == "extracted"),
        "images_validated_ok": sum(
            1 for r in results if (r.get("validation") or {}).get("ok")),
        "mode_a_stored": sum(
            1 for r in results
            if r.get("mode") == "A" and (r.get("store") or {}).get("stored")),
        "mode_b_not_stored": all(
            not (r.get("store") or {}).get("stored")
            for r in results if r.get("mode") == "B"),
        # The Phase 5 defect, fixed: the NASA pick must be the APOD
        # figure, not the decorative moonrise photo.
        "nasa_pick_is_apod_figure": (
            "moonrise" not in nasa_pick and "barnard" in nasa_pick.lower()),
        "nasa_pick_url": nasa_pick,
        "nasa_moonrise_was_considered": any(
            "moonrise" in (u or "") for u in (nasa[0].get("tried_urls") or []))
        if nasa else False,
    }
    record_out = {"started_utc": started,
                  "finished_utc": datetime.now(timezone.utc).isoformat(
                      timespec="seconds"),
                  "db": str(db_path), "images_dir": str(IMAGES_DIR),
                  "jina_budget_used": extractor_svc.jina_budget_used(),
                  "checks": checks, "results": results}
    out_path = ROOT / "data" / "phase6_live_results.json"
    out_path.write_text(json.dumps(record_out, indent=2), encoding="utf-8")
    print(json.dumps(record_out, indent=2))
    if not checks["nasa_pick_is_apod_figure"]:
        print("FAIL: NASA pick is not the APOD figure", file=sys.stderr)
        return 1
    if checks["mode_a_stored"] != 3:
        print("FAIL: not all Mode A images stored", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
