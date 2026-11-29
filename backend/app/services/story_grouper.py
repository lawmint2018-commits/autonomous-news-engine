"""Multi-publisher event grouping for the Autonomous News Engine
(Phase 4, spec section 14).

When two or more articles from DIFFERENT publishers are near-duplicates
— same event, per the thresholds in
:mod:`backend.app.services.duplicate_detector` — they are linked
through a ``stories`` row. The story is a *view* over the articles,
not a merged article:

* The story title comes from the earliest article's headline
  (earliest by effective publication time).
* Each article keeps its own publisher, its own original URL and its
  own row; the link in ``story_articles`` records position and which
  member is primary (the earliest).
* One publisher's report is NEVER presented as another's: coverage
  (:func:`get_story_coverage`) always names the publisher of each
  member article.

Grouping requires ALL of: the time window, the similarity threshold,
and at least one shared significant token beyond stopwords (the
near-duplicate check enforces all three). Similar headlines alone
never group articles. Same-source pairs are never grouped — a story
is, by definition, multi-publisher; same-source high-similarity pairs
are review candidates only (see ``duplicate_detector``).

A near-duplicate score never deletes or merges anything: grouping
only ADDS a story row and ``story_articles`` links.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from backend.app.models import Article, Source, Story, StoryArticle
from backend.app.services.duplicate_detector import (
    NEAR_DUPLICATE_WINDOW_HOURS,
    find_near_duplicates,
)

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _effective_time(article: Article) -> datetime | None:
    """Publication time when stated, else discovery time."""
    if article.published_at is not None:
        return article.published_at
    return article.discovered_at


def _story_slug(title: str, seed: str) -> str:
    """URL slug for a story: slugified earliest headline plus a short
    hash so two different events with the same headline shape cannot
    collide on the UNIQUE slug."""
    slug = _SLUG_RE.sub("-", title.lower()).strip("-")[:100].strip("-")
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8]
    return f"{slug}-{digest}" if slug else f"story-{digest}"


def _members_of(session: Session, story: Story) -> list[Article]:
    """Articles already linked to ``story``, earliest first."""
    links = (
        session.query(StoryArticle)
        .filter(StoryArticle.story_id == story.id)
        .order_by(StoryArticle.position)
        .all()
    )
    articles = []
    for link in links:
        article = session.get(Article, link.article_id)
        if article is not None:
            articles.append(article)
    return articles


def _refresh_story(session: Session, story: Story,
                   now: datetime | None = None) -> Story:
    """Recompute a story's title / first_seen / last_seen / positions
    from its current members. Title and primary come from the earliest
    member (by effective time, then id)."""
    now = now or _utcnow_naive()
    members = _members_of(session, story)
    if not members:
        return story
    keyed = sorted(
        members,
        key=lambda a: (_effective_time(a) or a.discovered_at or now, a.id),
    )
    earliest = keyed[0]
    times = [_effective_time(a) for a in members]
    times = [t for t in times if t is not None]
    story.title = earliest.title or "(untitled)"
    story.first_seen = min(times) if times else None
    story.last_seen = max(times) if times else None
    story.updated_at = now
    for position, member in enumerate(keyed):
        link = (
            session.query(StoryArticle)
            .filter(StoryArticle.story_id == story.id,
                    StoryArticle.article_id == member.id)
            .first()
        )
        if link is not None:
            link.position = position
            link.is_primary = member.id == earliest.id
    session.flush()
    return story


def group_article(article: Article, session: Session, *,
                  candidates: list[dict] | None = None,
                  window_hours: int = NEAR_DUPLICATE_WINDOW_HOURS,
                  now: datetime | None = None) -> Story | None:
    """Group ``article`` with cross-source near-duplicates, if any.

    ``article`` must already be persistent (inserted + flushed).
    ``candidates`` may be a precomputed
    :func:`duplicate_detector.find_near_duplicates` result; when
    omitted it is computed here.

    Returns the story created or reused, or None when no cross-source
    near-duplicate exists (the common case — most articles are not
    part of a multi-publisher event). An existing story is reused when
    any group member already belongs to one; otherwise a new story is
    created with its title from the earliest member's headline.
    """
    now = now or _utcnow_naive()
    if candidates is None:
        candidates = find_near_duplicates(article, session,
                                          window_hours=window_hours, now=now)
    cross_source = [c for c in candidates if not c["same_source"]]
    if not cross_source:
        return None
    members: list[Article] = [article]
    seen_ids = {article.id}
    for candidate in cross_source:
        other = candidate["article"]
        if other.id not in seen_ids:
            members.append(other)
            seen_ids.add(other.id)

    # Reuse a story any member already belongs to. If members span
    # more than one story, the groups are about the same event, so
    # merge them: keep the largest story (ties: lowest id), move every
    # member link into it, and delete stories left empty. One article
    # belongs to at most one story.
    story_ids: dict[int, int] = {}  # story_id -> member count
    for member in members:
        link = (
            session.query(StoryArticle)
            .filter(StoryArticle.article_id == member.id)
            .first()
        )
        if link is not None:
            story_ids[link.story_id] = (
                session.query(StoryArticle)
                .filter(StoryArticle.story_id == link.story_id)
                .count()
            )
    if story_ids:
        survivor_id = sorted(
            story_ids.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        story = session.get(Story, survivor_id)
        for other_id in story_ids:
            if other_id == survivor_id:
                continue
            for link in (
                session.query(StoryArticle)
                .filter(StoryArticle.story_id == other_id)
                .all()
            ):
                moved = (
                    session.query(StoryArticle)
                    .filter(StoryArticle.story_id == survivor_id,
                            StoryArticle.article_id == link.article_id)
                    .first()
                )
                if moved is None:
                    session.add(StoryArticle(
                        story_id=survivor_id, article_id=link.article_id,
                        position=0, is_primary=False,
                    ))
                session.delete(link)
            leftover = (
                session.query(StoryArticle)
                .filter(StoryArticle.story_id == other_id)
                .count()
            )
            if leftover == 0:
                old = session.get(Story, other_id)
                if old is not None:
                    session.delete(old)
        session.flush()
    else:
        keyed = sorted(
            members,
            key=lambda a: (_effective_time(a) or a.discovered_at or now, a.id),
        )
        earliest = keyed[0]
        seed = "|".join(
            str(a.id) for a in keyed
        ) + "|" + (earliest.canonical_url or "")
        story = Story(
            slug=_story_slug(earliest.title or "", seed),
            title=earliest.title or "(untitled)",
            created_at=now,
            updated_at=now,
        )
        session.add(story)
        session.flush()
    for member in members:
        link = (
            session.query(StoryArticle)
            .filter(StoryArticle.story_id == story.id,
                    StoryArticle.article_id == member.id)
            .first()
        )
        if link is None:
            session.add(StoryArticle(
                story_id=story.id, article_id=member.id,
                position=0, is_primary=False,
            ))
    session.flush()
    return _refresh_story(session, story, now=now)


def get_story_coverage(story_id: int, session: Session) -> dict | None:
    """Coverage of one story: the story itself plus every member
    article with its publisher and original URL preserved.

    Returns None when the story does not exist, else::

        {"story_id", "slug", "title", "summary",
         "first_seen", "last_seen", "article_count",
         "articles": [{"article_id", "public_id", "title",
                       "publisher_name", "publisher_slug",
                       "original_url", "canonical_url",
                       "published_at", "discovered_at",
                       "position", "is_primary"}, ...]}

    Articles are ordered by position (earliest first); the primary
    article is the earliest member.
    """
    story = session.get(Story, story_id)
    if story is None:
        return None
    links = (
        session.query(StoryArticle)
        .filter(StoryArticle.story_id == story.id)
        .order_by(StoryArticle.position)
        .all()
    )
    articles: list[dict[str, Any]] = []
    for link in links:
        article = session.get(Article, link.article_id)
        if article is None:
            continue
        source = session.get(Source, article.source_id)
        articles.append({
            "article_id": article.id,
            "public_id": article.public_id,
            "title": article.title,
            "publisher_name": source.name if source else None,
            "publisher_slug": source.slug if source else None,
            "original_url": article.original_url,
            "canonical_url": article.canonical_url,
            "published_at": article.published_at,
            "discovered_at": article.discovered_at,
            "position": link.position,
            "is_primary": link.is_primary,
        })
    return {
        "story_id": story.id,
        "slug": story.slug,
        "title": story.title,
        "summary": story.summary,
        "first_seen": story.first_seen,
        "last_seen": story.last_seen,
        "article_count": len(articles),
        "articles": articles,
    }
