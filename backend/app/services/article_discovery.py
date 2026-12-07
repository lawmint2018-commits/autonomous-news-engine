"""Article discovery for the Autonomous News Engine (Phase 4).

The single entry point for turning one normalised feed item (as
produced by Phase 3's parser) into a stored article. The pipeline:

1. Normalise the item's URL with the canonical normaliser
   (:mod:`backend.app.services.url_normalizer`).
2. Compute the exact fingerprint
   (:func:`backend.app.services.fingerprints.exact_fingerprint`).
3. Exact-duplicate check (:func:`duplicate_detector.find_exact`).
   A hit with an unchanged headline returns the existing article —
   nothing is inserted, no job is enqueued. A hit whose headline
   changed (case/whitespace-insensitive comparison) updates the
   stored headline, sets ``updated_at``, and writes an
   ``article_versions`` row (extractor ``headline_update``) — Phase
   12 fix F1. The slug and ``published_url`` are never changed by a
   headline update. This is what makes discovery idempotent.
4. Insert a new ``articles`` row: stable internal ID (``uuid4().hex``,
   stored in ``public_id``), discovery/publication timestamps, status
   ``discovered``, content mode from :func:`permission_manager.mode_for`
   (``A`` only when the source allows full-text republication, ``C``
   when the source's ``publication_rules`` say so, otherwise ``B`` —
   and ``B`` is never publishable, see ``publishing_engine.publish_gate``),
   plus a 1:1 ``article_metadata`` row (author, language,
   categories, image URL, feed guid).
5. Enqueue one ``extract`` job (priority ``high`` when the article was
   published within the last hour, else ``normal``) — except for Mode B
   articles (2026-11-30 real-time sync): a Mode B article is complete
   from the feed alone (headline + feed excerpt + feed image URL +
   link-out) and its article page is NEVER scraped, so no extract job
   is enqueued; the article is marked ``extracted`` at discovery and
   publish_ready can publish it in the same cycle.
6. Near-duplicate check + story grouping
   (:func:`duplicate_detector.check_and_link`): a near hit links the
   articles into a story group; both articles are kept, nothing is
   deleted or merged.
7. Same-event fingerprint (#51 CLUSTER-1PAGE): the dated (names,
   verbs) core of the headline is stored in
   ``article_metadata.extra["event_fingerprint"]`` at ingest, so
   the publish gate can refuse a second page for the same event
   and the duplicate purge can group one event's stories. It is
   grouping metadata only — it never changes the title or slug.

``discover()`` is idempotent: calling it twice with the same item
(even with different tracking parameters on the URL) inserts one
article and enqueues one job. It is also budget-aware: when a per-run
budget (``budget`` / ``cap``) is supplied — the monitor passes its
``max_new_articles_per_run`` budget — exact duplicates never consume
budget, and a new item past the cap is reported as ``skipped_cap``
without being inserted.

No network access. The caller owns the session/transaction (the
monitor commits the cycle); this module only flushes, never commits.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from backend.app.models import (
    Article,
    ArticleMetadata,
    ArticleVersion,
    ProcessingJob,
    Source,
)
from backend.app.services import duplicate_detector
from backend.app.services.feed_parser import FeedItem
from backend.app.services.fingerprints import (
    event_fingerprint,
    exact_fingerprint,
)
from backend.app.services.major import is_commerce, is_outlet_branded
from backend.app.services.permission_manager import apply_mode, mode_for
from backend.app.services.source_scrub import scrub_dek_leaks
from backend.app.services.url_normalizer import normalize_url

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_HIGH_PRIORITY_AGE = timedelta(hours=1)


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _utcnow_aware() -> datetime:
    return datetime.now(timezone.utc)


def _naive(dt: datetime | None) -> datetime | None:
    """SQLite stores naive UTC; convert an aware datetime, pass None through."""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _normalize_headline(title: str | None) -> str:
    """Headline comparison form (Phase 12 fix F1): case-folded with
    whitespace collapsed and ends stripped. Case-only or
    whitespace-only edits are NOT headline changes; any other
    difference is."""
    return " ".join(str(title or "").split()).casefold()


def _next_version_number(article: Article, session: Session) -> int:
    """Next ``article_versions.version_number`` for an article
    (1 when it has no versions yet). Same rule as the extractor's
    version writer (:mod:`backend.app.services.content_processor`)."""
    latest = (session.query(ArticleVersion)
              .filter(ArticleVersion.article_id == article.id)
              .order_by(ArticleVersion.version_number.desc()).first())
    return (latest.version_number + 1) if latest is not None else 1


def make_slug(title: str, fallback: str) -> str:
    """URL slug from a title; falls back to a hash fragment when the
    title yields nothing usable."""
    slug = _SLUG_RE.sub("-", title.lower()).strip("-")[:120].strip("-")
    if slug:
        return slug
    return "article-" + hashlib.sha256(fallback.encode("utf-8")).hexdigest()[:12]


# ---------------------------------------------------------------------------
# Item access (accepts a FeedItem or a plain dict with the same keys)
# ---------------------------------------------------------------------------

def _item_field(item: Any, name: str, default: Any = None) -> Any:
    if isinstance(item, dict):
        if name == "link":
            return item.get("link") or item.get("url") or default
        return item.get(name, default)
    return getattr(item, name, default)


def _coerce_item_datetime(value: Any) -> datetime | None:
    """Accept a datetime, an ISO-8601 string, or None."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            return datetime.fromisoformat(text)
        except ValueError:
            return None
    return None


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------

