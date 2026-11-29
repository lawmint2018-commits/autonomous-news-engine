"""Article extraction service (Phase 5).

One article URL in, one stored (or refused) article out. The pipeline:

1. Fetch the article URL through the salvaged ladder
   (:func:`backend.app.services.extraction.extract_url` — trafilatura
   -> readability -> Jina), with the Jina rung gated by a
   process-wide budget (max 3 Jina-permitted extractions per process
   run, ``Settings.max_jina_calls_per_run``; reset with
   :func:`reset_jina_budget`). The budget counts each extraction that
   is *permitted* to use Jina: the service cannot see inside the
   ladder, so a granted-but-unused Jina permission still consumes
   one unit. That is conservative by design — the cap is a hard
   ceiling on third-party calls, never a target.
2. Run the block detector
   (:mod:`backend.app.services.block_detector`) on the fetched HTML
   and the extracted text. A block is a failure, never a bypass.
3. Apply the source's permission mode
   (:mod:`backend.app.services.permission_manager`): Mode A stores
   the full text + image + author + timestamps (with a new
   ``article_versions`` row — the previous body is never overwritten
   without a version row); Mode B stores headline + excerpt only
   (and is never publishable — see ``publishing_engine.publish_gate``);
   Mode C stores structured facts only, then the full-article writer
   (:mod:`backend.app.services.content_processor`) rewrites the
   in-memory extracted text into an independent article of at least
   200 original words; a writer refusal leaves the summary pending
   and the article in review, never failing the extraction.
4. Update the article row and return a structured result dict::

       {"status": "extracted" | "extraction_failed",
        "words": int, "extractor": str | None,
        "image": dict | None, "blocked": bool, "evidence": [str],
        "error": str | None, ...}

   Failures are specific codes — ``timeout``, ``http_403``,
   ``http_404``, ``http_<status>``, ``fetch_failed``, ``blocked``,
   ``too_short``, ``no_body`` — never a bare exception. The article
   row itself uses the Phase 2 status enum (``extracted`` /
   ``failed`` — the database CHECK constraint does not contain an
   ``extraction_failed`` value); the result dict carries the
   ``extraction_failed`` status and the specific error code, and the
   reason is also recorded in ``article.extraction_evidence``.

The caller owns the transaction: this module flushes, never commits.
No network access happens in unit tests — tests monkeypatch the
``extract_url`` name imported into this module; the only live-network
use is the Phase 5 live integration (real public URLs, scratch DB).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from sqlalchemy.orm import Session, object_session

from backend.app.config import Settings, load_settings
from backend.app.database import get_engine, get_session
from backend.app.migrate import migrate as run_migrations
from backend.app.models import Article, Source
from backend.app.services import extraction
from backend.app.services.block_detector import detect_block
from backend.app.services.content_processor import (
    write_independent_summary)
from backend.app.services.extraction import extract_url  # noqa: F401  (test seam)
from backend.app.services.image_picker import pick_article_image
from backend.app.services.permission_manager import apply_mode, mode_for
from backend.worker.extractor import word_count

# ---------------------------------------------------------------------------
# Jina budget (process-wide)
# ---------------------------------------------------------------------------

_DEFAULT_MAX_JINA_CALLS = 3
_jina_calls_granted = 0


def reset_jina_budget() -> int:
    """Reset the process-wide Jina budget counter. Returns 0.

    Call once at the start of a collection run (and in tests between
    cases). The counter counts extractions *permitted* to use the
    Jina rung — see the module docstring.
    """
    global _jina_calls_granted
    _jina_calls_granted = 0
    return 0


def jina_budget_used() -> int:
    """How many Jina-permitted extractions have run in this process."""
    return _jina_calls_granted


def _jina_allowed(settings: Settings) -> bool:
    """True when this extraction may use the Jina rung (and consumes
    one unit of the process budget when it does)."""
    global _jina_calls_granted
    if _jina_calls_granted >= settings.max_jina_calls_per_run:
        return False
    _jina_calls_granted += 1
    return True


# ---------------------------------------------------------------------------
# Fetch-error classification
# ---------------------------------------------------------------------------

def classify_fetch_error(result: dict) -> str | None:
    """Map a ladder result with no usable text to a specific error
    code. Returns None when there is no fetch error to classify."""
    status = result.get("fetch_status")
    error = (result.get("error") or "").lower()
    if status in (401, 403, 404):
        return f"http_{status}"
    if status is not None and status != 200:
        return f"http_{status}"
    if "timeout" in error or "timed out" in error:
        return "timeout"
    if status is None and error:
        return "fetch_failed"
    if error:
        return "fetch_failed"
    return None


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------

def _fail(article: Article, session: Session, result: dict, error: str,
          blocked: bool, evidence: list[str], mode: str,
          fetch_status: int | None, words: int,
          extractor_name: str | None, detail: str | None = None) -> dict:
    """Record a failed extraction on the article row (body untouched)
    and return the structured failure result."""
    article.processing_status = "failed"
    article.extraction_evidence = {
        "error": error,
        "detail": detail,
        "fetch_status": fetch_status,
        "blocked": blocked,
        "block_evidence": evidence,
        "mode": mode,
        "words": words,
        "extractor": extractor_name,
    }
    session.flush()
    return {"status": "extraction_failed", "words": words,
            "extractor": extractor_name, "image": result.get("image"),
            "blocked": blocked, "evidence": evidence, "error": error,
            "mode": mode, "article_id": article.id,
            "fetch_status": fetch_status}


def extract_article(article: Article, source: Source,
                    session: Session | None = None,
                    settings: Settings | None = None) -> dict:
    """Extract one article and store it under its permission mode.

    ``article`` and ``source`` must be attached to ``session`` (or
    ``session`` is taken from the article). Flushes; the caller
    commits. Returns the structured result dict described in the
    module docstring. Never raises for a fetch/extraction problem —
    those become structured failures; only programmer errors
    (detached article, missing session) raise.
    """
    settings = settings or load_settings()
    session = session or object_session(article)
    if session is None:
        raise ValueError("extract_article needs a session: pass one or "
                         "use an article attached to a session")
    extraction.configure(settings)
    min_words = settings.min_word_count
    mode = mode_for(source, session)

    feed_image = None
    if article.metadata_ is not None and article.metadata_.extra:
        feed_image = article.metadata_.extra.get("image_url") or None

    jina_ok = _jina_allowed(settings)
    result = extract_url(article.canonical_url, feed_image=feed_image,
                         allow_jina=jina_ok)
    text = result.get("text") or ""
    words = result.get("words") or word_count(text)
    extractor_name = result.get("extractor")
    fetch_status = result.get("fetch_status")
    image = result.get("image")

    # Phase 6 relevance pick (spec 13): the ladder's image is the
    # LARGEST measured image, which can be a decorative body image
    # rather than the article's photo (Phase 5: NASA APOD picked a
    # 6016x4016 moonrise over the APOD figure). Re-pick from the
    # fetched HTML under the relevance rule — declared og:image /
    # twitter:image / JSON-LD first when HD, fallbacks only otherwise
    # — reusing the ladder's already-measured ``image_tried`` list so
    # no image is downloaded again. Only when HTML was actually
    # fetched; a failed/mock fetch keeps the ladder's image untouched.
    if result.get("html"):
        try:
            picked = pick_article_image(
                result["html"],
                result.get("final_url") or article.canonical_url,
                feed_image=feed_image,
                hd_min_width=settings.hd_min_width,
                tried=result.get("image_tried") or [])
        except Exception:  # noqa: BLE001 - a picker failure must not
            picked = None  # fail the extraction; keep the ladder pick
        if picked is not None:
            image = {"url": picked["url"], "width": picked["width"],
                     "height": picked["height"], "kind": picked["kind"],
                     "source": picked["source"],
                     "tried": picked["tried"]}
            result["image"] = image

    detected = detect_block(result.get("html"), text, fetch_status,
                            min_words=min_words)
    blocked = detected["blocked"]
    evidence = detected["evidence"]

    if blocked:
        return _fail(article, session, result, "blocked", True, evidence,
                     mode, fetch_status, words, extractor_name,
                     detail="block evidence with fewer than "
                            f"{min_words} extracted words")

    # A fetch problem is fatal only when the ladder could not produce
    # usable text (the Jina rung may have rescued a failed fetch).
    if fetch_status != 200 and words < min_words:
        error = classify_fetch_error(result) or "fetch_failed"
        return _fail(article, session, result, error, False, evidence,
                     mode, fetch_status, words, extractor_name,
                     detail=result.get("error"))

    if mode == "A" and words < min_words:
        error = "no_body" if words == 0 else "too_short"
        return _fail(article, session, result, error, False, evidence,
                     mode, fetch_status, words, extractor_name,
                     detail=f"{words} words extracted, need {min_words}")

    evidence_payload = {
        "fetch_status": fetch_status,
        "extractor": extractor_name,
        "trafilatura_words": result.get("trafilatura_words"),
        "readability_words": result.get("readability_words"),
        "jina_raw_words": result.get("jina_raw_words"),
        "jina_cleaned_words": result.get("jina_cleaned_words"),
        "blocked": False,
        "block_evidence": evidence,
        "jina_allowed": jina_ok,
        "jina_budget_used": jina_budget_used(),
        "mode": mode,
        "image": image,
    }
    article.extraction_evidence = evidence_payload
    applied = apply_mode(article, source, {
        "text": text,
        "words": words,
        "extractor": extractor_name,
        "image": image,
        "author": result.get("author"),
        "entities": result.get("entities"),
        "evidence": evidence_payload,
    }, session=session)
    # Mode C: rewrite the in-memory extracted text into a full
    # independent article now — the text is never stored for Mode C,
    # so the writer must run here, not later. A writer refusal
    # (thin facts / verbatim overlap) is not an extraction failure:
    # the summary stays pending, the article stays in review, and
    # the publish gate refuses it until it is re-extracted.
    summary_result: dict | None = None
    if mode == "C":
        summary_result = write_independent_summary(
            article, session, settings, source_text=text)
    article.processing_status = "extracted"
    session.flush()
    return {"status": "extracted", "words": words,
            "extractor": extractor_name, "image": image,
            "blocked": False, "evidence": evidence, "error": None,
            "mode": mode, "article_id": article.id,
            "fetch_status": fetch_status,
            "image_stored": applied.get("image_stored"),
            "stored": applied.get("stored"),
            "summary_status": (summary_result or {}).get("status"),
            "summary_words": (summary_result or {}).get("words"),
            "jina_allowed": jina_ok}


# ---------------------------------------------------------------------------
# CLI: one-off extraction
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    """``python -m backend.app.services.article_extractor
    --article-id <id> --db <path>`` — extract one stored article and
    print the structured result as JSON. Exit 0 on ``extracted``,
    1 on ``extraction_failed``, 2 when the article is not found.
    Never touches the production DB unless ``--db`` points at it —
    pass a scratch DB path for tests.
    """
    parser = argparse.ArgumentParser(
        description="Extract one stored article (Phase 5).")
    parser.add_argument("--article-id", type=int, required=True,
                        help="articles.id to extract")
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite DB path (default: ANE_DB_PATH / data/ane.db)")
    args = parser.parse_args(argv)
    # Phase 11: the id comes from the command line — validate it
    # before it reaches a query (exit 2 on an invalid id).
    from backend.app.security.validation import validate_id
    try:
        validate_id(args.article_id)
    except ValueError as exc:
        print(json.dumps({"status": "invalid_id", "error": str(exc)},
                         indent=2))
        return 2
    settings = load_settings()
    db_path = args.db or settings.db_path
    run_migrations(db_path)
    engine = get_engine(settings, db_path=db_path)
    reset_jina_budget()
    with get_session(engine) as session:
        article = session.get(Article, args.article_id)
        if article is None:
            print(json.dumps({"status": "not_found",
                              "article_id": args.article_id,
                              "error": "no article with that id"},
                             indent=2))
            return 2
        source = session.get(Source, article.source_id)
        result = extract_article(article, source, session,
                                 settings=settings)
        print(json.dumps(result, indent=2, default=str))
        return 0 if result["status"] == "extracted" else 1


if __name__ == "__main__":
    raise SystemExit(main())
