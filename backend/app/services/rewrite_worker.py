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
At most ``settings.rewrite_per_source_per_cycle`` (default 5)
jobs finish per source per cycle in backfill mode. The fresh
step (rewrite-before-publish, owner order 2026-12-01) has NO
per-source cap: every fresh extracted article is attempted
before it may publish, so a fresh article never goes live as a
1–2 line excerpt. Failed jobs retry with backoff up to
``settings.rewrite_max_attempts`` attempts, then park as failed
with the excerpt still live — a failure never unpublishes a story.
Non-major articles are never newly queued (they stay excerpts on
their section pages — rewriting a deals list would spend a scarce
rewrite call on a story the homepage never shows); stories already
pending before that rule landed rank last instead, so no DB edit
is needed for them.

Up to ``settings.rewrite_max_workers`` (50) worker threads run
jobs in parallel (the per-source caps still apply in backfill
mode, and the round-robin submission order means the first wave
is every source's freshest job). Workers share one AI-image
pace clock and one lock, so parallel workers never fire two
Pollinations image calls at once (1 per 45 s per IP on the free
tier); Pollinations text calls share one module-level pace lock
too. GitHub Models calls are paced (one start per 3 s) and
protected by a per-cycle circuit breaker (see
``rewrite_providers``): the free-tier primary is the only route
with real volume, and a burst past its per-minute limit must
not stall the whole step.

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
from backend.app.services.rewrite_providers import (
    PACE_SECONDS,
    GitHubModelsProvider,
    build_providers,
)
from backend.app.services.source_scrub import scrub_source_names

#: Fresh = published within this long (fresh rewrites go first).
FRESH_WINDOW = timedelta(hours=2)

#: Rewrite statuses.
PENDING = "pending"
IMAGE_PENDING = "image_pending"
DONE = "done"
FAILED = "failed"

#: A rewrite job's own (non-pace) work: extraction + one provider
#: call + the image chain, ~30 s. Used by the pace cap below.
_PACE_JOB_OVERHEAD_S = 30.0


def _pace_cap(budget: float, fresh: bool) -> int:
    """How many jobs may be submitted to one rewrite step without
    the Pollinations 45 s pace serialisation outrunning the step
    budget (Phase 23, the 2026-12-01 collect-chain stall).

    GitHub Models is dead (0% success — every reply is a plain
    ``OK`` body), so every job falls back to Pollinations text,
    whose free tier serialises calls at 1 per 45 s per runner IP
    behind a module-level lock held across the pace wait AND the
    HTTP call. Submitting N jobs means the last job's call starts
    at ~(N-1)*45 s: the old uncapped ~29 jobs/cycle put the tail
    at 20+ min, long past the step budget. The budget only stops
    WAITING for futures (``as_completed`` timeout); the jobs keep
    running in non-daemon ThreadPoolExecutor threads, and CPython's
    ``concurrent.futures`` atexit handler joins them at interpreter
    exit — so the cycle process could not exit until the tail job
    finished, the Actions job hit its 20-min timeout mid-cycle,
    the commit step never ran, and the ``if: always()`` chain
    dispatch kept the death loop going at a 20-min cadence with
    zero commits. The pool fix (fd0e28f) unmasked it: before it,
    backfill jobs failed FAST on QueuePool timeouts and the cycle
    finished in ~6 min.

    The cap makes the budget REAL: J jobs need (J-1) pace gaps of
    45 s plus ~30 s of the last job's own work inside the budget.
    The fresh step starts with a cold pace clock; the backfill step
    starts ~45 s behind the fresh step's last call, so it loses
    one slot to carryover. Jobs beyond the cap stay queued for the
    next cycle — deferred, never lost.
    """
    reserve = _PACE_JOB_OVERHEAD_S if fresh else (
        _PACE_JOB_OVERHEAD_S + PACE_SECONDS)
    return max(1, int((budget - reserve) / PACE_SECONDS) + 1)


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


def _store_page_image(session: Session, article: Article,
                      extraction_result: dict) -> str | None:
    """Store the source page's best image URL on the metadata row
    (feed-image fallback for the rewrite image chain). Only fills
    a missing ``image_url``; never overwrites the feed's own. Pure
    parse (JSON-LD / og:image / twitter:image, best first), no
    measuring — the slow ``pick_best_image`` path is deliberately
    not used here. CNN video pages carry no feed ``image_url`` (the
    earthquakes piece had none), which left their rewrites
    ``image_pending`` forever: Commons never matches a same-day
    event and the AI-image cap is spent elsewhere. The page's own
    video still is the honest fallback, and storing it here means
    a later ``image_pending`` retry finds it without re-extracting.

    Returns the image URL stored (or the feed's own, if one already
    existed), else None. Phase 23 db-lock fix: this deliberately
    does NOT flush — the write is deferred to the job's final
    commit. A flush here would acquire the SQLite write lock for
    the rest of the job's slow provider/image work, and concurrent
    jobs would wait out the busy timeout and fail "database is
    locked". The caller passes the returned URL to the image chain
    directly instead of re-reading the row (an unflushed row is
    invisible to a later query while autoflush is off).
    """
    existing = _feed_image_url(session, article)
    if existing:
        return existing
    html = extraction_result.get("html") or ""
    url = article.original_url or article.canonical_url
    if not html or not url:
        return None
    try:
        candidates = extraction_mod.image_candidates(html, url)
    except Exception:
        return None
    if not candidates:
        return None
    image_url = candidates[0][1]
    if not image_url:
        return None
    metadata = (session.query(ArticleMetadata)
                .filter(ArticleMetadata.article_id == article.id).first())
    if metadata is None:
        metadata = ArticleMetadata(article_id=article.id, extra={})
        session.add(metadata)
    extra = dict(metadata.extra or {})
    if extra.get("image_url"):
        return extra["image_url"]
    extra["image_url"] = image_url
    metadata.extra = extra
    return image_url


def _select_fresh_jobs(session: Session) -> list[Article]:
    """Extracted (unpublished) Mode B big-four articles awaiting
    their rewrite-before-publish, newest first. These are the
    fresh articles that must be full before they may publish —
    they are never published as excerpts. ``'none'`` (never
    queued), ``'pending'`` and ``'image_pending'`` are all tried;
    ``'failed'`` (max attempts reached) is parked and not retried
    here. No per-source cap: the whole fresh batch is attempted.
    """
    ids = big4_source_ids(session)
    if not ids:
        return []
    return (session.query(Article)
            .filter(Article.processing_status == "extracted",
                    Article.content_mode == "B",
                    Article.rewrite_status.in_(
                        [PENDING, IMAGE_PENDING, "none"]),
                    Article.source_id.in_(ids))
            .order_by(Article.discovered_at.desc(),
                      Article.id.desc())
            .all())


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
    per provider. Returns (rewrite_text, model_name, error).

    Every draft is mechanically scrubbed of publisher names
    BEFORE validation (``source_scrub``): the fallback model
    echoes the source's publisher ("The BBC reported…") on most
    drafts, and without the scrub that single mention forced a
    whole second provider call — another 45 s Pollinations pace
    wait — only to fail the same way again. The scrub keeps the
    text grammatical; validation still runs after it, so a draft
    the scrub cannot clean still fails honestly.
    """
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
            last_text, _removed = scrub_source_names(result.text)
            problems = validate_rewrite(
                title=article.title, source_text=source_text,
                rewrite=last_text, min_words=settings.min_word_count)
            if not problems:
                return last_text, result.model, ""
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
    # Feed image URL as committed, read once up front. The job
    # session runs with autoflush=False (see _run_job_thread), so
    # a later re-read would not see the page image this job stores
    # — the image chain below uses ``page_image_url or feed_url``.
    feed_url = _feed_image_url(session, article)
    page_image_url: str | None = None

    # Text already validated and stored (image_pending retry): skip
    # re-extraction and go straight to the image chain — except
    # that the page's own image is recovered first when the row
    # has none. Rewrites done before the page-image fallback
    # existed (e.g. the 2026-11-30 earthquakes piece) have no
    # image_url in metadata, so the chain had nothing to fall back
    # to and the job parked image_pending forever. One cheap fetch
    # (no measuring) recovers the page's og:image; a failure here
    # just means the chain tries Commons/AI as before.
    if article.rewrite_status == IMAGE_PENDING and article.rewrite_text:
        rewrite_text = article.rewrite_text
        model = article.rewrite_model or ""
        if not feed_url:
            try:
                extraction_mod.configure(settings)
                _page = extraction_mod.extract_url(
                    url, measure_images=False)
                page_image_url = _store_page_image(session, article, _page)
            except Exception:
                pass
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
        # Page image for the image chain (and for later
        # image_pending retries): stored on the metadata row now
        # (deferred write — no flush until the final commit).
        page_image_url = _store_page_image(session, article, result)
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
            feed_image_url=page_image_url or feed_url,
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
                     per_source_cap: int | None = None,
                     max_workers: int | None = None,
                     state: dict | None = None,
                     fresh: bool = False,
                     pace_cap: int | None = None) -> dict:
    """Run the rewrite step for one cycle. Bounded by wall-clock
    budget, per-source caps, and the Pollinations pace cap (Phase
    23: submissions are capped to what the 45 s/call pace allows
    inside the budget, so the budget is a real bound on the step
    and the cycle process can exit on time); never raises (a
    failure is data).

    SPEED (owner bar: a story live within ~10 minutes of feed
    publication): the step never delays fresh items — in fresh
    mode it runs BEFORE publish, so a new article is rewritten
    first and only then published as a full article; it never
    goes live as an excerpt. In backfill mode it runs after
    publish and upgrades already-live excerpts. Either way the
    rewrite itself runs in parallel: up to
    ``settings.rewrite_max_workers`` (50) worker threads, each
    with its own session and provider chain, so the four sources
    never wait on each other. Within a source, jobs run in queue
    order (fresh major first, then backfill), so backfill never
    competes with fresh news from the same source. Image
    generation is serialised behind one lock (the Pollinations
    free tier allows 1 image per 45 s per IP). Per-job wall time
    is recorded; a job still running when the budget expires is
    left to its daemon thread and re-queued next cycle.

    ``state`` is the shared per-cycle image state (AI-image pace
    clock, AI-image count, lock): the cycle passes one state to
    the fresh step and the backfill step so the AI-image cap is
    per cycle, not per step, and the 45 s pace is honoured across
    the step boundary. When ``state`` is None a fresh one is
    created (single-step callers, tests).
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
        "fresh": bool(fresh),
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
    # Fresh circuit-breaker state every step: a broken-endpoint
    # episode in the previous cycle must not silence GitHub for
    # this one (and vice versa — the breaker only ever lives
    # inside one cycle's process).
    GitHubModelsProvider.reset_circuit()
    token = os.environ.get("GITHUB_TOKEN")
    # Shared image state: one AI-image pace clock and one lock, so
    # parallel workers never fire two Pollinations image calls at
    # once (1 per 45 s per IP on the free tier). The cycle shares
    # one state across its fresh and backfill steps so the cap is
    # per cycle and the pace holds across the step boundary.
    if state is None:
        state = {"last_ai_called": [0.0], "ai_images_used": 0,
                 "image_lock": threading.Lock()}

    def _provider_chain():
        if providers is not None:
            return providers
        return build_providers(token, settings.rewrite_model)

    def _run_job_thread(article_id: int, source_name: str) -> dict:
        """One job on its own session (engines are thread-safe;
        sessions are not shared across threads).

        Phase 23 db-lock fix: the session runs with autoflush OFF
        and _store_page_image does not flush, so NO write reaches
        the database until the final commit. Before this, the first
        autoflush (triggered by a read query early in the job)
        acquired the SQLite write lock and held it for the job's
        whole slow provider/image call (60-120 s); concurrent jobs
        waited out the 30 s busy timeout and failed "database is
        locked" (2 of 4 fresh jobs in the first fixed cycle). The
        final commit is one fast transaction, so concurrent commits
        serialise in milliseconds inside the busy timeout.
        """
        job_started = time.monotonic()
        outcome = "failed"
        kind = ""
        error = ""
        try:
            with get_session(engine) as session:
                session.autoflush = False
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
            if fresh:
                # Rewrite-before-publish: the whole fresh batch is
                # attempted, newest first, no per-source cap — a
                # fresh article must not wait behind another
                # source's quota. No backfill enqueue here (the
                # backfill step does its own).
                jobs = _select_fresh_jobs(session)
            else:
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
        # Up to settings.rewrite_max_workers (50) workers: sources
        # run in parallel, and with a cap of 5 per source several
        # jobs from one source may run together (each on its own
        # session; image and Pollinations-text calls stay
        # serialised behind their shared pace locks). Submission
        # round-robins across sources, so the first wave is every
        # source's freshest job — a backfill job only starts once
        # a worker frees up.
        workers = (max_workers if max_workers is not None
                   else settings.rewrite_max_workers)
        by_source: dict[str, list[tuple[int, str]]] = {}
        for article_id, name in job_rows:
            by_source.setdefault(name, []).append((article_id, name))
        ordered: list[tuple[int, str]] = []
        queues = [list(v) for v in by_source.values()]
        while any(queues):
            for queue in queues:
                if queue:
                    ordered.append(queue.pop(0))
        # Phase 23 pace cap: never submit more jobs than the
        # Pollinations 45 s pace allows inside this step's budget
        # (see _pace_cap). The cap applies to the REAL provider
        # chain only (providers is None — the production path);
        # callers that pass fake providers (tests) are unaffected
        # unless they set pace_cap explicitly.
        if pace_cap is None and providers is None:
            pace_cap = _pace_cap(budget, fresh)
        stats["pace_cap"] = pace_cap
        stats["pace_capped"] = 0
        if pace_cap is not None and len(ordered) > pace_cap:
            stats["pace_capped"] = len(ordered) - pace_cap
            ordered = ordered[:pace_cap]
        stats["attempted"] = len(ordered)
        executor = ThreadPoolExecutor(
            max_workers=min(workers, len(ordered)))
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
