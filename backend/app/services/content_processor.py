"""Mode C independent summary writer (Phase 10, spec section 12).

A Mode C article may never publish the publisher's text. Its page
carries an *independent summary*: original-wording factual prose
built ONLY from verified stored facts — the headline, the feed
description, the publication date, the source name, the category,
and entities present in ``article_metadata`` (author, tags,
keywords, feed categories, entities). No external calls, no AI, no
paid service: the writer is template-based and runs entirely
offline against the database.

Rules enforced here (not just documented):

* **No verbatim copying.** No sentence from the source description
  is ever copied. The summary is assembled from fixed templates
  whose only variable parts are stored facts, and a 9-word
  n-gram checker (:func:`has_verbatim_overlap`) runs over the
  finished summary: if any 9-word sequence in the summary appears
  verbatim in the source description, the summary is refused
  (``summary_rejected``) and nothing is stored.
* **No invented facts.** Every non-glue token in the summary comes
  from a stored fact. Quotations, statistics, names and details
  not in the stored facts are never introduced — the templates
  contain no numbers except the stored publication date, and no
  quotation marks at all. The full list of permitted glue words
  is :data:`GLUE_WORDS`; anything else in the output must be a
  token of a stored fact (tests assert this with a token check).
* **Thin facts are refused, never padded.** If the stored facts
  cannot support at least 2 honest sentences and 40 words, the
  writer returns ``insufficient_facts`` and the article stays in
  review (``summary_status`` stays ``pending``). No invented
  context is added to reach the word count.

On success the summary is stored in
``article_metadata.extra["independent_summary"]`` (and mirrored in
``extraction_evidence``), ``summary_status`` is set to ``"ready"``
in both places (the exact locations the Phase 8 publisher reads),
an ``article_versions`` row notes the summary creation, and the
result ``{"status": "ready", "words": n}`` is returned. The stored
text itself starts with no false attribution: it states the source
reported the development and that the full account remains with
the original publisher; the publisher labels it "Independent
summary" on the page (Phase 8 sitegen).

CLI::

    python -m backend.app.services.content_processor \\
        --article-id <id> --db <path>
    python -m backend.app.services.content_processor \\
        --pending [--limit N] --db <path>

``--pending`` processes Mode C articles whose ``summary_status``
is ``pending`` (oldest discovered first), bounded by ``--limit``
(default 10 per run). The caller owns the transaction inside
:func:`write_independent_summary` (flush, never commit); the CLI
commits per article through its session.
"""

from __future__ import annotations

import argparse
import json
import re
from datetime import datetime
from pathlib import Path

from sqlalchemy.orm import Session, object_session

from backend.app.config import Settings, load_settings
from backend.app.database import get_engine, get_session
from backend.app.migrate import migrate as run_migrations
from backend.app.models import (
    Article,
    ArticleMetadata,
    ArticleVersion,
    Source,
)

#: Minimum words for a stored independent summary.
MIN_SUMMARY_WORDS = 40

#: N-gram length for the verbatim-overlap checker: any run of this
#: many consecutive words shared with the source description is a
#: refusal, never a stored summary.
OVERLAP_NGRAM = 9

#: The ONLY non-fact words the templates may use. Every other word
#: in a generated summary must be a token of a stored fact
#: (headline, source name, category, date parts, author, entities,
#: keywords, feed categories). Keep this list in sync with the
#: templates in :func:`_build_summary` — a word used by a template
#: but missing here breaks the token check in the Phase 10 tests.
GLUE_WORDS = frozenset("""
    a account an and appeared as at by coverage credited development
    filed following full held in is it item names of on original
    publisher remains report reported short story supplied tagged
    the to under with
    """.split())

#: Month names (date parts of a stored publication date are facts).
_MONTHS = ("January", "February", "March", "April", "May", "June",
           "July", "August", "September", "October", "November",
           "December")

_WORD_RE = re.compile(r"[a-z0-9]+")
_PUNCT_RE = re.compile(r"[^\w\s]")


def _tokens(text: str | None) -> list[str]:
    """Lower-cased word tokens (letters/digits only)."""
    if not text:
        return []
    return _WORD_RE.findall(text.lower())


def _ngrams(tokens: list[str], n: int) -> set[tuple[str, ...]]:
    return {tuple(tokens[i:i + n]) for i in range(len(tokens) - n + 1)}


