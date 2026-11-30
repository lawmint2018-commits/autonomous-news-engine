"""Mode R rewrite worker — the four dedicated per-source workers.

"Continuous" is the existing ~5-minute self-chaining collect
cadence: there is no persistent process (zero budget, Actions
only). Each cycle the worker runs AFTER publish and BEFORE
sitegen, inside a wall-clock budget, so a rewrite can never delay
a fresh item going live in excerpt form first.

Queue (per cycle, fresh first, backfill after), priority-ordered:
* fresh major — published Mode B articles from the big four whose
  rewrite is pending and that were published in the last 2 hours,
  newest first; "major" is the homepage rule (news section, not
  commerce — see backend/app/services/major.py);
* fresh mention-carrying — a visible source name in a live excerpt
  is cleared soonest by rewriting it;
* fresh minor (commerce/deals) after those;
* backfill — all other pending rewrites, oldest first within the
  same major/mention rank.
At most ``settings.rewrite_per_source_per_cycle`` (default 3)
jobs finish per source per cycle, so ~12 rewrites/cycle across the
four sources. Failed jobs retry with backoff up to
``settings.rewrite_max_attempts`` attempts, then park as failed
with the excerpt still live — a failure never unpublishes a story.
Non-major articles are never newly queued (they stay excerpts on
their section pages — rewriting a deals list would spend a scarce
rewrite call on a story the homepage never shows); stories already
pending before that rule landed rank last instead, so no DB edit
is needed for them.

Up to 6 worker threads run jobs in parallel (the per-source caps
still apply, and the round-robin submission order means the first
wave is every source's freshest job). Workers share one AI-image
pace clock and one lock, so parallel workers never fire two
Pollinations image calls at once (1 per 45 s per IP on the free
tier); Pollinations text calls share one module-level pace lock
too.

One job:
1. fetch the full article with the trafilatura ladder
   (``extraction.extract_url``); a paywall/block/short text keeps
   the excerpt and requeues (never a bypass, never a failure of
   the cycle);
2. rewrite through the provider chain (GitHub Models, then
   Pollinations text), validating every draft (title exact, no
   verbatim sentences, no invented quotes, no source mention, no
   banned phrasing, SEO key terms present); one stricter retry
   per provider on a validation failure;
3. image chain (Commons event photo -> AI illustration -> feed
   image); if text is ready but no image exists yet, the rewrite
   is stored and the job waits as ``image_pending`` — the item
   stays in excerpt form until an image is ready.
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy.orm import Session

from backend.app.config import Settings
from backend.app.models import Article, ArticleMetadata, Source
from backend.app.services import extraction as extraction_mod
from backend.app.services.classifier import classify
from backend.app.services.major import is_major
from backend.app.services.rewrite import (
    BIG4_SOURCE_NAMES,
    build_prompt,
    build_retry_prompt,
    find_source_mentions,
    title_keywords,
    validate_rewrite,
)
from backend.app.services.rewrite_images import fetch_rewrite_image
from backend.app.services.rewrite_providers import build_providers

#: Fresh = published within this long (fresh rewrites go first).
FRESH_WINDOW = timedelta(hours=2)

#: Rewrite statuses.
PENDING = "pending"
IMAGE_PENDING = "image_pending"
DONE = "done"
FAILED = "failed"


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def big4_source_ids(session: Session) -> set[int]:
    """IDs of the four monitored sources (by registry name)."""
    rows = (session.query(Source.id)
            .filter(Source.name.in_(BIG4_SOURCE_NAMES)).all())
    return {row[0] for row in rows}


def _is_major_article(article: Article, source: Source | None) -> bool:
    """The homepage major rule for one article, from its title,
    summary and source category (no feed categories here — this is
    a ranking signal for the queue; the authoritative ``major``
    flag is computed in the sitegen with the full article dict)."""
    classified = classify({
        "title": article.title or "",
        "summary": article.summary,
        "body_text": article.body_text,
        "category": (source.category or "general") if source else "general",
        "feed_categories": [],
        "source_name": source.name if source else "Unknown source",
    })
    return is_major(article.title, classified["section"],
                    classified["topics"],
                    article.original_url or article.canonical_url)


def enqueue_backfill(session: Session) -> int:
    """Queue every published MAJOR Mode B big-four article that has
    never been queued for a rewrite. Idempotent: only
    ``rewrite_status`` ``'none'`` rows move to ``'pending'``.
    Minor (commerce/deals) articles are never queued — rewriting
    a deals list would spend a scarce rewrite call on a story the
    homepage never shows; they stay excerpts on their section
    pages. Returns the count queued."""
    ids = big4_source_ids(session)
    if not ids:
        return 0
    sources = {s.id: s for s in session.query(Source)
               .filter(Source.id.in_(ids)).all()}
    candidates = (session.query(Article)
                  .filter(Article.processing_status == "published",
                          Article.content_mode == "B",
                          Article.rewrite_status == "none",
                          Article.source_id.in_(ids)).all())
    major_ids = [a.id for a in candidates
                 if _is_major_article(a, sources.get(a.source_id))]
    if not major_ids:
        return 0
    return (session.query(Article)
            .filter(Article.id.in_(major_ids))
            .update({"rewrite_status": PENDING},
                    synchronize_session=False))


def enqueue_on_publish(article: Article, source: Source | None) -> bool:
    """Mark a just-published MAJOR Mode B big-four article for
    rewrite. Called by the publisher; returns True when queued.
    Minor articles are not queued (see :func:`enqueue_backfill`)."""
    if (article.content_mode != "B" or source is None
            or source.name not in BIG4_SOURCE_NAMES):
        return False
    if not _is_major_article(article, source):
        return False
    if article.rewrite_status == "none":
        article.rewrite_status = PENDING
    return True


def _feed_image_url(session: Session, article: Article) -> str | None:
    metadata = (session.query(ArticleMetadata)
                .filter(ArticleMetadata.article_id == article.id).first())
    if metadata is None or not metadata.extra:
        return None
    url = metadata.extra.get("image_url")
    return url if isinstance(url, str) and url.strip() else None


def _select_jobs(session: Session, per_source_cap: int) -> list[Article]:
    """Pending rewrite jobs in priority order, capped per source:
    fresh major (last 2 h, newest first), then fresh mention-
    carrying, then fresh minor, then backfill in the same
    major-first order (oldest first within a rank)."""
    ids = big4_source_ids(session)
    if not ids:
        return []
    sources = {s.id: s for s in session.query(Source)
               .filter(Source.id.in_(ids)).all()}
    cutoff = _utcnow_naive() - FRESH_WINDOW
    fresh = (session.query(Article)
             .filter(Article.processing_status == "published",
                     Article.content_mode == "B",
                     Article.rewrite_status.in_([PENDING, IMAGE_PENDING]),
                     Article.source_id.in_(ids),
                     Article.published_at >= cutoff)
             .order_by(Article.published_at.desc()).all())
    backfill = (session.query(Article)
                .filter(Article.processing_status == "published",
                        Article.content_mode == "B",
                        Article.rewrite_status.in_([PENDING, IMAGE_PENDING]),
                        Article.source_id.in_(ids),
                        Article.published_at < cutoff)
                .order_by(Article.published_at.asc()).all())
    jobs: list[Article] = []
    per_source: dict[int, int] = {}
    # Major first: a fresh major story is what the homepage shows,
    # so it is rewritten first. Mention-carrying stories jump
    # within their major rank: a visible source name in a live
    # excerpt is cleared soonest by rewriting it. (sort is stable,
    # so the time order above survives within an equal rank.)
    def _rank(article: Article) -> tuple[int, int]:
        major = 0 if _is_major_article(
            article, sources.get(article.source_id)) else 1
        mention = 0 if find_source_mentions(
            f"{article.title or ''} {article.summary or ''}") else 1
        return (major, mention)
    ordered = sorted(fresh, key=_rank) + sorted(backfill, key=_rank)
    for article in ordered:
        used = per_source.get(article.source_id, 0)
        if used >= per_source_cap:
            continue
        per_source[article.source_id] = used + 1
        jobs.append(article)
    return jobs


def _rewrite_text(article: Article, source_text: str,
                  providers, settings: Settings) -> tuple[str | None, str, str]:
    """Run the provider chain with validation + one stricter retry
    per provider. Returns (rewrite_text, model_name, error)."""
    keywords = title_keywords(article.title)
    # Keep every provider's failure reason: otherwise the fallback's
    # error overwrites the primary's and hides the real cause (e.g.
    # "no GITHUB_TOKEN available" was invisible behind a Pollinations
    # 402 in the first live run).
    errors: list[str] = []
    for provider in providers:
        for attempt in (0, 1):
            prompt = (build_prompt(article.title, source_text, keywords)
                      if attempt == 0 else None)
            if attempt == 1:
                # Rebuild from the first draft's failure reason.
                problems = validate_rewrite(
                    title=article.title, source_text=source_text,
                    rewrite=last_text, min_words=settings.min_word_count)
                prompt = build_retry_prompt(
                    article.title, source_text, keywords,
                    "; ".join(problems) or "validation failed")
            result = provider.rewrite(prompt)
            if not result.ok:
                error = f"{provider.name}: {result.error}"
                errors.append(error)
                if not result.retryable:
                    break
                last_text = ""
                if attempt == 0:
                    continue
                break
            last_text = result.text
            problems = validate_rewrite(
                title=article.title, source_text=source_text,
                rewrite=result.text, min_words=settings.min_word_count)
            if not problems:
                return result.text, result.model, ""
            error = f"{provider.name} validation: {'; '.join(problems)}"
            errors.append(error)
            if attempt == 0:
                continue
            break
    return None, "", " | ".join(errors)


def _run_one_job(session: Session, article: Article, settings: Settings,
                 providers, state: dict) -> str:
    """Run one rewrite job. Returns the outcome: done / failed /
    image_pending / skipped. Commits are the caller's job; this
    function only mutates the row."""
    article.rewrite_attempts = (article.rewrite_attempts or 0) + 1
    article.rewrite_updated_at = _utcnow_naive()
    url = article.original_url or article.canonical_url

    # Text already validated and stored (image_pending retry): skip
    # re-extraction and go straight to the image chain.
    if article.rewrite_status == IMAGE_PENDING and article.rewrite_text:
        rewrite_text = article.rewrite_text
        model = article.rewrite_model or ""
    else:
        try:
            extraction_mod.configure(settings)
            # No image measuring: the rewrite image chain runs
            # separately (Commons / AI / feed image from the row),
            # and pick_best_image (up to 8 x 15 s) was the dominant
            # cost of a rewrite job on the runner.
            result = extraction_mod.extract_url(url, measure_images=False)
        except Exception as exc:  # noqa: BLE001 - extraction is data
            article.rewrite_error = f"extraction error: {exc!r}"[:500]
            return _fail_or_requeue(article, settings)
        text = (result.get("text") or "").strip()
        if result.get("fetch_status") not in (200, None) and not text:
            article.rewrite_error = (
                f"fetch HTTP {result.get('fetch_status')}: "
                f"{result.get('error') or ''}"[:500])
            return _fail_or_requeue(article, settings)
        if len(text.split()) < settings.min_word_count:
            article.rewrite_error = (
                f"source text too short ({len(text.split())} words)")
            return _fail_or_requeue(article, settings)
        try:
            from backend.app.services.block_detector import detect_block
            verdict = detect_block(
                result.get("html") or "", text,
                result.get("fetch_status"))
            if isinstance(verdict, dict) and verdict.get("blocked"):
                article.rewrite_error = "source page blocked/paywalled"
                return _fail_or_requeue(article, settings)
        except Exception:
            pass
        rewrite_text, model, error = _rewrite_text(
            article, text, providers, settings)
        if rewrite_text is None:
            article.rewrite_error = error[:500]
            return _fail_or_requeue(article, settings)
        article.rewrite_text = rewrite_text
        article.rewrite_model = model

    # Image chain (Commons event photo -> AI illustration -> feed).
    # Serialised behind one lock: the Pollinations free tier allows
    # 1 image per 45 s per IP, so parallel workers must never fire
    # two image calls at once (Commons downloads are fast; the lock
    # costs them nothing).
    with state["image_lock"]:
        image = fetch_rewrite_image(
            title=article.title, source_text="",
            published_at=article.original_published_at or article.published_at,
            feed_image_url=_feed_image_url(session, article),
            images_dir=settings.images_dir,
            min_width=settings.rewrite_min_width_px,
            last_ai_called=state["last_ai_called"],
            ai_images_used=state["ai_images_used"],
            ai_images_cap=settings.rewrite_max_images_per_cycle)
        if image.kind == "ai":
            state["ai_images_used"] += 1
    if image.kind in ("commons", "ai"):
        article.rewrite_image_kind = image.kind
        article.rewrite_image_local_path = image.local_path
        article.rewrite_image_url = None
        article.rewrite_image_credit = image.credit
    elif image.kind == "feed":
        article.rewrite_image_kind = "feed"
        article.rewrite_image_local_path = None
        article.rewrite_image_url = image.url
        article.rewrite_image_credit = None
    else:
        article.rewrite_status = IMAGE_PENDING
        article.rewrite_error = "no image available yet"
        return IMAGE_PENDING
    article.rewrite_status = DONE
    article.rewrite_error = None
    return DONE


def _fail_or_requeue(article: Article, settings: Settings) -> str:
    if (article.rewrite_attempts or 0) >= settings.rewrite_max_attempts:
        article.rewrite_status = FAILED
        return FAILED
    article.rewrite_status = PENDING
    return "failed"


def run_rewrite_step(engine, settings: Settings,
                     providers=None,
                     max_seconds: float | None = None,
                     per_source_cap: int | None = None) -> dict:
    """Run the rewrite step for one cycle. Bounded by wall-clock
    budget and per-source caps; never raises (a failure is data).

    SPEED (owner bar: a story live within ~10 minutes of feed
    publication): the step never delays fresh items — they go live
    in excerpt form in the publish step BEFORE this one — and the
    rewrite itself runs in parallel: up to 6 worker threads, each
    with its own session and provider chain, so the four sources
    never wait on each other. Within a source, jobs run in queue
    order (fresh major first, then backfill), so backfill never
    competes with fresh news from the same source. Image
    generation is serialised behind one lock (the Pollinations
    free tier allows 1 image per 45 s per IP). Per-job wall time
    is recorded; a job still running when the budget expires is
    left to its daemon thread and re-queued next cycle.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from backend.app.database import get_session

    import threading

    started = time.monotonic()
    budget = (settings.rewrite_max_seconds if max_seconds is None
              else max_seconds)
    cap = (settings.rewrite_per_source_per_cycle if per_source_cap is None
           else per_source_cap)
    stats: dict = {
        "enabled": bool(settings.rewrite_enabled),
        "backfill_queued": 0,
        "attempted": 0,
        "done": 0,
        "failed": 0,
        "image_pending": 0,
        "skipped_budget": 0,
        "by_kind": {"commons": 0, "ai": 0, "feed": 0},
        "by_source": {},
        "errors": [],
        "job_durations_s": [],
        "max_job_s": 0.0,
    }
    if not settings.rewrite_enabled:
        return stats
    token = os.environ.get("GITHUB_TOKEN")
    # Shared image state: one AI-image pace clock and one lock, so
    # parallel workers never fire two Pollinations image calls at
    # once (1 per 45 s per IP on the free tier).
    state = {"last_ai_called": [0.0], "ai_images_used": 0,
             "image_lock": threading.Lock()}

    def _provider_chain():
        if providers is not None:
            return providers
        return build_providers(token, settings.rewrite_model)

    def _run_job_thread(article_id: int, source_name: str) -> dict:
        """One job on its own session (engines are thread-safe;
        sessions are not shared across threads)."""
        job_started = time.monotonic()
        outcome = "failed"
        kind = ""
        error = ""
        try:
            with get_session(engine) as session:
                article = session.get(Article, article_id)
                if article is None:
                    return {"outcome": "failed", "error": "article gone",
                            "duration_s": 0.0, "kind": ""}
                try:
                    outcome = _run_one_job(
                        session, article, settings,
                        _provider_chain(), state)
                except Exception as exc:  # noqa: BLE001 - isolation
                    article.rewrite_error = repr(exc)[:500]
                    outcome = _fail_or_requeue(article, settings)
                kind = article.rewrite_image_kind or ""
                error = article.rewrite_error or ""
                session.commit()
        except Exception as exc:  # noqa: BLE001 - isolation
            error = repr(exc)
            outcome = "failed"
        return {"outcome": outcome, "error": error,
                "duration_s": round(time.monotonic() - job_started, 2),
                "kind": kind, "source_name": source_name}

    try:
        with get_session(engine) as session:
            stats["backfill_queued"] = enqueue_backfill(session)
            session.commit()
            jobs = _select_jobs(session, cap)
            job_rows = [(a.id,
                         (session.get(Source, a.source_id).name
                          if session.get(Source, a.source_id) else "?"))
                        for a in jobs]
        if not job_rows:
            stats["duration_s"] = round(time.monotonic() - started, 2)
            return stats
        # Up to 6 workers: sources run in parallel, and with a cap
        # of 3 per source two jobs from one source may run together
        # (each on its own session; image and Pollinations-text
        # calls stay serialised behind their shared pace locks).
        # Submission round-robins across sources, so the first wave
        # is every source's freshest job — a backfill job only
        # starts once a worker frees up.
        by_source: dict[str, list[tuple[int, str]]] = {}
        for article_id, name in job_rows:
            by_source.setdefault(name, []).append((article_id, name))
        ordered: list[tuple[int, str]] = []
        queues = [list(v) for v in by_source.values()]
        while any(queues):
            for queue in queues:
                if queue:
                    ordered.append(queue.pop(0))
        stats["attempted"] = len(ordered)
        executor = ThreadPoolExecutor(max_workers=min(6, len(ordered)))
        try:
            futures = {executor.submit(_run_job_thread, article_id, name):
                       (article_id, name)
                       for article_id, name in ordered}
            deadline = started + budget
            try:
                for future in as_completed(
                        futures, timeout=max(0.0, deadline - time.monotonic())):
                    try:
                        res = future.result()
                    except Exception as exc:  # noqa: BLE001 - timeouts are data
                        stats["skipped_budget"] += 1
                        stats["errors"].append(
                            f"{futures[future][0]}: job error: {exc!r}")
                        continue
                    stats["job_durations_s"].append(res["duration_s"])
                    stats["max_job_s"] = max(
                        stats["max_job_s"], res["duration_s"])
                    name = res["source_name"]
                    stats["by_source"][name] = (
                        stats["by_source"].get(name, 0) + 1)
                    if res["outcome"] == DONE:
                        stats["done"] += 1
                        if res["kind"] in stats["by_kind"]:
                            stats["by_kind"][res["kind"]] += 1
                    elif res["outcome"] == IMAGE_PENDING:
                        stats["image_pending"] += 1
                    else:
                        stats["failed"] += 1
                        if res["error"]:
                            stats["errors"].append(
                                f"{futures[future][0]}: {res['error']}")
            except TimeoutError:
                # Budget expired: futures still running keep their
                # daemon threads; their commits (if any) land next
                # cycle and the jobs re-queue.
                done_ids = set()
                for future in list(futures):
                    if future.done():
                        done_ids.add(futures[future][0])
                stats["skipped_budget"] = sum(
                    1 for _id, _name in ordered if _id not in done_ids)
        finally:
            # Never block the cycle on a hung job: daemon threads
            # finish on their own; shutdown(wait=False) returns at
            # once. (No `with` here — its __exit__ would wait.)
            executor.shutdown(wait=False, cancel_futures=True)
    except Exception as exc:  # noqa: BLE001 - step must never fail cycle
        stats["errors"].append(f"rewrite step error: {exc!r}")
    stats["duration_s"] = round(time.monotonic() - started, 2)
    return stats
