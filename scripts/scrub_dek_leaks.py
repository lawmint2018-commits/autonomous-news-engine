#!/usr/bin/env python3
"""Scrub dek leaks out of published articles (owner order
2026-12-02, Phase 38).

Two leak classes live on usnews7.com (verified live 2026-12-02):

1. WordPress feed footer — a feed description ending
   "... […] The post {TITLE} appeared first on {SITE}."
   Four published rows carried it (Trump Accounts, Permitting
   Reform, Nominations, Bipartisan Victory). The footer is NOT
   a publisher name, so the source-name scrub never caught it.
2. Rewrite-engine preamble — the fallback rewriter echoes its
   prompt ("I'll keep the rewrite to the supplied facts...")
   and sometimes the article title before the real body. The
   Mode R dek is the first sentence of the rewrite body, so the
   preamble IS the dek — and the opening body paragraph too
   (article 2114, Anthropic, showed it twice).

What the script does, per published article:

* Applies :func:`scrub_dek_leaks` (see
  :mod:`backend.app.services.source_scrub`) to ``summary``,
  ``body_text`` and ``rewrite_text`` — footer tails, "[…]"
  excerpt markers and rewriter preambles, with a trim back to
  the last complete sentence when a strip leaves a fragment.
* When a summary was cut mid-sentence by a "[…]" marker, the
  final sentence is completed from the article's own body text
  — the feed cut it, the body still has it (Trump Accounts'
  dek ends "...in their name." this way). Only when the cut
  fragment ends in a lowercase letter (a sentence cut
  mid-flow, not a heading fragment like "LOWERS COSTS") and
  the body carries the completion within 200 chars.
* Re-files the misfiled Congress permitting story
  ("Most Significant Bipartisan Victory in Decades", article
  2681) from AI to politics via a manual section override in
  ``article_metadata.extra`` — it mentions "artificial
  intelligence" once, in passing, which the AI beat override
  treats as unambiguous. See :data:`_SECTION_REFILES`.

Titles are NEVER touched. Article bodies are never rewritten
— only the leaked preamble/footer is removed, and a truncated
dek is completed from the article's own body text. Nothing is
invented.

An article whose text still carries a leak after scrubbing is
left untouched and reported as ``needs_hand_fix`` — the scrub
must be fixed first, never papered over. A Mode R article whose
shipped word count would drop below 200 after scrubbing is
likewise left untouched and reported (the sitegen gate would
exclude it otherwise).

Idempotency: an article with no leaks is skipped. Re-running
the script after a partial run scrubs only what is left.

Usage::

    python scripts/scrub_dek_leaks.py --db data/ane.db --dry-run
    python scripts/scrub_dek_leaks.py --db data/ane.db
    python scripts/scrub_dek_leaks.py --db data/ane.db --article-id 2114

Safety: the script REFUSES to run against the repo's own
``data/ane.db`` unless the environment variable
``ANE_SCRUB_ALLOW_PROD=1`` is set. Local runs must use a COPY
of the DB. Exit 0 when the run completes (even with
needs_hand_fix rows — those are reported, not crashes), 1 on a
script crash, 2 when the production guard refuses.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

# The script lives in scripts/; the repo root is its parent, and
# the package import path is the repo root.
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from backend.app.config import load_settings  # noqa: E402
from backend.app.database import get_engine, get_session  # noqa: E402
from backend.app.migrate import migrate as run_migrations  # noqa: E402
from backend.app.models import Article, ArticleMetadata  # noqa: E402
from backend.app.services.rewrite import split_rewrite  # noqa: E402
from backend.app.services.source_scrub import (  # noqa: E402
    _FEED_FOOTER_RE, _SENT_END_RE, _TRAILING_EXCERPT_RE,
    find_dek_leaks, scrub_dek_leaks)

#: Set this in the workflow only. A local run against the repo's
#: own production DB is refused without it.
ALLOW_PROD_ENV = "ANE_SCRUB_ALLOW_PROD"

#: Fields the scrub touches. Titles are never touched.
_SCRUB_FIELDS = ("summary", "body_text", "rewrite_text")

#: Minimum shipped words for a Mode R rewrite (sitegen gate).
_MODE_R_MIN_WORDS = 200

#: Slug -> section for stories the classifier files wrong and
#: no rule change is warranted (Phase 38). Article 2681 is a
#: Congress permitting bill that mentions "artificial
#: intelligence" once, in passing ("...with the rapid
#: advancement of artificial intelligence and other emerging
#: technologies, we must ensure our energy infrastructure
#: keeps...") — the AI beat override files it under AI, while
#: its content scores favour US (60) and politics (36). The
#: owner ordered it re-filed to politics.
_SECTION_REFILES = {
    "most-significant-bipartisan-victory-in-decades-congress-sends-landmark":
        "politics",
}


def _resolve_db(db_arg: Path | None, settings) -> Path:
    """The DB to run against, resolved against the repo root."""
    db_path = db_arg or settings.db_path
    db_path = Path(db_path)
    if not db_path.is_absolute():
        db_path = (REPO_ROOT / db_path).resolve()
    return db_path


def _shipped_words(rewrite_text: str | None, title: str | None) -> int:
    """Words the sitegen gate counts for a Mode R rewrite."""
    blocks = split_rewrite(rewrite_text or "", title=title or "")
    return sum(len(b.split()) for b in blocks if isinstance(b, str))


def _is_effective_mode_r(article: Article) -> bool:
    """True when the article ships as a rewrite (Mode B +
    rewrite done + rewrite text) — the sitegen effective mode."""
    return (
        article.content_mode == "B"
        and (article.rewrite_status or "none") == "done"
        and bool((article.rewrite_text or "").strip()))


def _complete_truncated_summary(summary: str | None,
                                body_text: str | None) -> str | None:
    """Complete a feed-truncated summary from the article's own
    body text. Returns the completed summary, or None when no
    completion applies.

    Only when the summary was cut mid-sentence by a "[…]"
    excerpt marker: after the footer tail and the marker are
    stripped, the text ends mid-sentence AND ends in a
    lowercase letter (a sentence cut mid-flow — "giving ...
    under 18" — not a heading fragment like "LOWERS COSTS",
    which ends uppercase and must be trimmed, not completed).
    The cut fragment must appear in the body, and the body's
    continuation must reach a sentence end within 200 chars.
    Nothing is invented: the completion is the body's own
    sentence."""
    if not summary or not body_text:
        return None
    if "[…" not in summary and "[...]" not in summary:
        return None
    text = _FEED_FOOTER_RE.sub("", summary)
    text = _TRAILING_EXCERPT_RE.sub("", text).strip()
    if not text:
        return None
    tail = text.rstrip()
    if tail.endswith((".", "!", "?", "”", '"')):
        return None
    if not tail[-1].islower():
        return None
    ends = [m.end() for m in _SENT_END_RE.finditer(text)]
    frag_start = ends[-1] if ends else 0
    fragment = text[frag_start:].strip()
    if len(fragment) < 20:
        return None
    norm_body = " ".join(body_text.split())
    norm_frag = " ".join(fragment.split())
    idx = norm_body.find(norm_frag)
    if idx < 0:
        return None
    rest = norm_body[idx + len(norm_frag):]
    match = re.search(r"[.!?](?=\s+[A-Z0-9\"'\u201c(]|$)", rest)
    if not match or match.end() > 200:
        return None
    full_sentence = norm_body[idx: idx + len(norm_frag) + match.end()]
    return text[:frag_start].rstrip() + " " + full_sentence


def _scrub_one(article_id: int, engine, settings,
               dry_run: bool = False) -> dict:
    """Scrub one article. One session: complete a truncated
    summary from the body, scrub the leak patterns, verify no
    leak survives and Mode R still meets the word gate, re-file
    a misfiled story -> write (unless dry-run). Commits on
    success; a refused article is left exactly as it was."""
    with get_session(engine) as session:
        article = session.get(Article, article_id)
        if article is None:
            return {"article_id": article_id, "outcome": "not_found"}
        if article.processing_status != "published":
            return {"article_id": article_id, "outcome": "skipped",
                    "reason": "not published"}
        title = article.title
        changes = {}
        removed_all: set[str] = set()
        for field in _SCRUB_FIELDS:
            value = getattr(article, field, None)
            if not value:
                continue
            leaks = find_dek_leaks(
                value, title=title if field == "rewrite_text" else None)
            completed_this_field = False
            new_value = value
            if field == "summary":
                completed_value = _complete_truncated_summary(
                    value, article.body_text)
                if completed_value is not None:
                    new_value = completed_value
                    completed_this_field = True
            if not leaks and not completed_this_field:
                continue
            new_value = scrub_dek_leaks(
                new_value, title=title
                if field == "rewrite_text" else None)
            if new_value == value and not completed_this_field:
                continue
            remaining = find_dek_leaks(
                new_value, title=title
                if field == "rewrite_text" else None)
            if remaining:
                return {"article_id": article_id, "title": title,
                        "outcome": "needs_hand_fix",
                        "reason": f"{field} still carries "
                                  f"{remaining} after scrub",
                        "field": field,
                        "leaks": leaks,
                        "cleaned_preview": new_value[:300]}
            changes[field] = {"before": value, "after": new_value,
                              "leaks": leaks,
                              "completed_from_body": completed_this_field}
            removed_all.update(leaks)
        # Section re-file (Phase 38): a story the classifier
        # files wrong, fixed by a manual override — no rule
        # change, no other story affected.
        refiled = None
        target = _SECTION_REFILES.get(article.slug or "")
        if target is not None:
            metadata = session.query(ArticleMetadata).filter(
                ArticleMetadata.article_id == article.id).first()
            current = ((metadata.extra or {}).get("section_override")
                       if metadata is not None else None)
            if current != target:
                refiled = {"from": current, "to": target}
        if not changes and refiled is None:
            return {"article_id": article_id, "outcome": "skipped",
                    "reason": "no dek leaks"}
        # Mode R: the scrub must not drop the rewrite below the
        # sitegen word gate (an excluded article would vanish
        # from the site).
        if (_is_effective_mode_r(article)
                and "rewrite_text" in changes):
            words = _shipped_words(
                changes["rewrite_text"]["after"], title)
            if words < _MODE_R_MIN_WORDS:
                return {"article_id": article_id, "title": title,
                        "outcome": "needs_hand_fix",
                        "reason": f"rewrite would drop to {words} "
                                  f"shipped words (< "
                                  f"{_MODE_R_MIN_WORDS})",
                        "shipped_words": words}
        if dry_run:
            return {"article_id": article_id, "title": title,
                    "outcome": "would_scrub",
                    "mode": article.content_mode,
                    "fields": {f: {"leaks": c["leaks"],
                                   "completed_from_body":
                                       c["completed_from_body"],
                                   "before": c["before"][:300],
                                   "after": c["after"][:300]}
                               for f, c in changes.items()},
                    "refile": refiled,
                    "leaks": sorted(removed_all)}
        for field, change in changes.items():
            setattr(article, field, change["after"])
        if refiled is not None:
            metadata = session.query(ArticleMetadata).filter(
                ArticleMetadata.article_id == article.id).first()
            if metadata is None:
                metadata = ArticleMetadata(article_id=article.id)
                session.add(metadata)
            extra = dict(metadata.extra or {})
            extra["section_override"] = refiled["to"]
            metadata.extra = extra
        session.flush()
        return {"article_id": article_id, "title": title,
                "outcome": "scrubbed",
                "mode": article.content_mode,
                "fields": {f: {"leaks": c["leaks"],
                               "completed_from_body":
                                   c["completed_from_body"]}
                           for f, c in changes.items()},
                "refile": refiled,
                "leaks": sorted(removed_all)}


def scrub(db_path: Path, *, limit: int | None = None,
          article_id: int | None = None,
          dry_run: bool = False) -> dict:
    """Run the scrub. Returns the JSON summary dict."""
    settings = load_settings()
    run_migrations(db_path)
    engine = get_engine(settings, db_path=db_path)
    try:
        if article_id is not None:
            article_ids = [article_id]
        else:
            with get_session(engine) as session:
                rows = (session.query(Article.id)
                        .filter(Article.processing_status == "published")
                        .order_by(Article.id.asc()))
                if limit is not None:
                    rows = rows.limit(limit)
                article_ids = [row[0] for row in rows.all()]
        results = [_scrub_one(aid, engine, settings, dry_run=dry_run)
                   for aid in article_ids]
    finally:
        engine.dispose()
    return {
        "scrubbed": sum(1 for r in results
                        if r["outcome"] == "scrubbed"),
        "would_scrub": sum(1 for r in results
                           if r["outcome"] == "would_scrub"),
        "skipped": sum(1 for r in results
                       if r["outcome"] == "skipped"),
        "needs_hand_fix": sum(1 for r in results
                              if r["outcome"] == "needs_hand_fix"),
        "not_found": sum(1 for r in results
                         if r["outcome"] == "not_found"),
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Scrub dek leaks (feed footers, rewriter "
                    "preambles) out of published articles "
                    "(owner order 2026-12-02). Titles are never "
                    "touched.")
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite DB path (default: ANE_DB_PATH / "
                             "data/ane.db)")
    parser.add_argument("--limit", type=int, default=None,
                        help="Max published articles per run")
    parser.add_argument("--article-id", type=int, default=None,
                        help="Scrub one article by id")
    parser.add_argument("--dry-run", action="store_true",
                        help="Report what would be scrubbed; write "
                             "nothing")
    args = parser.parse_args(argv)
    settings = load_settings()
    db_path = _resolve_db(args.db, settings)
    prod_db = (REPO_ROOT / "data" / "ane.db").resolve()
    if (db_path == prod_db
            and os.environ.get(ALLOW_PROD_ENV) != "1"):
        print(f"REFUSED: {db_path} is the repo's production DB. "
              f"Run against a COPY (e.g. /tmp/ane-copy.db), or set "
              f"{ALLOW_PROD_ENV}=1.",
              file=sys.stderr)
        return 2
    try:
        summary = scrub(db_path, limit=args.limit,
                        article_id=args.article_id,
                        dry_run=args.dry_run)
    except Exception as exc:  # noqa: BLE001 - a crash is exit 1
        print(f"scrub crashed: {exc!r}", file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