def has_verbatim_overlap(summary: str, description: str | None,
                         n: int = OVERLAP_NGRAM) -> bool:
    """True when any ``n``-word sequence in ``summary`` appears
    verbatim (case-insensitive, punctuation-insensitive) in
    ``description``. An empty description can never overlap."""
    summary_tokens = _tokens(summary)
    description_tokens = _tokens(description)
    if len(summary_tokens) < n or len(description_tokens) < n:
        return False
    return bool(_ngrams(summary_tokens, n)
                & _ngrams(description_tokens, n))


def _clean_fact_text(text: str | None) -> str:
    """A stored-fact string, tag-stripped and whitespace-collapsed,
    with a trailing full stop removed (the template supplies its
    own sentence punctuation)."""
    if not text:
        return ""
    text = re.sub(r"<[^>]*>", "", str(text))
    text = " ".join(text.split()).strip()
    return text.rstrip(".").strip()


def _fact_tokens(article: Article, source: Source | None,
                 metadata: ArticleMetadata | None) -> set[str]:
    """Every token a summary may legitimately contain that is not
    glue: tokens of all stored facts, plus the parts of the stored
    publication date (day number, month name, year)."""
    tokens: set[str] = set()
    tokens.update(_tokens(article.title))
    tokens.update(_tokens(article.summary))
    if source is not None:
        tokens.update(_tokens(source.name))
        tokens.update(_tokens(source.category))
    if metadata is not None:
        tokens.update(_tokens(metadata.author))
        for kw in metadata.keywords or []:
            tokens.update(_tokens(str(kw)))
        extra = metadata.extra or {}
        for key in ("entities", "categories"):
            for item in extra.get(key) or []:
                if isinstance(item, dict):
                    tokens.update(_tokens(
                        item.get("text") or item.get("name") or ""))
                else:
                    tokens.update(_tokens(str(item)))
    date = article.published_at or article.original_published_at
    if date is not None:
        tokens.add(str(date.day))
        tokens.add(_MONTHS[date.month - 1].lower())
        tokens.add(str(date.year))
    return tokens


def _entity_names(metadata: ArticleMetadata | None) -> list[str]:
    """Entity strings from ``article_metadata.extra["entities"]``,
    cleaned. Accepts plain strings or ``{"text": ...}`` /
    ``{"name": ...}`` dicts; anything else is skipped, never
    invented."""
    if metadata is None:
        return []
    names: list[str] = []
    for item in (metadata.extra or {}).get("entities") or []:
        if isinstance(item, dict):
            raw = item.get("text") or item.get("name") or ""
        else:
            raw = str(item)
        cleaned = _clean_fact_text(raw)
        if cleaned and cleaned not in names:
            names.append(cleaned)
    return names


def _join_list(names: list[str]) -> str:
    """'A', 'A and B', 'A, B and C' — commas and 'and' only."""
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]} and {names[1]}"
    return ", ".join(names[:-1]) + f" and {names[-1]}"


def _fmt_date(date: datetime | None) -> str | None:
    """'29 November 2026' — day, month name, year of the stored
    publication date. None when no date is stored."""
    if date is None:
        return None
    return f"{date.day} {_MONTHS[date.month - 1]} {date.year}"


def _build_summary(article: Article, source: Source | None,
                   metadata: ArticleMetadata | None) -> str | None:
    """Assemble the summary from templates + stored facts only.

    Returns the summary text, or None when the stored facts cannot
    support at least 40 honest words (the caller then refuses with
    ``insufficient_facts``). Sentences are added only when their
    facts exist; the two filler sentences (date restatement /
    description-presence) are used only to reach the 40-word floor
    and only when their fact exists.
    """
    headline = _clean_fact_text(article.title)
    source_name = _clean_fact_text(source.name) if source else ""
    if not headline or not source_name:
        return None
    date_str = _fmt_date(article.published_at
                         or article.original_published_at)
    category = _clean_fact_text(source.category) if source else ""
    author = _clean_fact_text(metadata.author) if metadata else ""
    entities = _entity_names(metadata)
    keywords = []
    if metadata is not None:
        for kw in metadata.keywords or []:
            cleaned = _clean_fact_text(str(kw))
            if cleaned and cleaned not in keywords:
                keywords.append(cleaned)

    sentences: list[str] = []
    if date_str:
        sentences.append(
            f"On {date_str}, {source_name} reported the following "
            f"development: {headline}.")
    else:
        sentences.append(
            f"{source_name} reported the following development: "
            f"{headline}.")
    if category:
        sentences.append(
            f"The story is filed under {category} coverage.")
    if entities:
        sentences.append(f"The report names {_join_list(entities)}.")
    if author:
        sentences.append(f"The report is credited to {author}.")
    if keywords:
        sentences.append(f"The report is tagged {_join_list(keywords)}.")
    sentences.append(
        f"The full account remains with {source_name}, the original "
        f"publisher of the story.")
    text = " ".join(sentences)
    if len(text.split()) >= MIN_SUMMARY_WORDS:
        return text
    # Honest fillers, only when their fact exists — never invented
    # context. Date restatement first, then description-presence.
    fillers: list[str] = []
    if date_str:
        fillers.append(f"The item appeared on {date_str}.")
    if article.summary and article.summary.strip():
        fillers.append(
            "A short description supplied with the item is held "
            "with the story.")
    for filler in fillers:
        text = f"{text} {filler}"
        if len(text.split()) >= MIN_SUMMARY_WORDS:
            return text
    return None


