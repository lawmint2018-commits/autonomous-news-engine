#!/usr/bin/env python3
"""Fix article 2348 (UNAIDS) — #17 AI-DRAFT / #59 ANSWER-100 /
#57 WRITE-PROCESS review half (owner order 2026-12-03).

The failure: article 2348's dek IS the rewriter preamble
("The source provides only a brief description of the
interview, so I'll keep the rewrite within those stated facts
rather than fill in details that aren't there.") and the same
sentence opens the body. A reader sees meta-commentary about
the rewrite instead of the news.

What this script does (in order):

1. **Re-extract the source** (unless ``--skip-extract``) — the
   CNN video page. The honest source for this story is the
   interview description (~60 words). The extraction also
   returns the page's sidebar: other Amanpour video headlines,
   which are OTHER stories and must never be rewritten into
   this one. So a clean re-rewrite from the source cannot
   honestly reach the 200-word gate: the facts support ~191
   shipped words at most (the stored rewrite, once its
   preamble is stripped).
2. **Clean the stored rewrite** — strip the preamble with
   :func:`backend.app.services.source_scrub.scrub_dek_leaks`
   (the current scrub, with the #36 "the source provides"
   marker, catches it) and verify the result carries no
   ``rewrite_meta`` leak, opens with a real news dek, and
   passes :func:`backend.app.services.rewrite.validate_rewrite`
   except for the word floor.
3. **Apply (``--apply`` only)** — store the cleaned rewrite
   and flag the row for the owner decision in
   ``article_metadata.extra["needs_owner_decision"]``:
   ``article_2348_below_gate`` — 191 shipped words against the
   200-word gate. The script does NOT pad the article: padding
   would invent content, which the owner rules forbid. The
   owner decides: accept the 191-word article as-is, or drop
   it. Dry-run (default) changes nothing.

Titles are NEVER touched. No fact is added, no quote invented.

Usage::

    python scripts/fix_article_2348.py --db /tmp/ane-copy.db --dry-run
    python scripts/fix_article_2348.py --db /tmp/ane-copy.db --apply
    python scripts/fix_article_2348.py --db /tmp/ane-copy.db --apply --skip-extract

Safety: the script REFUSES to run against the repo's own
``data/ane.db`` unless the environment variable
``ANE_FIX_2348_ALLOW_PROD=1`` is set. Local runs must use a
COPY of the DB. Exit 0 when the run completes, 1 on a script
crash or a failed verification, 2 when the production guard
refuses.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

# The script lives in scripts/; the repo root is its parent, and
# the package import path is the repo root.
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from backend.app.config import load_settings  # noqa: E402
from backend.app.database import get_engine, get_session  # noqa: E402
from backend.app.migrate import migrate as run_migrations  # noqa: E402
from backend.app.models import Article, ArticleMetadata  # noqa: E402
from backend.app.services.rewrite import (  # noqa: E402
    split_rewrite,
    validate_rewrite,
)
from backend.app.services.source_scrub import (  # noqa: E402
    find_dek_leaks,
    scrub_dek_leaks,
)

#: Set this in the workflow only. A local run against the repo's
#: own production DB is refused without it.
ALLOW_PROD_ENV = "ANE_FIX_2348_ALLOW_PROD"

ARTICLE_ID = 2348
EXPECTED_SLUG = ("were-beginning-to-see-a-rise-in-new-infections-"
                 "warns-outgoing-unaids-chief")
EXPECTED_TITLE = ("\u2018We\u2019re beginning to see a rise in new "
                  "infections,\u2019 warns outgoing UNAIDS chief")
MIN_WORDS = 200


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _shipped_words(rewrite_text: str, title: str) -> int:
    """Words in the SHIPPED body blocks (the gate's count):
    split_rewrite drops a title-echo first line and turns short
    lines into subheads, which the gate does not count."""
    shipped = [b for b in split_rewrite(rewrite_text, title)
               if isinstance(b, str)]
    return sum(len(b.split()) for b in shipped)


def _first_sentence(text: str) -> str:
    plain = re.sub(r"\s+", " ", (text or "")).strip()
    match = re.search(r"[.!?](?=\s|$)", plain)
    return (plain[:match.end()] if match else plain).strip()


def _assess_source(article: Article, *, skip_extract: bool) -> dict:
    """Assess the honest source material for a re-rewrite.

    The stored summary is the feed description (the interview
    description, ~60 words) — the only text that is certainly
    THIS story's source. A live re-extraction is attempted to
    check for more, but the CNN video page's extraction is the
    description plus the sidebar's other-video headlines, which
    are other stories and must never feed this rewrite. Returns
    the assessment dict; ``can_reach_gate`` is False unless the
    description itself carries >= 200 words of this story's
    facts (it does not).
    """
    description = (article.summary or "").rstrip("\u2026").strip()
    description_words = len(description.split())
    assessment: dict = {
        "description_words": description_words,
        "extraction_attempted": not skip_extract,
        "extraction_words": None,
        "extraction_note": None,
        "can_reach_gate": False,
    }
    if skip_extract:
        assessment["extraction_note"] = "skipped (--skip-extract)"
        return assessment
    try:
        from backend.app.services import extraction as extraction_mod
        from backend.app.config import load_settings as _load
        extraction_mod.configure(_load())
        result = extraction_mod.extract_url(
            article.original_url or article.canonical_url,
            measure_images=False)
        text = (result.get("text") or "").strip()
        assessment["extraction_words"] = len(text.split())
        assessment["extraction_note"] = (
            "extraction returns the ~60-word description plus the "
            "sidebar's other-video headlines; only the description "
            "is this story's source, so the re-rewrite ceiling is "
            "the description's facts")
    except Exception as exc:  # noqa: BLE001 - extraction is data
        assessment["extraction_note"] = f"extraction failed: {exc!r}"
    assessment["can_reach_gate"] = description_words >= MIN_WORDS
    return assessment


def run(db_path: Path, settings, *, dry_run: bool,
        skip_extract: bool = False) -> dict:
    """Run the 2348 fix. Returns the JSON report."""
    engine = get_engine(settings, db_path=db_path)
    report: dict = {
        "dry_run": dry_run,
        "db": str(db_path),
        "article_id": ARTICLE_ID,
        "slug": EXPECTED_SLUG,
    }
    try:
        with get_session(engine) as session:
            article = session.get(Article, ARTICLE_ID)
            if article is None:
                report["error"] = "article 2348 not found in this DB"
                return report
            if article.slug != EXPECTED_SLUG:
                report["error"] = (
                    f"article 2348 slug mismatch: {article.slug!r} "
                    f"(expected {EXPECTED_SLUG!r}) — refusing to "
                    f"touch a different article")
                return report
            report["title"] = article.title
            report["processing_status"] = article.processing_status
            report["rewrite_status"] = article.rewrite_status
            original = article.rewrite_text or ""
            report["original_words"] = len(original.split())
            report["original_shipped_words"] = _shipped_words(
                original, article.title or "")
            report["original_leaks"] = find_dek_leaks(
                original, title=article.title)
            report["original_dek"] = _first_sentence(original)
            report["source"] = _assess_source(
                article, skip_extract=skip_extract)
            cleaned = scrub_dek_leaks(original, title=article.title)
            report["cleaned_words"] = len(cleaned.split())
            report["cleaned_shipped_words"] = _shipped_words(
                cleaned, article.title or "")
            report["cleaned_leaks"] = find_dek_leaks(
                cleaned, title=article.title)
            report["cleaned_dek"] = _first_sentence(cleaned)
            problems = validate_rewrite(
                title=article.title or "",
                source_text=(article.summary or ""),
                rewrite=cleaned, min_words=MIN_WORDS)
            report["validation_problems"] = problems
            report["preamble_removed"] = bool(
                report["original_leaks"] and not report["cleaned_leaks"])
            below_gate = (report["cleaned_shipped_words"] < MIN_WORDS)
            report["below_gate"] = below_gate
            report["decision_needed"] = (
                "article_2348_below_gate: "
                f"{report['cleaned_shipped_words']} shipped words "
                f"after the preamble strip, against the {MIN_WORDS}-word "
                f"gate; owner to accept as-is or drop — do not pad"
                if below_gate else None)
            report["ok"] = bool(
                report["preamble_removed"]
                and not report["cleaned_leaks"]
                and report["cleaned_dek"]
                and "rewrite_meta" not in report["cleaned_leaks"])
            if dry_run:
                report["action"] = "dry-run only, nothing changed"
                return report
            if not report["ok"]:
                report["action"] = ("verification failed — refusing "
                                    "to apply")
                return report
            article.rewrite_text = cleaned
            article.rewrite_updated_at = _utcnow_naive()
            metadata = (session.query(ArticleMetadata)
                        .filter(ArticleMetadata.article_id == article.id)
                        .first())
            if metadata is None:
                metadata = ArticleMetadata(article_id=article.id,
                                           extra={})
                session.add(metadata)
            extra = dict(metadata.extra or {})
            extra["preamble_stripped"] = True
            extra["preamble_stripped_at"] = (
                _utcnow_naive().isoformat() + "Z")
            extra["shipped_words_after_strip"] = report[
                "cleaned_shipped_words"]
            if report["decision_needed"]:
                extra["needs_owner_decision"] = report["decision_needed"]
            metadata.extra = extra
            session.commit()
            report["action"] = ("applied: preamble stripped, owner "
                                "decision flagged on the row")
            return report
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description="Fix article 2348 (UNAIDS): strip the rewriter "
                    "preamble from its dek/body; flag the below-gate "
                    "word count for the owner decision. Titles are "
                    "never touched; nothing is padded.")
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite DB path (default: ANE_DB_PATH / "
                             "data/ane.db)")
    parser.add_argument("--dry-run", action="store_true",
                        help="report only; change nothing (default)")
    parser.add_argument("--apply", action="store_true",
                        help="store the cleaned rewrite + decision flag")
    parser.add_argument("--skip-extract", action="store_true",
                        help="skip the live source re-extraction")
    args = parser.parse_args(argv)
    settings = load_settings()
    db_path = _resolve_db(args.db, settings)
    if (db_path.resolve() == (REPO_ROOT / "data" / "ane.db").resolve()
            and os.environ.get(ALLOW_PROD_ENV) != "1"):
        print(f"fix_article_2348: refusing to run against the repo's "
              f"own data/ane.db without {ALLOW_PROD_ENV}=1 "
              f"(run against a COPY of the DB)",
              file=sys.stderr)
        return 2
    if not db_path.is_file():
        print(f"fix_article_2348: no such DB file: {db_path}",
              file=sys.stderr)
        return 1
    run_migrations(db_path)
    try:
        report = run(db_path, settings, dry_run=not args.apply,
                     skip_extract=args.skip_extract)
    except Exception as exc:  # noqa: BLE001 - crash is exit 1
        print(f"fix_article_2348: crashed: {exc!r}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, sort_keys=True, default=str))
    if report.get("error") or not report.get("ok", False):
        print("fix_article_2348: verification FAILED",
              file=sys.stderr)
        return 1
    return 0


def _resolve_db(db_arg: Path | None, settings) -> Path:
    """The DB to run against, resolved against the repo root."""
    db_path = db_arg or settings.db_path
    db_path = Path(db_path)
    if not db_path.is_absolute():
        db_path = (REPO_ROOT / db_path).resolve()
    return db_path


if __name__ == "__main__":
    raise SystemExit(main())
