"""URL slug generation for the Autonomous News Engine (Phase 8).

Pure functions — no I/O, no network, no database writes except the
read in :func:`unique_slug`. Rules (spec section 18):

* lowercase, ASCII-folded (accents stripped: ``café`` -> ``cafe``),
  every run of non-alphanumeric characters becomes one ``-``,
  repeats collapsed, leading/trailing ``-`` trimmed;
* at most 80 characters, cut at a word boundary (the last ``-`` at
  or before position 80) — a slug with no word boundary in the first
  80 characters is hard-cut at 80;
* never empty: when the title yields nothing usable the fallback is
  ``article-<public_id[:8]>`` (``article`` alone when no public ID
  is available);
* :func:`unique_slug` appends ``-2``, ``-3``, … until the slug is
  free in the ``articles`` table, keeping the total at most 80
  characters (the base is shortened to make room for the suffix).

A slug, once stored on a **published** article, NEVER changes: the
publisher only (re)generates a slug for an unpublished article, and
publishing an already-published article returns its stored URL
without touching the slug (see ``publishing_engine``).
"""

from __future__ import annotations

import re
import unicodedata

from sqlalchemy.orm import Session

from backend.app.models import Article

#: Maximum slug length, in characters (spec section 18).
MAX_SLUG_LENGTH = 80

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def _fold(text: str) -> str:
    """Lowercase + ASCII-fold: NFKD decomposition, drop non-ASCII."""
    folded = unicodedata.normalize("NFKD", text or "")
    return folded.encode("ascii", "ignore").decode("ascii").lower()


def slugify(text: str, public_id: str | None = None) -> str:
    """Build a URL slug from ``text`` (usually an article headline).

    ``public_id`` supplies the fallback when the title yields nothing
    usable (e.g. a headline of only punctuation or only non-Latin
    script): ``article-<public_id[:8]>``. With no usable title and no
    public ID the fallback is ``article`` — the result is never empty.
    """
    slug = _NON_ALNUM_RE.sub("-", _fold(text or "")).strip("-")
    if len(slug) > MAX_SLUG_LENGTH:
        cut = slug[:MAX_SLUG_LENGTH]
        boundary = cut.rfind("-")
        # Cut at a word boundary when one exists inside the budget;
        # a boundary at position 0 would leave nothing, so hard-cut.
        slug = cut[:boundary] if boundary > 0 else cut
        slug = slug.strip("-")
    if not slug:
        if public_id:
            return f"article-{public_id[:8]}"
        return "article"
    return slug


def unique_slug(session: Session, base_slug: str,
                exclude_id: int | None = None) -> str:
    """Return ``base_slug`` if it is free, else ``base_slug-2``,
    ``base_slug-3``, … until free.

    "Free" means no *other* article row carries the slug;
    ``exclude_id`` (the article being published) is ignored so
    re-slugifying an article that already holds its own slug does
    not force a spurious ``-2``. The returned slug is at most
    :data:`MAX_SLUG_LENGTH` characters: the base is shortened to
    make room for the numeric suffix.
    """
    session.flush()  # autoflush=False: see permission_manager.
    base = (base_slug or "").strip("-") or "article"
    if len(base) > MAX_SLUG_LENGTH:
        base = slugify(base)
    candidate = base
    n = 2
    while True:
        query = session.query(Article.id).filter(Article.slug == candidate)
        if exclude_id is not None:
            query = query.filter(Article.id != exclude_id)
        if query.first() is None:
            return candidate
        suffix = f"-{n}"
        room = MAX_SLUG_LENGTH - len(suffix)
        trimmed = base[:room].rstrip("-") or "article"
        candidate = f"{trimmed}{suffix}"
        n += 1
