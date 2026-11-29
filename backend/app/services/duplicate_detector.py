"""Exact and near-duplicate detection for the Autonomous News Engine
(Phase 4, spec sections 10 and 14).

Two layers, with deliberately different powers:

* **Exact duplicates** (:func:`find_exact`) — the same article seen
  again (same canonical URL, same fingerprint, same normalised URL, or
  the same publisher article ID). An exact duplicate is never
  inserted twice; discovery returns the existing row. This is a hard
  rule, enforced by the database UNIQUE constraints as a backstop.

* **Near duplicates** (:func:`find_near_duplicates`) — *different*
  articles that are probably about the same event: headline Jaccard
  similarity at or above the threshold, published within 48 hours of
  each other, from different sources. A near-duplicate score NEVER
  auto-deletes or auto-merges an article. It only records a candidate
  link (a story group via :mod:`backend.app.services.story_grouper`)
  or flags the pair for review. Both articles stay in the database,
  each under its own publisher, with its own URL.

Thresholds (see PHASE4-REPORT.md §3 for the reasoning):

* Cross-source (different publishers): Jaccard >= 0.75.
* Same source: Jaccard >= 0.90 — the same outlet re-reporting its own
  story with a tweaked headline is common (updates, corrections), and
  must not be mistaken for a new event; same-source pairs are
  reported as candidates for review, never grouped into a story.
* Time window: 48 hours on the effective publication time
  (``published_at`` when the source states one, else
  ``discovered_at``). Two similar headlines a week apart are a
  recurring topic, not the same event.

All functions are read-only except :func:`check_and_link`, which
writes only story rows / story links (never deletes or merges
articles). No network access anywhere.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.app.models import Article, ArticleMetadata
from backend.app.services.fingerprints import (
    headline_tokens,
    jaccard_similarity,
)

# ---------------------------------------------------------------------------
# Thresholds
# ---------------------------------------------------------------------------

#: Headline Jaccard at/above which two articles from DIFFERENT sources,
#: published within the window, are near-duplicate candidates.
NEAR_DUPLICATE_JACCARD = 0.75

#: Headline Jaccard at/above which two articles from the SAME source are
#: candidates (flagged for review only — never story-grouped).
SAME_SOURCE_JACCARD = 0.90

#: Near-duplicate time window, in hours, on the effective publication
#: time (published_at, else discovered_at).
NEAR_DUPLICATE_WINDOW_HOURS = 48


# ---------------------------------------------------------------------------
# Field access (accepts an Article, a FeedItem, or a plain dict)
# ---------------------------------------------------------------------------

def _field(article: Any, name: str, default: Any = None) -> Any:
    if isinstance(article, dict):
        return article.get(name, default)
    return getattr(article, name, default)


def _effective_time(article: Any, now: datetime | None = None) -> datetime | None:
    """Publication time when stated, else discovery time, else ``now``."""
    published = _field(article, "published_at")
    if published is not None:
        return published
    discovered = _field(article, "discovered_at")
    if discovered is not None:
        return discovered
    return now


def _coerce_naive(dt: datetime | None) -> datetime | None:
    """SQLite stores naive UTC; drop tzinfo for comparisons."""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        from datetime import timezone
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


# ---------------------------------------------------------------------------
# Exact duplicates
# ---------------------------------------------------------------------------

def find_exact(article: Any, session: Session) -> Article | None:
    """Return the stored article that IS ``article``, or None.

    Checks in order; the first hit wins:

    1. ``(source_id, canonical_url)`` — the database identity key.
    2. ``fingerprint`` — the exact fingerprint (UNIQUE column).
    3. ``normalized_url`` — the same story under any source (e.g. a
       wire story carried by two outlets under the same canonical URL
       is the same article, even though the (source_id, canonical_url)
       key would allow a second row).
    4. Publisher article ID (feed ``guid``) — matched against the
       ``guid`` stored in ``article_metadata.extra`` by discovery.
       Only consulted when the guid is present and is not itself a URL
       (a URL guid is already covered by check 3).

    ``article`` may be a persistent or transient :class:`Article`, a
    feed item, or a dict with the ``source_id`` / ``canonical_url`` /
    ``normalized_url`` / ``fingerprint`` / ``guid`` keys.
    """
    source_id = _field(article, "source_id")
    canonical_url = _field(article, "canonical_url")
    normalized_url = _field(article, "normalized_url") or canonical_url
    fingerprint = _field(article, "fingerprint")
    guid = _field(article, "guid")

    if source_id is not None and canonical_url:
        found = (
            session.query(Article)
            .filter(Article.source_id == source_id,
                    Article.canonical_url == canonical_url)
            .first()
        )
        if found is not None:
            return found
    if fingerprint:
        found = (
            session.query(Article)
            .filter(Article.fingerprint == fingerprint)
            .first()
        )
        if found is not None:
            return found
    if normalized_url:
        found = (
            session.query(Article)
            .filter(Article.normalized_url == normalized_url)
            .first()
        )
        if found is not None:
            return found
    if guid and not str(guid).startswith(("http://", "https://")):
        found = (
            session.query(Article)
            .join(ArticleMetadata,
                  ArticleMetadata.article_id == Article.id)
            .filter(func.json_extract(ArticleMetadata.extra, "$.guid") == guid)
            .first()
        )
        if found is not None:
            return found
    return None


# ---------------------------------------------------------------------------
# Near duplicates
# ---------------------------------------------------------------------------

def find_near_duplicates(article: Any, session: Session, *,
                         window_hours: int = NEAR_DUPLICATE_WINDOW_HOURS,
                         cross_source_threshold: float = NEAR_DUPLICATE_JACCARD,
                         same_source_threshold: float = SAME_SOURCE_JACCARD,
                         now: datetime | None = None) -> list[dict]:
    """Find stored articles that are probably about the same event as
    ``article`` — without deleting, merging or modifying anything.

    A stored article is a candidate when ALL of these hold:

    * its effective time (published_at, else discovered_at) is within
      ``window_hours`` of ``article``'s effective time;
    * it shares at least one significant headline token with
      ``article`` (beyond stopwords);
    * its headline Jaccard similarity is >= ``cross_source_threshold``
      (different source) or >= ``same_source_threshold`` (same source).

    Exact duplicates (same fingerprint / canonical / normalised URL)
    are excluded — they belong to :func:`find_exact`, not here.

    Returns a list of dicts, best score first::

        {"article": Article, "score": float,
         "shared_tokens": [str, ...], "same_source": bool,
         "threshold": float}

    ``same_source`` candidates are included so a human (or a later
    review step) can see them; only cross-source candidates are ever
    story-grouped (see ``story_grouper``).
    """
    ref_time = _coerce_naive(_effective_time(article, now))
    if ref_time is None:
        return []
    window = timedelta(hours=window_hours)
    tokens = headline_tokens(_field(article, "title") or "")
    if not tokens:
        return []
    source_id = _field(article, "source_id")
    fingerprint = _field(article, "fingerprint")
    canonical_url = _field(article, "canonical_url")
    normalized_url = _field(article, "normalized_url") or canonical_url
    own_id = _field(article, "id")

    earliest = ref_time - window
    latest = ref_time + window
    # Coarse DB-side filter on either timestamp column, then an exact
    # effective-time check in Python (a row may carry only one of them).
    candidates = (
        session.query(Article)
        .filter(
            ((Article.published_at >= earliest)
             & (Article.published_at <= latest))
            | ((Article.discovered_at >= earliest)
               & (Article.discovered_at <= latest))
        )
        .all()
    )
    results: list[dict] = []
    for other in candidates:
        if own_id is not None and other.id == own_id:
            continue
        if fingerprint and other.fingerprint == fingerprint:
            continue  # exact duplicate, not a near one
        if canonical_url and other.canonical_url == canonical_url:
            continue
        if normalized_url and other.normalized_url == normalized_url:
            continue
        other_time = _coerce_naive(_effective_time(other))
        if other_time is None or abs(other_time - ref_time) > window:
            continue
        other_tokens = headline_tokens(other.title or "")
        shared = tokens & other_tokens
        if not shared:
            continue
        score = jaccard_similarity(tokens, other_tokens)
        same_source = source_id is not None and other.source_id == source_id
        threshold = (same_source_threshold if same_source
                     else cross_source_threshold)
        if score >= threshold:
            results.append({
                "article": other,
                "score": score,
                "shared_tokens": sorted(shared),
                "same_source": same_source,
                "threshold": threshold,
            })
    results.sort(key=lambda r: r["score"], reverse=True)
    return results


# ---------------------------------------------------------------------------
# Combined check (used by discovery)
# ---------------------------------------------------------------------------

def check_and_link(article: Article, session: Session, *,
                   window_hours: int = NEAR_DUPLICATE_WINDOW_HOURS,
                   now: datetime | None = None) -> dict:
    """Exact check first, then near-duplicate story grouping.

    ``article`` must already be persistent (inserted + flushed by the
    caller — discovery does this) so story links can reference its id.

    Returns a dict::

        {"outcome": "exact_duplicate" | "new" | "near_duplicate_linked",
         "article": Article,            # the existing row on exact hit,
                                        # else the article passed in
         "existing": Article | None,    # the exact duplicate, if any
         "story": Story | None,         # the story group, if one was
                                        # created or reused
         "candidates": [...]}           # near-duplicate candidates found

    On an exact hit nothing is written. On a near hit both articles are
    KEPT — the story group only links them; nothing is deleted and
    nothing is merged. When there is no exact hit and no near hit the
    outcome is ``"new"`` and nothing is written.
    """
    # Local import: story_grouper imports this module, so a top-level
    # import would be circular.
    from backend.app.services import story_grouper

    if _field(article, "id") is None:
        raise ValueError(
            "check_and_link requires a persistent article (insert + "
            "flush it first); got a transient article with no id")
    existing = find_exact(article, session)
    # find_exact returns the article itself when it is already stored;
    # that is not a duplicate of anything else.
    if existing is not None and existing.id != article.id:
        return {"outcome": "exact_duplicate", "article": existing,
                "existing": existing, "story": None, "candidates": []}
    candidates = find_near_duplicates(article, session,
                                      window_hours=window_hours, now=now)
    story = story_grouper.group_article(article, session,
                                        candidates=candidates, now=now)
    outcome = "near_duplicate_linked" if story is not None else "new"
    return {"outcome": outcome, "article": article, "existing": None,
            "story": story, "candidates": candidates}
