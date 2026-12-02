"""Permission enforcement for content modes A / B / C (Phase 5).

The authority is the Phase 2 ``source_permissions`` table (one row per
(source, permission kind), written by ``source_manager.add_source``
and kept in sync by the seed script), read together with the cached
flags on the ``Source`` row itself. The two must agree for full text:
Mode A requires BOTH the ``full_text`` permission row to allow it AND
``source.permission_full_text`` to be true. A disagreement is resolved
conservatively — no full text — because the row is the audit record
and the flag is only its cached copy.

Modes (spec section 12):

* **A — full text on-site.** Public-domain / CC / government sources
  only. The extracted body, the best image, the author and the
  timestamps are stored, with a new ``article_versions`` row.
* **B — headline + excerpt + link-out only.** Commercial publishers.
  ONLY the headline and a permitted excerpt (the feed description,
  capped at 200 characters) are stored. The extracted full body is
  measured (word count, block check) but NEVER stored.
* **C — structured facts only.** Headline, feed description,
  publication date, source, original URL, and key entities when the
  feed metadata carries them. No prose is invented: the independent
  summary is a later phase, so the article is marked
  ``summary_status = "pending"`` (in ``extraction_evidence`` and in
  ``article_metadata.extra`` — no schema change was needed). The
  article's own image IS stored locally with attribution (owner
  order, 2026-11-29: every article must carry its image on-site) —
  see :func:`_store_image` with ``allow_mode_c=True``.

Loud refusal: :func:`store_body` raises :class:`PermissionError`
whenever anyone tries to store a full body for a Mode B or Mode C
source, and :func:`apply_mode` never stores a body for those modes
at all. There is no silent path that stores publisher text.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session, object_session

from backend.app.models import (
    Article,
    ArticleImage,
    ArticleVersion,
    Image,
    Source,
    SourcePermission,
)
from backend.app.services.fingerprints import text_fingerprint
from backend.app.services.source_scrub import (
    scrub_dek_leaks, scrub_source_names)

#: Maximum characters of feed description stored as the Mode B excerpt
#: / Mode C description. The feed description is permitted metadata;
#: the cap keeps it an excerpt, never a body substitute.
MAX_EXCERPT_CHARS = 200

#: Permission kinds stored in ``source_permissions`` (see
#: ``source_manager.add_source``).
_KIND_FULL_TEXT = "full_text"
_KIND_IMAGES = "images"
_KIND_LINK_OUT = "link_out"


class PermissionRefused(PermissionError):
    """Raised when a caller tries to store content a source's mode
    forbids. A subclass of PermissionError so callers can catch
    either."""


# ---------------------------------------------------------------------------
# Reading the permission rows
# ---------------------------------------------------------------------------

def _permission_rows(source: Source, session: Session | None = None) -> dict[str, SourcePermission]:
    """The source's ``source_permissions`` rows, keyed by kind.

    Prefers an explicit session (fresh read); otherwise uses the
    ``source.permissions`` relationship when it is already loaded, and
    falls back to the cached flags on the source row (no rows known).
    """
    rows: dict[str, SourcePermission] = {}
    if session is not None:
        # Sessions in this project run with autoflush=False (Phase 2),
        # so rows added earlier in the same unit of work (e.g. by
        # add_source) are invisible to queries until flushed. Flush
        # first: the caller owns the commit, this only makes pending
        # writes visible.
        session.flush()
        for row in session.query(SourcePermission).filter(
                SourcePermission.source_id == source.id).all():
            rows[row.permission_kind] = row
        return rows
    try:
        perms = source.permissions  # lazy-loads when the source is attached
    except Exception:  # noqa: BLE001 - detached source: fall through
        perms = None
    if perms:
        for row in perms:
            rows[row.permission_kind] = row
    return rows


def _row_allows(source: Source, kind: str, session: Session | None = None) -> bool | None:
    """True/False from the permission row, or None when no row exists."""
    row = _permission_rows(source, session).get(kind)
    if row is None:
        return None
    return bool(row.allowed)


def _explicit_mode(source: Source) -> str | None:
    """An explicitly configured content mode, if any.

    ``publication_rules.content_mode`` is the only sanctioned override
    (used for Mode C sources, which the seed registry marks this way).
    Returns "A", "B" or "C", or None when not configured.
    """
    rules = source.publication_rules or {}
    mode = rules.get("content_mode")
    if isinstance(mode, str) and mode in ("A", "B", "C"):
        return mode
    return None


# ---------------------------------------------------------------------------
# Mode queries
# ---------------------------------------------------------------------------

def mode_for(source: Source, session: Session | None = None) -> str:
    """The content mode ("A" | "B" | "C") for a source.

    * "A" only when the ``full_text`` permission row allows it AND
      ``source.permission_full_text`` agrees. Either one refusing
      means not-A.
    * "C" when the source is explicitly configured as Mode C
      (``publication_rules.content_mode == "C"``).
    * "B" otherwise — the safe default for every commercial publisher.
    """
    full_text_row = _row_allows(source, _KIND_FULL_TEXT, session)
    if full_text_row is True and bool(source.permission_full_text):
        return "A"
    if _explicit_mode(source) == "C":
        return "C"
    return "B"


def allowed_full_text(source: Source, session: Session | None = None) -> bool:
    """True only when Mode A applies (row AND flag agree)."""
    return mode_for(source, session) == "A"


def allowed_images(source: Source, session: Session | None = None) -> bool:
    """True only when the ``images`` permission row allows it AND
    ``source.permission_images`` agrees. Images of a Mode B source
    are measured, never republished, unless this is true."""
    images_row = _row_allows(source, _KIND_IMAGES, session)
    if images_row is None:
        return bool(source.permission_images)
    return images_row is True and bool(source.permission_images)


def attribution_required(source: Source, session: Session | None = None) -> bool:
    """True when the source's licence requires attribution.

    * ``cc`` basis: yes — every CC licence requires attribution.
    * ``public_domain`` basis: only when the permission notes say so
      (e.g. EU institution material "reusable with attribution").
      Pure US federal public-domain works do not legally require it.
    * anything else: no — attribution is still good practice, but
      this function answers the legal-requirement question only.
    """
    for row in _permission_rows(source, session).values():
        basis = (row.basis or "").lower()
        if basis == "cc":
            return True
        if basis == "public_domain" and "attribution" in (row.notes or "").lower():
            return True
    return False


# ---------------------------------------------------------------------------
# Storing content under a mode
# ---------------------------------------------------------------------------

def _session_for(article: Article, session: Session | None) -> Session:
    session = session or object_session(article)
    if session is None:
        raise ValueError("apply_mode/store_body needs a session: pass one "
                         "or use an article attached to a session")
    return session


def _next_version_number(article: Article, session: Session) -> int:
    session.flush()  # autoflush=False: see _permission_rows.
    latest = session.query(ArticleVersion).filter(
        ArticleVersion.article_id == article.id).order_by(
        ArticleVersion.version_number.desc()).first()
    return (latest.version_number + 1) if latest is not None else 1


def store_body(article: Article, source: Source, body_text: str,
               extractor: str | None, evidence: dict | None = None,
               session: Session | None = None) -> ArticleVersion:
    """Store a full body on an article — Mode A ONLY.

    Raises :class:`PermissionRefused` (a PermissionError) for a Mode B
    or Mode C source, and stores nothing. For Mode A it writes a new
    ``article_versions`` row (never overwrites the previous body
    without a version row) and updates the article row (body, word
    count, content hash, extractor, evidence). The caller owns the
    transaction (flush here, commit at the caller's boundary).
    """
    session = _session_for(article, session)
    if not allowed_full_text(source, session):
        raise PermissionRefused(
            f"refusing to store full text for article {article.id} "
            f"(source {source.slug!r} is Mode {mode_for(source, session)}): "
            f"full text is permitted only for Mode A sources")
    from backend.worker.extractor import word_count
    words = word_count(body_text)
    version = ArticleVersion(
        article_id=article.id,
        version_number=_next_version_number(article, session),
        body_text=body_text,
        word_count=words,
        extractor=extractor,
        extraction_evidence=evidence,
    )
    session.add(version)
    article.body_text = body_text
    article.word_count = words
    article.raw_word_count = words
    article.content_hash = text_fingerprint(body_text)
    article.extractor = extractor
    if evidence is not None:
        article.extraction_evidence = evidence
    session.flush()
    return version


def _store_image(article: Article, source: Source, image: dict | None,
                 session: Session, *, allow_mode_c: bool = False) -> dict | None:
    """Store a measured image as the article's hero image (Mode A,
    images allowed). Returns the stored image dict, or None when
    nothing was stored (no image, or images not allowed).

    ``allow_mode_c`` is the owner-ordered Mode C carve-out
    (2026-11-29: every article must carry its own image on-site,
    stored locally with attribution): when True and the source is
    Mode C, the image record is stored even though the source's
    ``images`` permission row refuses republication. Mode B is never
    covered by this flag — a Mode B source never gets an image row.
    The file itself is written by :mod:`image_store`, whose own
    Mode C carve-out mirrors this one.
    """
    if not image or not image.get("url"):
        return None
    if not allowed_images(source, session):
        if not (allow_mode_c and mode_for(source, session) == "C"):
            return None
    session.flush()  # autoflush=False: see _permission_rows.
    basis = None
    for row in _permission_rows(source, session).values():
        basis = (row.basis or "").lower()
        if basis:
            break
    permission_status = {
        "public_domain": "public_domain",
        "cc": "cc",
    }.get(basis or "", "unknown")
    existing = session.query(Image).filter(
        Image.url == image["url"]).first()
    if existing is None:
        existing = Image(
            url=image["url"],
            width=image.get("width"), height=image.get("height"),
            permission_status=permission_status,
            credits=image.get("credits") or image.get("credit"),
            source_id=source.id,
        )
        session.add(existing)
        session.flush()
    link = session.query(ArticleImage).filter(
        ArticleImage.article_id == article.id,
        ArticleImage.image_id == existing.id,
        ArticleImage.role == "hero").first()
    if link is None:
        session.add(ArticleImage(
            article_id=article.id, image_id=existing.id,
            role="hero", position=0))
        session.flush()
    return {"url": existing.url, "width": existing.width,
            "height": existing.height, "id": existing.id}


def _excerpt(text: str | None) -> str | None:
    """The permitted excerpt: the feed description, capped at 200
    characters. Never the extracted full body."""
    if not text:
        return None
    text = " ".join(str(text).split())
    if len(text) > MAX_EXCERPT_CHARS:
        # 199 chars + ellipsis = 200 total, so the stored excerpt is
        # never longer than MAX_EXCERPT_CHARS.
        text = text[:MAX_EXCERPT_CHARS - 1].rstrip() + "…"
    return text or None


def apply_mode(article: Article, source: Source, extracted: dict,
               session: Session | None = None) -> dict:
    """Apply the source's permission mode to an extraction result.

    ``extracted`` is the dict the salvaged ladder returns (``text``,
    ``words``, ``extractor``, ``image``) plus optional ``author`` /
    ``entities`` keys. Returns a summary dict::

        {"mode": "A"|"B"|"C", "stored": "full_text"|"excerpt"|"facts",
         "excerpt": str | None, "summary_status": str | None,
         "image_stored": dict | None}

    * **A:** full text + image + author + timestamps are stored
      (via :func:`store_body`, so a version row is always written).
    * **B:** ONLY headline + excerpt are stored. ``article.body_text``
      is forced to ``None`` and ``word_count`` to 0 — the extracted
      body is measured, never stored. The excerpt comes from the feed
      description already on the article (``article.summary``), never
      from the extracted body.
    * **C:** structured facts only (headline, description, publication
      date, source, original URL, key entities when the feed metadata
      carries them). No prose is invented; the article is marked
      ``summary_status = "pending"`` until the summary writer (a
      later phase) produces the independent summary. The extracted
      image IS stored as the hero image (owner order: every article
      carries its own image, stored locally with attribution) — the
      body is still never stored.

    The article's ``content_mode`` is set to the enforced mode, so
    the row always states the mode that was actually applied.
    """
    session = _session_for(article, session)
    mode = mode_for(source, session)
    article.content_mode = mode
    article.permission_full_text = mode == "A"
    article.permission_images = allowed_images(source, session)

    image = extracted.get("image") if isinstance(extracted, dict) else None
    author = extracted.get("author") if isinstance(extracted, dict) else None
    if author and article.metadata_ is not None and not article.metadata_.author:
        article.metadata_.author = author
    if mode == "A":
        text = extracted.get("text") or ""
        # Source-name scrub (owner order 2026-11-30): no publisher
        # name may appear in the text of an article. The stored
        # body is scrubbed here, so the rewrite worker's source
        # text and the publish gate both see clean text. Titles
        # are never touched.
        text = scrub_source_names(text)[0]
        evidence = extracted.get("evidence")
        version = store_body(article, source, text,
                             extracted.get("extractor"),
                             evidence=evidence, session=session)
        stored_image = _store_image(article, source, image, session)
        return {"mode": "A", "stored": "full_text",
                "excerpt": None, "summary_status": None,
                "image_stored": stored_image,
                "version_number": version.version_number}
    if mode == "B":
        # The extracted body is NEVER stored for Mode B. The excerpt
        # is the feed description (permitted metadata), capped and
        # source-name scrubbed (owner order 2026-11-30). The dek-leak
        # scrub (Phase 38) runs on it too: a feed description can
        # end with a WordPress footer ("The post ... appeared first
        # on ...") and the excerpt IS the shipped dek, so the footer
        # would ship verbatim without it.
        excerpt = _excerpt(article.summary)
        if excerpt:
            excerpt = scrub_source_names(excerpt)[0]
            excerpt = scrub_dek_leaks(excerpt)
        article.body_text = None
        article.word_count = 0
        article.extractor = None
        article.summary = excerpt
        session.flush()
        return {"mode": "B", "stored": "excerpt",
                "excerpt": excerpt, "summary_status": None,
                "image_stored": None}
    # Mode C: facts only, summary pending. The extracted image IS
    # stored as the hero image (owner order, 2026-11-29) via the
    # Mode C carve-out in _store_image; the body is never stored.
    # The dek-leak scrub (Phase 38) runs on the description too:
    # it is the stored summary until the independent summary
    # replaces it, and a feed footer in it would ship as the dek.
    description = _excerpt(article.summary)
    if description:
        description = scrub_source_names(description)[0]
        description = scrub_dek_leaks(description)
    article.body_text = None
    article.word_count = 0
    article.extractor = None
    article.summary = description
    entities = extracted.get("entities") if isinstance(extracted, dict) else None
    evidence = dict(article.extraction_evidence or {})
    evidence["summary_status"] = "pending"
    article.extraction_evidence = evidence
    if article.metadata_ is not None:
        extra = dict(article.metadata_.extra or {})
        extra["summary_status"] = "pending"
        if entities:
            extra["entities"] = list(entities)
        article.metadata_.extra = extra
    stored_image = _store_image(article, source, image, session,
                                allow_mode_c=True)
    session.flush()
    return {"mode": "C", "stored": "facts",
            "excerpt": description, "summary_status": "pending",
            "image_stored": stored_image}
