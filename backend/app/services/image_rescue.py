"""Image rescue (2026-11-30; revised 2026-12-01): give extracted
Mode A articles the stored HD featured image the publish gate
requires, using the same image chain as the Mode R rewrite
(Wikimedia Commons event photo first, Openverse real photo
second) — instead of refusing them forever for
``missing_featured_image``.

Why it exists: the publish gate demands a stored HD image for Mode A,
but the feed pipeline only stores an image when the feed itself
supplies a usable one. Sources whose feeds carry no image (e.g. DOJ
press releases) therefore piled up as ``extracted`` Mode A rows and
were refused by the gate every cycle — 826 refusals in four hours —
while also clogging the publish queue ahead of fresh major news
(the publish pre-check now skips them, so they no longer consume a
slot; this step is what actually unblocks them).

Rules, all inherited from the existing image chain and owner law:

* Commons photo first, only on the same event/period match, then
  an Openverse real photo (commercial-use licence), then the feed
  image — the chain in :mod:`backend.app.services.rewrite_images`
  decides; this step only stores a result that is a real file
  meeting the HD bar (``settings.hd_min_width``, 1130 px). A
  feed-only (remote) result cannot be a featured image, so it
  rescues nothing. NO AI illustrations (removed 2026-12-01,
  owner order: real photos only).
* Never an imageless publish: an article is rescued only when a
  stored image is actually linked as its hero; otherwise it stays
  ``extracted`` and is retried in a later cycle.
* Capped small per cycle (default 2) — the rescue must never
  stretch the collect cycle. Oldest first: the backlog drains in
  order.
* The stored image is a normal ``Image`` row + ``ArticleImage``
  hero link, so :func:`publishing_engine.featured_image` finds it
  exactly like a feed-supplied hero. The ``Image.url`` is the
  photo's Commons/Openverse URL (honest provenance; the URL column
  is unique, so a shared image is re-linked, never duplicated).
* Never raises: a failure is data in the returned stats, and the
  cycle continues to sitegen.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from backend.app.database import get_engine, get_session
from backend.app.models import Article, ArticleImage, ArticleMetadata, Image
from backend.app.services.newest import is_too_old
from backend.app.services.publishing_engine import featured_image
from backend.app.services.rewrite_images import fetch_rewrite_image
from backend.worker.extractor import word_count

#: Default rescues per cycle. Small on purpose: the rescue must
#: never stretch the collect cycle.
DEFAULT_RESCUE_PER_CYCLE = 2


def _log(event: str, level: str = "INFO", **fields) -> None:
    """One structured JSON line on stdout."""
    record = {"ts": datetime.now(timezone.utc).isoformat(),
              "level": level, "component": "image_rescue",
              "event": event}
    record.update(fields)
    print(json.dumps(record, default=str))


def _permission_status(kind: str, credit: str | None) -> str:
    """``Image.permission_status`` for a rescued image: the licence
    when the credit names it, else ``unknown``. Both legs are real
    photos with a recorded licence (Commons or Openverse)."""
    text = (credit or "").lower()
    if "public domain" in text or "cc0" in text:
        return "public_domain"
    if "cc " in text or text.startswith("cc"):
        return "cc"
    return "unknown"


def _feed_image_url(session, article: Article) -> str | None:
    metadata = (session.query(ArticleMetadata)
                .filter(ArticleMetadata.article_id == article.id).first())
    if metadata is None or not metadata.extra:
        return None
    url = metadata.extra.get("image_url")
    return url if isinstance(url, str) and url.strip() else None


def _rescue_one(engine, article_id: int, settings) -> bool:
    """Attach a stored HD image to one extracted Mode A article.
    Returns True when the article now has a featured image."""
    with get_session(engine) as session:
        article = session.get(Article, article_id)
        if article is None or article.processing_status != "extracted":
            return False
        if featured_image(article, session, settings) is not None:
            return True
        result = fetch_rewrite_image(
            title=article.title or "",
            source_text=(article.body_text or "")[:2000],
            published_at=(article.original_published_at
                          or article.published_at),
            feed_image_url=_feed_image_url(session, article),
            images_dir=settings.images_dir,
            min_width=settings.hd_min_width)
        if result.local_path is None or not result.source_url:
            return False
        if (result.width or 0) < settings.hd_min_width:
            return False
        image = (session.query(Image)
                 .filter(Image.url == result.source_url).first())
        if image is None:
            image = Image(
                url=result.source_url,
                width=result.width, height=result.height,
                local_path=result.local_path,
                credits=result.credit,
                permission_status=_permission_status(
                    result.kind, result.credit),
                source_id=article.source_id)
            session.add(image)
            session.flush()
        link = (session.query(ArticleImage)
                .filter(ArticleImage.article_id == article.id,
                        ArticleImage.image_id == image.id,
                        ArticleImage.role == "hero").first())
        if link is None:
            session.add(ArticleImage(
                article_id=article.id, image_id=image.id,
                role="hero", position=0))
        session.flush()
        session.commit()
        return featured_image(article, session, settings) is not None


def run_image_rescue_step(engine, settings,
                          limit: int = DEFAULT_RESCUE_PER_CYCLE) -> dict:
    """Rescue up to ``limit`` extracted Mode A articles per cycle.
    Returns ``{"attempted", "rescued", "failed", "errors"}``.
    Never raises."""
    stats: dict = {"attempted": 0, "rescued": 0, "failed": 0,
                   "errors": []}
    try:
        with get_session(engine) as session:
            pool = (session.query(Article)
                    .filter(Article.processing_status == "extracted",
                            Article.content_mode == "A")
                    .order_by(Article.discovered_at.asc(),
                              Article.id.asc())
                    .limit(limit * 4).all())
            jobs: list[int] = []
            for article in pool:
                # Newest-only rule (owner order 2026-12-01): an
                # old article can never publish, so rescuing it
                # would spend a scarce image lookup on a story the
                # site will never show.
                if is_too_old(article):
                    continue
                if word_count(article.body_text or "") < settings.min_word_count:
                    continue
                if featured_image(article, session, settings) is not None:
                    continue
                jobs.append(article.id)
                if len(jobs) >= limit:
                    break
    except Exception as exc:  # noqa: BLE001 - rescue never fails a cycle
        stats["errors"].append(repr(exc))
        return stats
    for article_id in jobs:
        stats["attempted"] += 1
        try:
            rescued = _rescue_one(engine, article_id, settings)
        except Exception as exc:  # noqa: BLE001 - one article never stops the step
            stats["failed"] += 1
            stats["errors"].append(f"article {article_id}: {exc!r}"[:300])
            _log("failed", article_id=article_id, error=str(exc)[:200])
            continue
        if rescued:
            stats["rescued"] += 1
            _log("rescued", article_id=article_id)
        else:
            stats["failed"] += 1
            stats["errors"].append(
                f"article {article_id}: no image available "
                f"(no Commons/Openverse real photo, no feed image)")
            _log("no_image", level="WARNING", article_id=article_id)
    return stats