def _record_status(article: Article, metadata: ArticleMetadata | None,
                   status: str, summary: str | None = None,
                   reason: str | None = None) -> None:
    """Record a summary status in both places the publisher reads
    (``extraction_evidence`` and ``article_metadata.extra``)."""
    evidence = dict(article.extraction_evidence or {})
    evidence["summary_status"] = status
    if summary is not None:
        evidence["independent_summary"] = summary
    if reason is not None:
        evidence["summary_rejection_reason"] = reason
    article.extraction_evidence = evidence
    if metadata is not None:
        extra = dict(metadata.extra or {})
        extra["summary_status"] = status
        if summary is not None:
            extra["independent_summary"] = summary
        if reason is not None:
            extra["summary_rejection_reason"] = reason
        metadata.extra = extra


def _next_version_number(article: Article, session: Session) -> int:
    session.flush()  # autoflush=False: see permission_manager.
    latest = (session.query(ArticleVersion)
              .filter(ArticleVersion.article_id == article.id)
              .order_by(ArticleVersion.version_number.desc()).first())
    return (latest.version_number + 1) if latest is not None else 1


def _session_for(article: Article, session: Session | None) -> Session:
    session = session or object_session(article)
    if session is None:
        raise ValueError("write_independent_summary needs a session: "
                         "pass one or use an article attached to a session")
    return session


# ---------------------------------------------------------------------------
# Summary writer
# ---------------------------------------------------------------------------

def write_independent_summary(article: Article,
                              session: Session | None = None,
                              settings: Settings | None = None) -> dict:
    """Write an independent summary for one Mode C article.

    Flushes; the caller commits. Returns one of::

        {"status": "ready", "words": n, "article_id": id}
        {"status": "ready", "words": n, "article_id": id,
         "already": True}                     # summary already stored
        {"status": "insufficient_facts", "reason": ...}
        {"status": "summary_rejected", "reason": "verbatim_overlap"}
        {"status": "refused", "reason": "not_mode_c"}

    A refusal never stores a summary and never changes the
    article's processing status — the article stays in review.
    """
    settings = settings or load_settings()
    session = _session_for(article, session)
    session.flush()
    if article.content_mode != "C":
        return {"status": "refused", "reason": "not_mode_c",
                "article_id": article.id, "mode": article.content_mode}
    source = session.get(Source, article.source_id)
    metadata = (session.query(ArticleMetadata)
                .filter(ArticleMetadata.article_id == article.id).first())
    if metadata is None:
        metadata = ArticleMetadata(article_id=article.id, extra={})
        session.add(metadata)
        session.flush()

    # Idempotency: a stored ready summary is returned, not rewritten.
    existing = (metadata.extra or {}).get("independent_summary")
    evidence = article.extraction_evidence or {}
    if (isinstance(existing, str) and existing.strip()
            and evidence.get("summary_status") == "ready"):
        return {"status": "ready", "words": len(existing.split()),
                "article_id": article.id, "already": True}

    summary = _build_summary(article, source, metadata)
    if summary is None:
        reason = ("stored facts too thin to write an honest summary "
                  "of at least 40 words in 2 sentences")
        _record_status(article, metadata, "pending", reason=reason)
        session.flush()
        return {"status": "insufficient_facts", "reason": reason,
                "article_id": article.id}

    if has_verbatim_overlap(summary, article.summary):
        reason = ("a 9-word sequence in the summary appears verbatim "
                  "in the source description")
        _record_status(article, metadata, "rejected", reason=reason)
        session.flush()
        return {"status": "summary_rejected", "reason": reason,
                "article_id": article.id}

    words = len(summary.split())
    _record_status(article, metadata, "ready", summary=summary)
    version = ArticleVersion(
        article_id=article.id,
        version_number=_next_version_number(article, session),
        body_text=summary,
        word_count=words,
        extractor="independent_summary",
        extraction_evidence={"summary": True,
                             "summary_status": "ready",
                             "words": words},
    )
    session.add(version)
    session.flush()
    return {"status": "ready", "words": words, "article_id": article.id}