def discover(item: FeedItem | dict, source: Source, session: Session, *,
             now: datetime | None = None,
             dry_run: bool = False,
             budget: dict | None = None,
             cap: int | None = None,
             per_source_cap: int | None = None) -> dict:
    """Discover one feed item. Returns a result dict::

        {"outcome": "new" | "exact_duplicate" | "updated_headline"
                    | "skipped_cap" | "skipped_no_link"
                    | "skipped_commerce" | "skipped_branded",
         "article": Article | None,   # the new or the existing row
         "is_new": bool,              # True only when a row was (or,
                                      # in dry-run, would be) inserted
         "job": ProcessingJob | None, # the enqueued extract job
         "story": Story | None,       # story group created/reused
         "near_duplicates": [...],    # near-duplicate candidates found
         "public_id": str | None,     # stable internal ID (uuid hex)
         "normalized_url": str}       # canonical URL used for dedup

    Outcomes:

    * ``new`` — a row was inserted (or, in dry-run, would be) and an
      extract job enqueued (or counted, in dry-run) — except for a
      Mode B article, which is complete from the feed and enqueues no
      job (it is marked ``extracted`` at discovery instead).
    * ``exact_duplicate`` — the item is already stored and its
      headline is unchanged (case/whitespace-insensitive); the
      existing row is returned, nothing is inserted, no job is
      enqueued, and no budget is consumed.
    * ``updated_headline`` (Phase 12 fix F1) — the item is already
      stored but its headline changed: the stored headline is
      updated, ``updated_at`` is set to ``now``, and an
      ``article_versions`` row records the change (old headline →
      new headline, extractor ``headline_update``). The slug and
      ``published_url`` are NEVER changed by a headline update, so a
      published article keeps its public URL. No job is enqueued
      and no budget is consumed. In dry-run mode the outcome is
      reported but nothing is written.
    * ``skipped_cap`` — a genuinely new item, but the per-run budget
      is spent; nothing is inserted. Two budget legs, checked in
      this order: the per-source cap (``per_source_cap`` — a single
      source may not take more than its share of a run, so a
      fast-publishing source cannot starve the rest of the
      registry; the BBC-dominance root cause, 2026-11-30), then the
      global cap (``cap``). The result carries ``cap_reason`` —
      ``"per_source"`` or ``"global"`` — so the monitor can tell
      which leg stopped the item. Exact duplicates never consume
      either budget.
    * ``skipped_no_link`` — the item has no link, so it has no stable
      identity; nothing is inserted.
    * ``skipped_branded`` — another outlet's branded editorial,
      recipe column or reader callout (owner order 2026-12-07);
      rejected at ingest for the same reason as commerce.
    * ``skipped_commerce`` — the item is a shopping / deals /
      gift-guide story (Fix 1, owner order 2026-12-03): commerce is
      rejected at ingest, before the duplicate check and before any
      budget is consumed, so it is never stored, never enqueued and
      never published. A headline update that would turn a stored
      story's title into a commerce title is likewise refused — the
      stored (news) title stays. The caller (feed_monitor) ignores
      this outcome: it counts neither as new nor as skipped-by-cap.

    In dry-run mode nothing is written: ``new`` means "would insert",
    ``article``/``job``/``story`` are None, and no story grouping
    runs — but the exact-duplicate check and the budget accounting
    still run, so a dry run reports the same counts a real run would.
    """
    now = now or _utcnow_naive()
    link = _item_field(item, "link") or ""
    title = _item_field(item, "title") or ""
    guid = _item_field(item, "guid") or ""
    if not link:
        return {"outcome": "skipped_no_link", "article": None,
                "is_new": False, "job": None, "story": None,
                "near_duplicates": [], "public_id": None,
                "normalized_url": ""}

    normalized, _fingerprint_input = normalize_url(link)
    fingerprint = exact_fingerprint(normalized, title)

    # Commerce filter (Fix 1, owner order 2026-12-03): a shopping /
    # deals / gift-guide item is rejected at ingest — before the
    # duplicate check, before any budget is consumed and before any
    # row is inserted — so it can never be published. The check
    # runs on the feed title + URL (the same
    # :func:`backend.app.services.major.is_commerce` rule the
    # news-sitemap exclusion and the purge script use), so the
    # three agree on what "commerce" means. Checked here, not in
    # the monitor, because discover() is the single entry point
    # for turning a feed item into a stored article.
    if is_outlet_branded(
            title, author=_item_field(item, "author") or "",
            url=link, categories=_item_field(item, "categories") or []):
        return {"outcome": "skipped_branded", "article": None,
                "is_new": False, "job": None, "story": None,
                "near_duplicates": [], "public_id": None,
                "normalized_url": normalized}
    if is_commerce(title, url=link):
        return {"outcome": "skipped_commerce", "article": None,
                "is_new": False, "job": None, "story": None,
                "near_duplicates": [], "public_id": None,
                "normalized_url": normalized}
    published_at = _naive(_coerce_item_datetime(
        _item_field(item, "published_at")))
    updated_at = _naive(_coerce_item_datetime(
        _item_field(item, "updated_at")))
    public_id = uuid.uuid4().hex

    # Transient article carrying everything the exact check needs.
    transient = Article(
        source_id=source.id,
        canonical_url=normalized,
        normalized_url=normalized,
        original_url=link,
        slug=make_slug(title, normalized),
        title=title or "(untitled)",
        fingerprint=fingerprint,
        public_id=public_id,
        discovered_at=now,
        published_at=published_at,
        modified_at=updated_at,
        processing_status="discovered",
        # The mode comes from mode_for, not a hard-coded A/B
        # ternary: a source whose publication_rules set
        # content_mode "C" is discovered as Mode C, so the
        # independent-article path applies from discovery onward.
        # Unconfigured sources still map to B (the safe default).
        content_mode=mode_for(source, session),
        # Dek-leak scrub (Phase 38): the feed description is the
        # stored summary — the dek for Mode A/B — and a WordPress
        # feed can end it with "... […] The post {TITLE} appeared
        # first on {SITE}." Stripped here, at ingest, so the leak
        # never reaches the DB; the publish scrub is the backstop
        # for rows discovered before this rule existed.
        summary=scrub_dek_leaks(
            _item_field(item, "description") or None),
        permission_full_text=bool(source.permission_full_text),
        permission_images=bool(source.permission_images),
    )
    # Exact check via a dict: the Article model has no `guid` column
    # (the guid lives in article_metadata.extra after insert), so the
    # publisher-article-ID leg of find_exact needs the guid passed
    # explicitly here. The transient Article above carries the same
    # values for the insert.
    existing = duplicate_detector.find_exact({
        "source_id": source.id,
        "canonical_url": normalized,
        "normalized_url": normalized,
        "fingerprint": fingerprint,
        "guid": guid,
    }, session)
    if existing is not None:
        # Phase 12 fix F1: an exact duplicate whose headline changed
        # is NOT silently ignored — the stored headline is updated
        # and the change is versioned. A headline that only differs
        # in case/whitespace is unchanged: exact_duplicate as before.
        # Slug and published_url are never touched here, so a
        # published article keeps its public URL.
        new_title = title or "(untitled)"
        if _normalize_headline(new_title) != _normalize_headline(
                existing.title or ""):
            # Commerce filter (Fix 1): a headline update that would
            # turn a stored story into a commerce title is refused
            # — the stored (news) title stays, nothing is written.
            if is_outlet_branded(
                    new_title,
                    author=_item_field(item, "author") or "",
                    url=link,
                    categories=_item_field(item, "categories") or []):
                return {"outcome": "skipped_branded",
                        "article": existing, "is_new": False,
                        "job": None, "story": None,
                        "near_duplicates": [],
                        "public_id": existing.public_id,
                        "normalized_url": normalized}
            if is_commerce(new_title, url=link):
                return {"outcome": "skipped_commerce",
                        "article": existing, "is_new": False,
                        "job": None, "story": None,
                        "near_duplicates": [],
                        "public_id": existing.public_id,
                        "normalized_url": normalized}
            if dry_run:
                return {"outcome": "updated_headline", "article": existing,
                        "is_new": False, "job": None, "story": None,
                        "near_duplicates": [],
                        "public_id": existing.public_id,
                        "normalized_url": normalized}
            old_title = existing.title
            existing.title = new_title
            # The fingerprint is defined as the hash of the normalised
            # URL + normalised title, so it tracks the headline;
            # otherwise the stored fingerprint would contradict its
            # own definition after the update.
            existing.fingerprint = fingerprint
            existing.updated_at = now
            session.add(ArticleVersion(
                article_id=existing.id,
                version_number=_next_version_number(existing, session),
                body_text=existing.body_text,
                word_count=existing.word_count,
                extractor="headline_update",
                extraction_evidence={
                    "headline_update": True,
                    "old_headline": old_title,
                    "new_headline": new_title,
                },
            ))
            session.flush()
            return {"outcome": "updated_headline", "article": existing,
                    "is_new": False, "job": None, "story": None,
                    "near_duplicates": [],
                    "public_id": existing.public_id,
                    "normalized_url": normalized}
        return {"outcome": "exact_duplicate", "article": existing,
                "is_new": False, "job": None, "story": None,
                "near_duplicates": [], "public_id": existing.public_id,
                "normalized_url": normalized}

    # Per-source cap first: a source that already took its share of
    # this run contributes nothing more, however much global budget
    # is left. Per-source counts live in budget["per_source"],
    # keyed by source id; the monitor owns the dict for the run.
    if (budget is not None and per_source_cap is not None
            and budget.get("per_source", {}).get(source.id, 0)
            >= per_source_cap):
        budget["skipped_cap"] = budget.get("skipped_cap", 0) + 1
        return {"outcome": "skipped_cap", "article": None,
                "is_new": False, "job": None, "story": None,
                "near_duplicates": [], "public_id": None,
                "normalized_url": normalized,
                "cap_reason": "per_source"}
    if budget is not None and cap is not None and budget.get("new", 0) >= cap:
        budget["skipped_cap"] = budget.get("skipped_cap", 0) + 1
        return {"outcome": "skipped_cap", "article": None,
                "is_new": False, "job": None, "story": None,
                "near_duplicates": [], "public_id": None,
                "normalized_url": normalized,
                "cap_reason": "global"}
    if budget is not None:
        budget["new"] = budget.get("new", 0) + 1
        per_source = budget.setdefault("per_source", {})
        per_source[source.id] = per_source.get(source.id, 0) + 1

    if dry_run:
        return {"outcome": "new", "article": None, "is_new": True,
                "job": None, "story": None, "near_duplicates": [],
                "public_id": public_id, "normalized_url": normalized}

    session.add(transient)
    session.flush()  # assigns transient.id
    extra: dict[str, Any] = {}
    # Same-event fingerprint (#51 CLUSTER-1PAGE): the dated
    # (names, verbs) core of the headline, stored at ingest so
    # the publish gate and the duplicate purge can group one
    # event's stories without recomputing it — and so a second
    # story on the same event is recognisable before it ships.
    # It never changes the title or the slug; it is grouping
    # metadata only.
    extra["event_fingerprint"] = event_fingerprint(
        title, published_at)
    categories = _item_field(item, "categories") or []
    if categories:
        extra["categories"] = list(categories)
    image_url = _item_field(item, "image_url") or ""
    if image_url:
        extra["image_url"] = image_url
    if guid:
        extra["guid"] = guid  # publisher article ID, for exact matching
    session.add(ArticleMetadata(
        article_id=transient.id,
        author=_item_field(item, "author") or None,
        language=source.language,
        extra=extra or None,
    ))
    # Mode B fast path (2026-11-30 real-time sync): the article is
    # complete from the feed alone — headline + feed excerpt + the
    # feed image URL already stored in metadata.extra + link-out —
    # and its article page is NEVER scraped, so no extract job is
    # enqueued. apply_mode caps the excerpt (200 chars) and clears
    # any body; the article is marked "extracted" so publish_ready
    # can publish it in the same cycle it was discovered. The
    # publish gate still refuses it when the feed carried no usable
    # excerpt, so nothing excerpt-less can publish.
    if transient.content_mode == "B":
        apply_mode(transient, source, {}, session=session)
        transient.processing_status = "extracted"
        session.flush()
        source.last_discovered_at = now
        linked = duplicate_detector.check_and_link(
            transient, session, now=now)
        return {"outcome": linked["outcome"], "article": transient,
                "is_new": True, "job": None, "story": linked["story"],
                "near_duplicates": linked["candidates"],
                "public_id": public_id, "normalized_url": normalized}
    priority = "normal"
    if published_at is not None:
        pub_aware = published_at.replace(tzinfo=timezone.utc)
        if _utcnow_aware() - pub_aware <= _HIGH_PRIORITY_AGE:
            priority = "high"
    job = ProcessingJob(
        job_type="extract", priority=priority, status="pending",
        payload={"article_id": transient.id, "public_id": public_id,
                 "source_id": source.id, "canonical_url": normalized},
    )
    session.add(job)
    session.flush()
    source.last_discovered_at = now

    linked = duplicate_detector.check_and_link(transient, session, now=now)
    return {"outcome": linked["outcome"], "article": transient,
            "is_new": True, "job": job, "story": linked["story"],
            "near_duplicates": linked["candidates"],
            "public_id": public_id, "normalized_url": normalized}
