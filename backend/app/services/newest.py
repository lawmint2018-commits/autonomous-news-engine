"""Newest-only rule (owner order 2026-12-01).

The site keeps ONLY the newest articles: everything from
2026-12-01 00:00 PKT onwards. Older articles are never published,
never rewritten, never rescued — and are retired (rejected) if they
somehow get in. The backlog must not re-accumulate.

The cutoff is 2026-12-01 00:00 PKT, i.e. 2026-11-30T19:00:00Z.
PKT midnight, not UTC midnight: the freshest stories (e.g.
21:00Z 30 Nov = 02:00 PKT 1 Dec) are TODAY for the owner and must
be kept.

An article's effective date is its SOURCE-stated publication date
when the feed carried one, else its ingest (first-seen) time:

* ``original_published_at`` — set at publish from the source date
  (``publishing_engine._publish`` preserves it when it overwrites
  ``published_at`` with the go-live time). Present on published
  articles whose source date was parsed.
* ``published_at`` — the source date on UNPUBLISHED articles (not
  yet overwritten); on published articles it is the go-live time
  and must NOT be used as the source date.
* ``discovered_at`` / ``created_at`` — ingest time, the fallback
  for dateless items (feeds that carry no date at all).

All timestamps are naive UTC in this codebase (SQLite stores naive
datetimes); the cutoff is naive UTC for direct comparison.
"""

from __future__ import annotations

from datetime import datetime

#: Keep articles from 2026-12-01 00:00 PKT onwards.
NEWEST_ONLY_CUTOFF = datetime(2026, 11, 30, 19, 0, 0)


def effective_date(article) -> datetime | None:
    """The article's age basis: source date if known, else ingest.

    ``article`` is an ``Article`` row (duck-typed: only the date
    fields are read, so tests can pass a stub).
    """
    original = getattr(article, "original_published_at", None)
    if original is not None:
        return original
    if getattr(article, "processing_status", None) != "published":
        published = getattr(article, "published_at", None)
        if published is not None:
            return published
    return (getattr(article, "discovered_at", None)
            or getattr(article, "created_at", None))


def is_too_old(article) -> bool:
    """True when the article predates the newest-only cutoff.

    A dateless article has no date to compare: its effective date
    is its ingest time (see :func:`effective_date`), so it is old
    only when it was first seen before the cutoff. An article with
    no date at all (never happens for a real row) is not old.
    """
    date = effective_date(article)
    if date is None:
        return False
    return date < NEWEST_ONLY_CUTOFF