def pending_mode_c_articles(session: Session, limit: int = 10) -> list[Article]:
    """Mode C articles whose summary status is ``pending``, oldest
    discovered first, bounded by ``limit``. The status is read the
    same way the publisher reads it (evidence first, then metadata
    extra); articles with no recorded status are treated as
    pending when they are Mode C and have never had a summary
    written — a Mode C row is pending by construction (Phase 5)."""
    rows = (session.query(Article)
            .filter(Article.content_mode == "C")
            .order_by(Article.discovered_at.asc(), Article.id.asc())
            .all())
    pending: list[Article] = []
    for article in rows:
        evidence = article.extraction_evidence or {}
        status = evidence.get("summary_status")
        if not isinstance(status, str) or not status:
            metadata = (session.query(ArticleMetadata)
                        .filter(ArticleMetadata.article_id == article.id)
                        .first())
            status = (metadata.extra or {}).get("summary_status") \
                if metadata is not None else None
        if status in (None, "pending"):
            pending.append(article)
        if len(pending) >= limit:
            break
    return pending


def process_pending(db_path: Path, *, limit: int = 10,
                    settings: Settings | None = None) -> dict:
    """Process pending Mode C articles on ``db_path`` (one committed
    session per article, so one refusal never loses another's
    summary). Returns a summary dict of per-article results."""
    settings = settings or load_settings()
    engine = get_engine(settings, db_path=db_path)
    results: list[dict] = []
    try:
        with get_session(engine) as session:
            article_ids = [a.id for a in pending_mode_c_articles(
                session, limit=limit)]
        for article_id in article_ids:
            with get_session(engine) as session:
                article = session.get(Article, article_id)
                if article is None:
                    continue
                results.append(write_independent_summary(
                    article, session, settings=settings))
    finally:
        engine.dispose()
    return {"processed": len(results),
            "ready": sum(1 for r in results if r["status"] == "ready"),
            "insufficient_facts": sum(
                1 for r in results if r["status"] == "insufficient_facts"),
            "summary_rejected": sum(
                1 for r in results if r["status"] == "summary_rejected"),
            "refused": sum(
                1 for r in results if r["status"] == "refused"),
            "results": results}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    """``python -m backend.app.services.content_processor
    --article-id <id> --db <path>`` or ``--pending [--limit N]
    --db <path>``. Prints the result as JSON.

    Exit 0: the article is ready (or the pending run completed).
    Exit 1: the article was refused (thin facts / verbatim overlap
    / wrong mode). Exit 2: the article was not found.
    """
    parser = argparse.ArgumentParser(
        description="Write an independent summary for a Mode C "
                    "article (Phase 10).")
    parser.add_argument("--article-id", type=int, default=None,
                        help="articles.id to summarise")
    parser.add_argument("--pending", action="store_true",
                        help="process all pending Mode C articles")
    parser.add_argument("--limit", type=int, default=10,
                        help="max pending articles per run (default 10)")
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite DB path (default: ANE_DB_PATH / data/ane.db)")
    args = parser.parse_args(argv)
    if args.article_id is None and not args.pending:
        parser.error("give --article-id <id> or --pending")
    if args.article_id is not None and args.pending:
        parser.error("give exactly one of --article-id and --pending")
    # Phase 11: the id comes from the command line — validate it
    # before it reaches a query (exit 2 on an invalid id).
    if args.article_id is not None:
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
    if args.pending:
        summary = process_pending(db_path, limit=args.limit,
                                  settings=settings)
        print(json.dumps(summary, indent=2, default=str))
        return 0
    engine = get_engine(settings, db_path=db_path)
    try:
        with get_session(engine) as session:
            article = session.get(Article, args.article_id)
            if article is None:
                print(json.dumps(
                    {"status": "not_found", "article_id": args.article_id,
                     "error": "no article with that id"}, indent=2))
                return 2
            result = write_independent_summary(article, session,
                                               settings=settings)
            print(json.dumps(result, indent=2, default=str))
            return 0 if result["status"] == "ready" else 1
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
