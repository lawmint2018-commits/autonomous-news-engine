"""Automatic publishing (Phase 8, spec sections 18 + 19 + 20).

:func:`publish_article` runs the 16-step publish workflow for one
article. It is the only sanctioned path from ``extracted`` to
``published``:

1.  validate the article exists, is ``extracted`` (or ``ready`` —
    the reviewed/approved state in this schema; see the note below),
    has a content mode A/B/C, a non-empty headline, and attribution
    (source name + original URL);
2.  dedup re-check against already-published articles;
3.  the publish gate (:func:`publish_gate` — the permanent
    enforcement half of the owner order of 2026-11-29: no article
    may reach ``published`` without meeting its mode's bar. Mode A
    needs body >= 200 words and a stored HD image; Mode B (2026-11-30
    real-time sync: headline + the feed's own excerpt + link-out)
    needs a non-empty feed excerpt — the image is optional (the feed
    supplies one or it does not) and there is no word floor, because
    an excerpt is not a body; Mode C — an independent summary — is
    refused outright since the owner decision of 2026-11-30
    (summaries are dropped, never published). The gate is the only
    sanctioned path: there is no bypass flag and no special case.
    The deploy-time half of the same bar lives in sitegen's
    ``verify_published_articles``);
4.  generate a unique slug (frozen once published), SEO metadata,
    and the publish record (status ``published``,
    ``published_at=now``, ``published_url``) plus a
    ``publication_logs`` row;
5.  verify the write before reporting success.

Idempotency: publishing an already-published article returns the
same URL and writes no second page record and no second log row
(``published_url`` is checked first). Failures: any exception
mid-publish leaves the article unpublished, preserves body/images,
records the failure in ``system_logs``, and returns
``{"status": "failed", ...}`` — an article is never marked
published without a verified write.

"Reviewed" status note: the Phase 8 brief names ``reviewed`` as an
acceptable pre-publish status, but the ``articles`` CHECK constraint
(Phase 2 enum) has no ``reviewed`` value, and adding one would need
a full table rebuild (six child tables reference ``articles``).
The reviewed/approved state in this schema is ``ready``, which is
accepted alongside ``extracted``. See PHASE8-REPORT.md §2 and
migration 0004's header comment.

The HTML page itself is written by the static-site generator
(``backend.app.sitegen``), which ``publish_ready`` runs immediately
after publishing; the "verified page write" in this module is the
verified publish record + log row (status, URL and log row are
re-read after the flush — step 5). No duplicate job is enqueued:
publishing writes no ``processing_jobs`` row.

The caller owns the transaction: this module flushes, never commits
(except that the failure path rolls the session back so a partial
publish cannot survive, then flushes only the failure log row).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session, object_session

from backend.app.config import Settings, load_settings
from backend.app.models import (
    Article,
    ArticleImage,
    ArticleMetadata,
    Image,
    PublicationLog,
    Source,
    SystemLog,
)
from backend.app.services import duplicate_detector
from backend.app.services.fingerprints import normalize_title
from backend.app.services.newest import is_too_old
from backend.app.services.rewrite import BIG4_SOURCE_NAMES
from backend.app.services.slugify import slugify, unique_slug
from backend.app.services.source_scrub import (
    find_dek_leaks, find_source_mentions, scrub_dek_leaks,
    scrub_source_names)
from backend.worker.extractor import word_count

#: Pre-publish statuses accepted by the publisher.
PUBLISHABLE_STATUSES = ("extracted", "ready")

#: SEO description limit (spec section 19). There is deliberately
#: NO title limit any more: Phase 30 (E4, owner order 2026-12-02)
#: stopped the 60-char title cut — it dropped the key name from
#: 308 of 332 live titles (e.g. the Fort Hood title lost "Nidal
#: Hasan"). The full headline + brand suffix is stored; Google
#: truncates in the SERP itself, so the stored title must not be
#: pre-cut.
MAX_SEO_DESCRIPTION_CHARS = 160

#: Brand suffix appended to short SEO titles.
BRAND_SUFFIX = " | USNews7"


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _naive(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _truncate(text: str, max_chars: int) -> str:
    """Collapse whitespace and cut to ``max_chars`` at a word
    boundary, appending an ellipsis when truncated. The result is
    never longer than ``max_chars``."""
    text = " ".join((text or "").split())
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars - 1].rstrip()
    boundary = cut.rfind(" ")
    if boundary > 0:
        cut = cut[:boundary]
    return cut.rstrip() + "…"


def _article_url(site_root: str, slug: str) -> str:
    return f"{site_root.rstrip('/')}/article/{slug}/"


# ---------------------------------------------------------------------------
# Mode C summary status
# ---------------------------------------------------------------------------

def summary_status(article: Article) -> str | None:
    """The Mode C independent-summary status (``pending`` / ``ready``),
    read from ``extraction_evidence`` first, then from
    ``article_metadata.extra``. None when neither records one."""
    evidence = article.extraction_evidence or {}
    status = evidence.get("summary_status")
    if isinstance(status, str) and status:
        return status
    metadata = article.metadata_
    if metadata is not None and metadata.extra:
        status = metadata.extra.get("summary_status")
        if isinstance(status, str) and status:
            return status
    return None


def independent_summary(article: Article) -> str | None:
    """The Mode C independent summary text, when one has been written
    (``article_metadata.extra["independent_summary"]`` or
    ``extraction_evidence["independent_summary"]``). None otherwise.
    The publisher never invents this text."""
    metadata = article.metadata_
    if metadata is not None and metadata.extra:
        text = metadata.extra.get("independent_summary")
        if isinstance(text, str) and text.strip():
            return text.strip()
    evidence = article.extraction_evidence or {}
    text = evidence.get("independent_summary")
    if isinstance(text, str) and text.strip():
        return text.strip()
    return None


# ---------------------------------------------------------------------------
# Featured image (Phase 6 decision: HD or nothing)
# ---------------------------------------------------------------------------

def featured_image(article: Article, session: Session,
                   settings: Settings) -> dict | None:
    """The article's featured image, or None.

    Only a *stored* image (``local_path`` set — an actual file in
    ``storage/images/``) that meets the HD bar (measured width >=
    ``settings.hd_min_width``, default 1130 px) may be the feature.
    A sub-HD photo is never published as the feature, and a
    measure-only row (Mode B/C, ``local_path`` NULL) is not a stored
    image. Returns ``{image_id, local_path, url, width, height,
    credits}`` or None.
    """
    session.flush()  # autoflush=False: see permission_manager.
    links = (session.query(ArticleImage)
             .filter(ArticleImage.article_id == article.id,
                     ArticleImage.role == "hero")
             .order_by(ArticleImage.position.asc(),
                       ArticleImage.id.asc()).all())
    for link in links:
        image = session.get(Image, link.image_id)
        if image is None:
            continue
        if not image.local_path:
            continue
        if (image.width or 0) < settings.hd_min_width:
            continue
        return {"image_id": image.id, "local_path": image.local_path,
                "url": image.url, "width": image.width,
                "height": image.height, "credits": image.credits}
    return None


# ---------------------------------------------------------------------------
# Publish gate (owner order 2026-11-29: permanent enforcement)
# ---------------------------------------------------------------------------

def _feed_image_url(article: Article, session: Session) -> str | None:
    """The feed-provided image URL for a Mode B article: the
    media:content / media:thumbnail / enclosure URL the feed parser
    captured into ``article_metadata.extra["image_url"]`` at
    discovery, or None when the feed supplied no image. A remote
    URL, never a stored file — Mode B images are hotlinked from the
    publisher, never downloaded, and never pass the HD gate."""
    session.flush()  # autoflush=False: see permission_manager.
    metadata = session.query(ArticleMetadata).filter(
        ArticleMetadata.article_id == article.id).first()
    if metadata is None or not metadata.extra:
        return None
    url = metadata.extra.get("image_url")
    return url if isinstance(url, str) and url.strip() else None


# ---------------------------------------------------------------------------
# Publish gate (owner order 2026-11-29: permanent enforcement)
# ---------------------------------------------------------------------------

def publish_gate(article: Article, session: Session,
                 settings: Settings) -> dict | None:
    """The single source of truth for "may this article publish?".

    Returns None when the article meets the bar, or a refusal dict
    (the same shape :func:`_refused` returns) when it does not.
    The bar is per mode:

    * Mode A — body >= ``settings.min_word_count`` words, else
      ``too_short``; no stored HD featured image, else
      ``missing_featured_image``.
    * Mode B (2026-11-30 real-time sync, Phase 22 rewrite-before-
      publish 2026-12-01) — a big-four Mode B article may only
      publish once its rewrite is done (``awaiting_rewrite``),
      so it goes live as a full Mode R article and never as a
      1–2 line excerpt. A non-big-four Mode B article (none exist
      today) needs a non-empty feed excerpt
      (``article.summary``, the feed description capped at 200 chars
      by apply_mode at discovery), else ``mode_b_missing_excerpt``;
      the original URL must be present (``missing_attribution``).
      The image is optional: the feed supplies one or it does not,
      and there is no word floor — an excerpt is not a body, and
      excerpt-only publishing WAS the lawful form for these sources
      until the owner order of 2026-12-01 replaced it with
      rewrite-before-publish for the big four.
    * Mode C — refused outright with
      ``mode_c_summary_not_publishable`` (owner decision 2026-11-30:
      the live site carries full exact articles only; summaries are
      dropped, never published, and never converted to verbatim).
      The Mode C writer stays in the codebase but no article can
      reach ``published`` through it.
    * Any other mode — refused outright with ``invalid_mode``.

    Called by :func:`_publish` (step 3) and by the cycle-time check
    in :mod:`backend.app.workers.publish_ready` before
    :func:`publish_article` is even called, so a refusal is logged
    loudly in both places. There is no bypass flag: the reprocess
    script calls the same :func:`publish_article` and the same gate.

    Newest-only rule (owner order 2026-12-01): an article older
    than the cutoff (see :mod:`backend.app.services.newest`) is
    refused with ``too_old`` whatever its mode — the site keeps
    only the newest articles, and the backlog must not
    re-accumulate.
    """
    if is_too_old(article):
        return _refused("too_old", article_id=article.id)
    mode = article.content_mode
    if mode == "A":
        words = word_count(article.body_text or "")
        if words < settings.min_word_count:
            return _refused("too_short", words=words,
                            min_words=settings.min_word_count,
                            article_id=article.id)
        if featured_image(article, session, settings) is None:
            return _refused("missing_featured_image",
                            article_id=article.id)
        return None
    if mode == "B":
        # Rewrite-before-publish (Phase 22, owner order
        # 2026-12-01): a big-four Mode B article may only publish
        # once its rewrite is done — it then publishes as a full
        # Mode R article, never as a 1–2 line excerpt. The
        # selection in publish_ready filters these first, so this
        # refusal rarely fires; it is the defence in depth. A
        # big-four article whose rewrite failed waits in queue
        # (it is NOT published as an excerpt); thin sources that
        # can never yield >= 200 words (video pages, live blogs)
        # therefore never publish — see the Phase 22 report.
        if article.rewrite_status != "done":
            source = session.get(Source, article.source_id)
            if source is not None and source.name in BIG4_SOURCE_NAMES:
                return _refused("awaiting_rewrite",
                                article_id=article.id)
        # Headline + the feed's own excerpt + link-out. The excerpt
        # is the feed description (apply_mode caps it at 200 chars
        # at discovery); the image is optional and there is no word
        # floor. Refuse only when the feed carried no usable excerpt
        # or no link-out target.
        if not (article.summary or "").strip():
            return _refused("mode_b_missing_excerpt",
                            article_id=article.id)
        if not (article.original_url or article.canonical_url):
            return _refused("missing_attribution",
                            article_id=article.id)
        return None
    if mode == "C":
        # Owner decision 2026-11-30: summaries are dropped. A Mode C
        # article is never publishable, whatever its summary status
        # — this is what makes the retirement of the published
        # summaries stick (retired articles re-enter review as
        # ``extracted`` and must not be re-published by publish_ready).
        return _refused("mode_c_summary_not_publishable", mode=mode,
                        article_id=article.id)
    # Any mode that is not A/B/C: not publishable. Fail loudly —
    # never publish, never invent a body.
    return _refused("invalid_mode", mode=mode,
                    article_id=article.id)


# ---------------------------------------------------------------------------
# Dedup re-check
# ---------------------------------------------------------------------------

def _find_published_duplicate(article: Article,
                              session: Session) -> Article | None:
    """An already-published article that IS this article, or None.

    Same normalised URL, or (when stored) the same content hash.
    The fingerprint column is UNIQUE, so a second row can never share
    it — the normalised-URL / content-hash checks are the live ones.
    Near-duplicates are NOT refused here: they are different articles
    about the same event and stay published under their own publisher
    (Phase 4 rule).

    #51 CLUSTER-1PAGE (2026-12-03) extends this check with the
    one-page-per-cluster rule, WITHOUT touching the Phase 4 rule
    above: an already-published article with an IDENTICAL
    normalised title, or about the SAME EVENT (see
    :func:`duplicate_detector.find_published_same_event`), is
    also a duplicate for publish purposes — the candidate must
    not publish as a second page for that cluster. The two
    checks are distinguished by the refusal reason the caller
    reports (see :func:`_publish`): an exact duplicate is
    ``duplicate_of_published``; an identical title is
    ``duplicate_title_of_published``; a same-event article is
    ``same_event_as_published``. A tribute, profile or analysis
    of the same person is NOT the same event and is unaffected.
    """
    session.flush()
    query = session.query(Article).filter(
        Article.processing_status == "published",
        Article.id != article.id)
    if article.normalized_url:
        hit = query.filter(
            Article.normalized_url == article.normalized_url).first()
        if hit is not None:
            return hit
    if article.content_hash:
        hit = query.filter(
            Article.content_hash == article.content_hash).first()
        if hit is not None:
            return hit
    return None


def _find_published_same_title(article: Article,
                               session: Session) -> Article | None:
    """An already-published article with an identical normalised
    title (#51 same-title guard), or None. Case, whitespace and
    punctuation differences do not save a duplicate title —
    ``normalize_title`` is the comparison form."""
    session.flush()
    title = normalize_title(article.title or "")
    if not title:
        return None
    for other in session.query(Article).filter(
            Article.processing_status == "published",
            Article.id != article.id).all():
        if normalize_title(other.title or "") == title:
            return other
    return None


def _first_sentence(text: str | None) -> str:
    """First sentence of a text (for the dek/body duplication
    check), plain and stripped."""
    if not text:
        return ""
    import re as _re
    plain = _re.sub(r"\s+", " ", str(text)).strip()
    match = _re.search(r"[.!?](?=\s|$)", plain)
    return (plain[:match.end()] if match else plain).strip()


#: Rewriter-preamble phrases the pre-publish gate rejects
#: outright (#36 BULK-AI): meta-commentary about the rewriting
#: task, never news. Checked on the dek + body + rewrite text
#: after the scrub has run, so a draft that still carries one
#: is refused, not shipped.
PREAMBLE_PHRASES = (
    "the source provides",
    "i'll keep the rewrite",
    "i will keep the rewrite",
    "here is a rewrite",
    "here's a rewrite",
    "here is the rewrite",
    "here's the rewrite",
    "as an ai",
    "as a language model",
)

#: Every Nth article (by id) is sampled into the human-review
#: log at publish time (#36). The sample is a LOG entry, not a
#: publish blocker: the pipeline must never stall waiting for a
#: human, but a sampled article must leave a review record a
#: human can work through.
HUMAN_REVIEW_SAMPLE_EVERY = 20


def run_prepublish_gate(article: Article, session: Session,
                        settings: Settings | None = None) -> dict:
    """Pre-publish gate (#36 BULK-AI, #17/#57/#59 review half).

    Runs in :func:`_publish` before the publish gate, so nothing
    ships without passing it. Returns::

        {"passed": bool, "checks": [{"name", "passed", "detail"}],
         "refusal": dict | None, "review_sampled": bool}

    Checks (a REFUSAL on any failing check — the gate REJECTS,
    it never silently fixes):

    * ``preamble`` — no rewriter preamble in the dek (summary),
      the body, or the rewrite text: a ``rewrite_meta`` dek leak
      or any of :data:`PREAMBLE_PHRASES`. Article 2348 shipped
      exactly this failure.
    * ``dek_duplication`` — the dek (summary) must not open the
      rewrite verbatim: the first sentence of the summary must
      not equal the first sentence of the rewrite text. (The
      Mode R dek is derived FROM the body by the sitegen, so
      for Mode R this compares the stored feed summary against
      the rewrite — a rewrite that opens with the feed excerpt
      sentence is a verbatim copy, not a rewrite. The extracted
      Mode A body is NOT checked: it legitimately opens with
      the excerpt sentence.)
    * ``human_review_sample`` — every 20th article (by id) is
      logged for human review (a ``SystemLog`` row + a
      ``human_review_sample`` marker in metadata ``extra``);
      informational, never a refusal.

    Pure refusals only: this function writes nothing except the
    review-sample log entries. Flushes; the caller commits.
    """
    _settings = settings or load_settings()
    checks: list[dict] = []
    refusal: dict | None = None

    # --- preamble: dek + body + rewrite text.
    preamble_hit: str | None = None
    for field in ("summary", "body_text", "rewrite_text"):
        value = getattr(article, field, None) or ""
        if not value:
            continue
        if "rewrite_meta" in find_dek_leaks(
                value, title=article.title
                if field == "rewrite_text" else None):
            preamble_hit = f"rewrite_meta in {field}"
            break
        lowered = value.lower()
        for phrase in PREAMBLE_PHRASES:
            if phrase in lowered:
                preamble_hit = f"{phrase!r} in {field}"
                break
        if preamble_hit:
            break
    checks.append({"name": "preamble",
                   "passed": preamble_hit is None,
                   "detail": preamble_hit or "no rewriter preamble"})
    if preamble_hit is not None:
        refusal = _refused("rewrite_preamble", article_id=article.id,
                           detail=preamble_hit)

    # --- dek/body duplication: the dek must not open the rewrite.
    # Only the REWRITE is checked, not the extracted Mode A body:
    # an extracted body legitimately opens with the same sentence
    # as the feed excerpt (the excerpt IS the article's opening),
    # while a rewrite that opens with the publisher's excerpt
    # sentence verbatim is a copy, not a rewrite (validate_rewrite
    # already rejects verbatim sentences >= 8 words at draft time;
    # this is the defence in depth for stored rows). The Mode R
    # dek is derived FROM the rewrite body by the sitegen, so the
    # comparison here is the stored feed summary vs the rewrite.
    dek_first = _first_sentence(article.summary)
    dup_detail: str | None = None
    if dek_first:
        value = getattr(article, "rewrite_text", None) or ""
        if value and _first_sentence(value) == dek_first:
            dup_detail = (f"dek opens rewrite_text verbatim: "
                          f"{dek_first[:80]!r}")
    checks.append({"name": "dek_duplication",
                   "passed": dup_detail is None,
                   "detail": dup_detail or "dek does not open the rewrite"})
    if dup_detail is not None and refusal is None:
        refusal = _refused("dek_duplicated_in_body",
                           article_id=article.id, detail=dup_detail)

    # --- sampled human-review log (never a refusal).
    sampled = bool(article.id is not None
                   and article.id % HUMAN_REVIEW_SAMPLE_EVERY == 0)
    if sampled:
        try:
            # SAVEPOINT, not a session rollback: the log writes
            # must never undo the scrub passes _publish ran
            # before this gate (a rollback here would revert the
            # article to its unscrubbed text and still publish
            # it). A failure logs nothing and samples nothing.
            with session.begin_nested():
                session.add(SystemLog(
                    level="INFO", component="prepublish_gate",
                    message=f"human-review sample: article "
                            f"{article.id} queued for human review",
                    context={"article_id": article.id,
                             "title": (article.title or "")[:120]}))
                metadata = _ensure_metadata(article, session)
                extra = dict(metadata.extra or {})
                extra["human_review_sample"] = {
                    "sampled_at": _utcnow_naive().isoformat() + "Z",
                    "reviewed": False,
                }
                metadata.extra = extra
                session.flush()
        except Exception:
            # Logging must never block a publish.
            sampled = False
    checks.append({"name": "human_review_sample",
                   "passed": True,
                   "detail": ("sampled for human review"
                              if sampled else "not sampled")})
    return {"passed": refusal is None, "checks": checks,
            "refusal": refusal, "review_sampled": sampled}


# ---------------------------------------------------------------------------
# SEO metadata
# ---------------------------------------------------------------------------

def build_seo(article: Article, slug: str, site_root: str,
              mode: str, summary_text: str | None = None) -> dict:
    """SEO metadata for an article. Title: the FULL headline plus
    the brand suffix, never truncated (Phase 30, E4 — the old
    60-char cut dropped the key name from 93% of live titles);
    description <= 160 chars from the excerpt (Mode B/C) or the
    body lead (Mode A), canonical URL from the slug. Author/dates
    are never invented — they come from the stored metadata /
    source dates, or are omitted."""
    title = " ".join((article.title or "").split())
    seo_title = title + BRAND_SUFFIX
    if mode == "A":
        lead = (article.body_text or "").strip()
    elif mode == "C":
        lead = summary_text or article.summary or ""
    else:  # Mode B
        lead = article.summary or ""
    seo_description = _truncate(lead, MAX_SEO_DESCRIPTION_CHARS)
    return {"seo_title": seo_title,
            "seo_description": seo_description or None,
            "canonical": _article_url(site_root, slug)}


def _ensure_metadata(article: Article, session: Session) -> ArticleMetadata:
    """The article's 1:1 metadata row, created when missing."""
    session.flush()
    metadata = session.query(ArticleMetadata).filter(
        ArticleMetadata.article_id == article.id).first()
    if metadata is None:
        metadata = ArticleMetadata(article_id=article.id)
        session.add(metadata)
        session.flush()
    return metadata


def _refused(reason: str, **extra: Any) -> dict:
    result: dict[str, Any] = {"status": "refused", "reason": reason}
    result.update(extra)
    return result


# ---------------------------------------------------------------------------
# The publish workflow
# ---------------------------------------------------------------------------

def publish_article(article: Article | None, source: Source | None,
                    session: Session | None = None,
                    site_root: str = "https://usnews7.com",
                    settings: Settings | None = None,
                    now: datetime | None = None) -> dict:
    """Publish one article. See the module docstring for the workflow.

    ``article`` / ``source`` must be attached to ``session`` (or
    ``session`` is taken from the article). ``site_root`` is the
    canonical site URL (no trailing slash). Flushes; the caller
    commits. Returns ``{"status": "published", "url", "slug",
    "mode", "featured_image", "has_image"}`` or
    ``{"status": "refused", "reason", ...}`` or
    ``{"status": "failed", "error", ...}``.
    """
    settings = settings or load_settings()
    site_root = (site_root or settings.site_url or "https://usnews7.com").rstrip("/")
    now = _naive(now) or _utcnow_naive()

    if article is None:
        return {"status": "failed", "error": "article_not_found"}
    session = session or object_session(article)
    if session is None:
        return {"status": "failed", "error": "no session for article",
                "article_id": getattr(article, "id", None)}
    if source is None and article.source_id is not None:
        source = session.get(Source, article.source_id)

    # --- Idempotency: check published_url first. No second page
    # record, no second log row, slug untouched.
    if article.processing_status == "published" and article.published_url:
        _img = None
        _feed_img = None
        try:
            _img = featured_image(article, session, settings)
            if article.content_mode == "B":
                _feed_img = _feed_image_url(article, session)
        except Exception:  # noqa: BLE001 - image lookup is best-effort here
            _img = None
            _feed_img = None
        return {"status": "published", "url": article.published_url,
                "slug": article.slug, "mode": article.content_mode,
                "featured_image": (_img["local_path"] if _img else _feed_img),
                "has_image": _img is not None or _feed_img is not None,
                "already_published": True}
    if article.processing_status == "published":
        # Published but the URL was never recorded (legacy row):
        # reconstruct it from the frozen slug, do not re-publish.
        url = _article_url(site_root, article.slug)
        return {"status": "published", "url": url, "slug": article.slug,
                "mode": article.content_mode, "featured_image": None,
                "has_image": False, "already_published": True}

    try:
        return _publish(article, source, session, site_root, settings, now)
    except Exception as exc:  # noqa: BLE001 - failure path: never crash
        # Any exception mid-publish: roll back so the article stays
        # unpublished with body/images intact, record the failure,
        # and report it. The rollback also undoes any partial slug /
        # status change made above (none is made before _publish).
        try:
            session.rollback()
        except Exception:  # noqa: BLE001 - rollback itself must not mask
            pass
        try:
            session.add(SystemLog(
                level="ERROR", component="publisher",
                message=f"publish failed for article "
                        f"{getattr(article, 'id', None)}: {exc}",
                context={"article_id": getattr(article, "id", None),
                         "error": str(exc)[:500]}))
            session.flush()
        except Exception:  # noqa: BLE001 - logging must not raise
            try:
                session.rollback()
            except Exception:  # noqa: BLE001
                pass
        return {"status": "failed", "error": str(exc)[:500],
                "article_id": getattr(article, "id", None)}


def _publish(article: Article, source: Source | None, session: Session,
             site_root: str, settings: Settings, now: datetime) -> dict:
    """The publish steps, run inside publish_article's try/except.
    Refusals return dicts; only programmer/DB errors raise."""
    # --- 1. Validate status / mode / headline / attribution.
    if article.processing_status not in PUBLISHABLE_STATUSES:
        return _refused("wrong_status",
                        status=article.processing_status,
                        article_id=article.id)
    mode = article.content_mode
    if mode not in ("A", "B", "C"):
        return _refused("invalid_mode", mode=mode, article_id=article.id)
    if not (article.title or "").strip():
        return _refused("missing_headline", article_id=article.id)
    if source is None:
        return _refused("missing_source", article_id=article.id)
    original_url = article.original_url or article.canonical_url
    if not (source.name or "").strip() or not original_url:
        return _refused("missing_attribution", article_id=article.id)

    # --- 1.5. Source-name scrub (owner order 2026-11-30): no
    # publisher name may appear in the text of a published
    # article — body, dek or summary. The scrub is also applied
    # at extract time (apply_mode); this is the belt-and-braces
    # pass for rows extracted before the scrub existed, and it
    # runs BEFORE the gate so the gate sees the final text.
    # Titles are never touched.
    # --- 1.6. Dek-leak scrub (Phase 38, owner order 2026-12-02):
    # a WordPress feed footer ("The post ... appeared first on
    # ...") in the summary, or a rewriter preamble in the
    # rewrite text, is not a publisher name, so the scrub above
    # never caught it — four published rows carried the footer,
    # one carried the preamble. Same belt-and-braces pass, same
    # fields, before the gate.
    for field in ("summary", "body_text", "rewrite_text"):
        value = getattr(article, field, None)
        if not value:
            continue
        cleaned, removed = scrub_source_names(value)
        if removed:
            setattr(article, field, cleaned)
            session.add(SystemLog(
                level="INFO", component="publisher",
                message=f"source-name scrub removed {sorted(removed)} "
                        f"from article {article.id} ({field})",
                context={"article_id": article.id, "field": field,
                         "removed": sorted(removed)}))
            session.flush()
        value = getattr(article, field, None)
        if not value:
            continue
        leaks = find_dek_leaks(
            value, title=article.title
            if field == "rewrite_text" else None)
        if leaks:
            cleaned = scrub_dek_leaks(
                value, title=article.title
                if field == "rewrite_text" else None)
            setattr(article, field, cleaned)
            session.add(SystemLog(
                level="INFO", component="publisher",
                message=f"dek-leak scrub removed {sorted(leaks)} "
                        f"from article {article.id} ({field})",
                context={"article_id": article.id, "field": field,
                         "removed": sorted(leaks)}))
            session.flush()
    # A mention the scrub could not remove must not ship: the
    # gate below would still publish it, so refuse it here.
    leftover = (find_source_mentions(article.summary)
                + find_source_mentions(article.body_text)
                + find_source_mentions(article.rewrite_text))
    if leftover:
        return _refused("source_mention_in_text",
                        article_id=article.id,
                        mentions=sorted(set(leftover)))

    # --- 2. Dedup re-check against already-published articles.
    duplicate = _find_published_duplicate(article, session)
    if duplicate is not None:
        existing_url = (duplicate.published_url
                        or _article_url(site_root, duplicate.slug))
        return _refused("duplicate_of_published",
                        article_id=article.id,
                        existing_article_id=duplicate.id,
                        existing_url=existing_url)
    # --- 2.1. Pre-publish gate (#36 BULK-AI, #17/#57/#59 review
    # half): rewriter preamble + dek/rewrite duplication refuse
    # the publish outright (the gate REJECTS, it never silently
    # fixes), and every 20th article is logged for human review.
    prepublish = run_prepublish_gate(article, session, settings)
    if not prepublish["passed"]:
        return prepublish["refusal"]
    # --- 2.2. One page per cluster (#51 CLUSTER-1PAGE): an
    # already-published article with an identical title, or about
    # the same event, blocks this publish — the second page for
    # the cluster must not ship. (Phase 4 story grouping is
    # untouched: the articles stay grouped for coverage; only
    # the second PUBLISH is refused.)
    same_title = _find_published_same_title(article, session)
    if same_title is not None:
        existing_url = (same_title.published_url
                        or _article_url(site_root, same_title.slug))
        return _refused("duplicate_title_of_published",
                        article_id=article.id,
                        existing_article_id=same_title.id,
                        existing_url=existing_url)
    same_event_hit = duplicate_detector.find_published_same_event(
        article, session)
    if same_event_hit is not None:
        existing_url = (same_event_hit.published_url
                        or _article_url(site_root, same_event_hit.slug))
        return _refused("same_event_as_published",
                        article_id=article.id,
                        existing_article_id=same_event_hit.id,
                        existing_url=existing_url)

    # --- 3. The publish gate (permanent enforcement, owner order
    # 2026-11-29, Mode B added 2026-11-30): each mode must meet its
    # own bar — Mode A a full body + stored HD image, Mode B a
    # non-empty feed excerpt, Mode C refused outright. The gate is
    # the single source of truth — see publish_gate().
    gate = publish_gate(article, session, settings)
    if gate is not None:
        return gate
    # The gate passed: fetch the body/image the publish record
    # needs (re-reads, cheap — the gate already checked them).
    image: dict | None = None
    summary_text: str | None = None
    feed_image_url: str | None = None
    if mode == "A":
        image = featured_image(article, session, settings)
    elif mode == "B":
        # No stored image for Mode B: the featured image is the
        # feed-provided remote URL when the feed supplied one.
        feed_image_url = _feed_image_url(article, session)
    elif mode == "C":
        summary_text = independent_summary(article)
        image = featured_image(article, session, settings)

    # --- 4. Slug (unique, frozen once published), SEO, publish record.
    base_slug = slugify(article.title, article.public_id)
    slug = unique_slug(session, base_slug, exclude_id=article.id)
    seo = build_seo(article, slug, site_root, mode, summary_text)
    url = seo["canonical"]

    # Preserve the source-stated publication date before overwriting
    # published_at with the go-live time.
    if article.original_published_at is None and article.published_at is not None:
        article.original_published_at = article.published_at
    article.slug = slug
    article.processing_status = "published"
    article.published_at = now
    article.published_url = url
    # No backfill enqueue: rewrite-before-publish already rewrote
    # this article before it reached the publisher (Phase 22), and
    # the old-page backfill was removed on 2026-12-01 (owner order:
    # skip rewriting old pages). A published article is never
    # re-queued for rewrite.
    metadata = _ensure_metadata(article, session)
    metadata.seo_title = seo["seo_title"]
    metadata.seo_description = seo["seo_description"]
    session.flush()

    detail = f"mode {mode}; slug {slug}"
    # Mode A/C carry a stored HD featured image (the gate refused
    # any article without one); Mode B carries the feed-provided
    # remote image URL when the feed supplied one, or none.
    session.add(PublicationLog(
        article_id=article.id, action="published",
        destination=url, detail=detail))
    session.flush()

    # --- 5. Verify the write before reporting success: re-read the
    # row and the log row; a mismatch is a failure, not a publish.
    session.expire(article)
    fresh = session.get(Article, article.id)
    log_rows = session.query(PublicationLog).filter(
        PublicationLog.article_id == article.id,
        PublicationLog.action == "published",
        PublicationLog.destination == url).count()
    if (fresh is None or fresh.processing_status != "published"
            or fresh.published_url != url or log_rows < 1):
        raise RuntimeError("publish verification failed: publish record "
                           "or log row missing after flush")
    return {"status": "published", "url": url, "slug": slug,
            "mode": mode,
            "featured_image": (image["local_path"] if image
                               else feed_image_url),
            "has_image": image is not None or feed_image_url is not None}


# ---------------------------------------------------------------------------
# Unpublish (Phase 10, manual operation)
# ---------------------------------------------------------------------------

def unpublish_article(article: Article | None,
                      session: Session | None = None) -> dict:
    """Take a published article back out of the live site.

    Sets the article back to ``extracted`` (it re-enters the review
    queue and can be re-published by ``publish_ready``), removes its
    ``published_url``, and records a ``publication_logs`` row
    (``action="unpublished"``). The slug is kept (frozen, as ever),
    so a re-publish reuses the same URL. The article page itself
    disappears from ``dist/`` when the site is regenerated (the CLI
    below does that immediately) and from the live site on the next
    deploy. Nothing is deleted: body, images, versions and the
    original publication date are preserved. Flushes; the caller
    commits. Returns ``{"status": "unpublished", ...}`` or
    ``{"status": "refused", "reason": "wrong_status", ...}`` when
    the article is not published.
    """
    if article is None:
        return {"status": "failed", "error": "no such article"}
    session = session or object_session(article)
    if session is None:
        raise ValueError("unpublish_article needs a session: pass one "
                         "or use an article attached to a session")
    if article.processing_status != "published":
        return {"status": "refused", "reason": "wrong_status",
                "article_id": article.id,
                "processing_status": article.processing_status}
    old_url = article.published_url
    article.processing_status = "extracted"
    article.published_url = None
    session.add(PublicationLog(
        article_id=article.id, action="unpublished",
        destination=old_url,
        detail="unpublished by manual operation; slug kept, "
               "article back in review as extracted"))
    session.flush()
    return {"status": "unpublished", "article_id": article.id,
            "slug": article.slug, "previous_url": old_url}


#: Slug of the one verbatim source that published before the
#: 2026-11-30 summaries decision (The Conversation, CC BY-ND).
#: The retirement gate counts published Mode A articles from every
#: OTHER verbatim source, so the gate proves the NEW pool is
#: publishing rather than re-counting the pre-existing one.
_PRE_EXISTING_VERBATIM_SLUG = "the-conversation"


def retire_summaries(session: Session, settings: Settings | None = None,
                     *, min_new_mode_a: int = 3) -> dict:
    """Retire every published Mode C summary article (owner decision
    2026-11-30: the live site carries full exact articles only).

    Gated, so the site never collapses before the replacement pool
    exists: retirement proceeds only once at least
    ``min_new_mode_a`` Mode A articles from verbatim sources OTHER
    than The Conversation are published — i.e. the new verbatim
    pool (ProPublica, Texas Tribune, WikiNews, VOA, UK/EU
    government, US agencies) is verified publishing. Until the gate
    opens the summaries stay live and nothing is retired.

    Each retired article goes back to ``extracted`` via
    :func:`unpublish_article` (published URL cleared, a
    ``publication_logs`` row records the retirement, slug kept).
    Nothing is deleted: body, summary, images, versions and the
    original publication date are preserved. The publish gate
    refuses Mode C outright, so a retired summary cannot be
    re-published by ``publish_ready``. Flushes; the caller commits.

    Returns ``{"retired": n, "gated": bool, "reason": str | None,
    "slugs": [...]}``.
    """
    settings = settings or load_settings()
    published_c = (session.query(Article)
                   .filter(Article.processing_status == "published",
                           Article.content_mode == "C")
                   .order_by(Article.discovered_at.asc(),
                             Article.id.asc()).all())
    if not published_c:
        return {"retired": 0, "gated": False, "reason": None, "slugs": []}
    new_mode_a = (session.query(Article)
                  .join(Source, Source.id == Article.source_id)
                  .filter(Article.processing_status == "published",
                          Article.content_mode == "A",
                          Source.slug != _PRE_EXISTING_VERBATIM_SLUG)
                  .count())
    if new_mode_a < min_new_mode_a:
        return {"retired": 0, "gated": True,
                "reason": (f"only {new_mode_a} published Mode A "
                           f"article(s) from verbatim sources other "
                           f"than The Conversation (need "
                           f"{min_new_mode_a}); summaries stay until "
                           f"the new pool is verified publishing"),
                "slugs": []}
    slugs: list[str] = []
    for article in published_c:
        result = unpublish_article(article, session)
        if result.get("status") == "unpublished":
            slugs.append(article.slug)
    session.flush()
    return {"retired": len(slugs), "gated": False, "reason": None,
            "slugs": slugs}


def retire_old_articles(session: Session) -> dict:
    """Retire every article older than the newest-only cutoff
    (owner order 2026-12-01: the site keeps only the newest).

    * Published articles go to ``rejected`` (terminal — they never
      re-enter the publish queue) with their ``published_url``
      cleared and a ``publication_logs`` row
      (``action="retired_old"``), so they leave the live site on
      the next sitegen. ``rejected`` — not ``extracted`` — because
      the publish gate would refuse them every cycle if they went
      back into review.
    * Extracted (unpublished, waiting) articles also go to
      ``rejected``: the extracted backlog must not re-accumulate,
      and a rejected article is never selected by publish, rewrite
      or image rescue. Any pending extract job for one is
      cancelled (a completed job is history and is left alone).

    This is the safety net for articles that "somehow get in"
    (published before the rule landed, or re-discovered late with
    an old source date). After the one-time purge it normally
    finds nothing. Flushes; the caller commits.

    Returns ``{"retired_old": n, "retired_extracted": m,
    "slugs": [...]}``.
    """
    from backend.app.models import ProcessingJob

    slugs: list[str] = []
    retired_extracted = 0
    rejected_ids: set[int] = set()
    rows = (session.query(Article)
            .filter(Article.processing_status.in_(
                ("published", "extracted")))
            .order_by(Article.discovered_at.asc(),
                      Article.id.asc()).all())
    for article in rows:
        if not is_too_old(article):
            continue
        was_published = article.processing_status == "published"
        old_url = article.published_url
        article.processing_status = "rejected"
        article.published_url = None
        rejected_ids.add(article.id)
        if was_published:
            session.add(PublicationLog(
                article_id=article.id, action="retired_old",
                destination=old_url,
                detail=("retired by the newest-only rule (owner order "
                        "2026-12-01); article predates the cutoff")))
            slugs.append(article.slug)
        else:
            retired_extracted += 1
    if rejected_ids:
        # Cancel pending extract jobs for the rejected rows: a job
        # that later ran would extract the article back to
        # 'extracted' and resurrect it into the queue.
        pending = (session.query(ProcessingJob)
                   .filter(ProcessingJob.status.in_(
                       ("pending", "queued", "processing",
                        "retry_scheduled")))
                   .all())
        for job in pending:
            payload = job.payload or {}
            if payload.get("article_id") in rejected_ids:
                job.status = "cancelled"
    session.flush()
    return {"retired_old": len(slugs),
            "retired_extracted": retired_extracted,
            "slugs": slugs}


def main(argv: list[str] | None = None) -> int:
    """``python -m backend.app.services.publishing_engine
    --unpublish <id> --db <path> [--out <dist/>]`` — unpublish one
    article and regenerate the site (its page disappears from
    ``dist/`` at once; the live site loses it on the next deploy).
    Exit 0 on ``unpublished``, 1 on refusal, 2 when the article is
    not found."""
    import argparse
    import json
    from pathlib import Path

    from backend.app.database import get_engine, get_session
    from backend.app.migrate import migrate as run_migrations

    parser = argparse.ArgumentParser(
        description="Unpublish one article (Phase 10 manual operation).")
    parser.add_argument("--unpublish", type=int, required=True,
                        help="articles.id to unpublish")
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite DB path (default: ANE_DB_PATH / data/ane.db)")
    parser.add_argument("--out", type=Path, default=None,
                        help="Site output directory (default: ANE_DIST_DIR / dist)")
    parser.add_argument("--site-url", default="https://usnews7.com",
                        help="Canonical site URL (default: https://usnews7.com)")
    args = parser.parse_args(argv)
    # Phase 11: the id comes from the command line — validate it
    # before it reaches a query (exit 2 on an invalid id).
    from backend.app.security.validation import validate_id
    try:
        validate_id(args.unpublish)
    except ValueError as exc:
        print(json.dumps({"status": "invalid_id", "error": str(exc)},
                         indent=2))
        return 2
    settings = load_settings()
    db_path = args.db or settings.db_path
    out_dir = args.out or settings.dist_dir
    run_migrations(db_path)
    engine = get_engine(settings, db_path=db_path)
    try:
        with get_session(engine) as session:
            article = session.get(Article, args.unpublish)
            if article is None:
                print(json.dumps(
                    {"status": "not_found", "article_id": args.unpublish,
                     "error": "no article with that id"}, indent=2))
                return 2
            result = unpublish_article(article, session)
            print(json.dumps(result, indent=2, default=str))
            if result["status"] != "unpublished":
                return 1
        # Regenerate the site so the article page leaves dist/ now.
        # Lazy import: sitegen.build imports this module.
        from backend.app.sitegen.build import build_site
        site_stats = build_site(db_path, out_dir, site_url=args.site_url,
                                settings=settings)
        print(json.dumps({"site_regenerated": site_stats}, indent=2,
                         default=str))
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
