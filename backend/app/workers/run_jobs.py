"""Worker loop (Phase 7): claim jobs, run them, record the outcome.

Usage::

    python -m backend.app.workers.run_jobs --db <path>
        [--max-jobs N] [--max-seconds S] [--types extract]
        [--worker-id NAME] [--retry-failed]

Phase 9 adds ``--retry-failed`` (manual operation): requeue every
``failed`` job to ``pending`` first, then run the loop as normal so
the retried jobs are processed in this run.

Run order (every run, in this order):

1. **Recovery first** — :func:`recovery_manager.recover_stuck`
   requeues jobs whose lease expired (crashed workers, killed runs,
   Actions timeouts) before anything is claimed, so a crashed run
   never blocks the queue.
2. **Claim** up to ``--max-jobs`` jobs (in batches of at most 5) via
   :func:`queue_manager.claim` — atomic, lease-held.
3. **Dispatch** each claimed job by ``job_type`` and record the
   outcome with :func:`queue_manager.complete` /
   :func:`queue_manager.fail`. One job's failure never stops the run
   and never crashes the worker: failures are recorded, not raised.

Dispatch table:

* ``extract`` — Phase 5 :func:`article_extractor.extract_article`
  (fetch + ladder + permission mode), then, for Mode A and Mode C
  articles with a picked image, the Phase 6 image store: validate
  the image, process it into standard + thumbnail derivatives and
  store the files (``validate_image`` -> ``process_image`` ->
  ``store_image``). Mode C stores its image by owner order
  (2026-11-29: every article carries its own image on-site, stored
  locally with attribution); Mode B never stores an image.
  An image-store failure does NOT fail the job — the extraction
  already succeeded; the failure is recorded in the job result.
  An extraction failure is retryable only for transient errors
  (``timeout``, ``fetch_failed``, HTTP 5xx); blocks, 4xx,
  ``too_short`` / ``no_body`` go straight to the failed queue.
* anything else — fail non-retryable with ``unknown job_type``.

While a job runs, a daemon heartbeat thread (Phase 11) renews its
lease every ``settings.lease_heartbeat_seconds`` (default 60 s) so
a long extraction is never recovered mid-run; the thread stops
when the job finishes.

Budgets: ``--max-seconds`` is checked before every claim and before
every job starts. When it is spent the worker stops claiming,
releases any already-claimed but unstarted jobs back to ``pending``
(their claim attempt is undone — no attempt row was written, no
work was done), finishes nothing else, and exits 0. A job already
started always runs to completion.

Exit codes: **0** = the worker ran clean — even when individual jobs
failed (those are recorded in the queue, not crashes). **1** = the
worker itself crashed (database unusable, recovery failed, ...).

Concurrency: safe to run alongside the monitor (separate process,
same DB — WAL mode) and safe to kill mid-run: claimed jobs hold a
10-minute lease and the next run recovers them. Every claim /
complete / fail is logged as a structured JSON line on stdout and
as a ``system_logs`` row (component ``run_jobs``).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import Engine

from backend.app.config import Settings, load_settings
from backend.app.database import get_engine, get_session
from backend.app.migrate import migrate as run_migrations
from backend.app.models import Article, ProcessingJob, Source, SystemLog
from backend.app.services.article_extractor import (
    extract_article,
    reset_jina_budget,
)
from backend.app.services.feed_fetcher import fetch_feed  # noqa: F401  (test seam)
from backend.app.services.image_processor import process_image  # noqa: F401  (test seam)
from backend.app.services.image_store import store_image  # noqa: F401  (test seam)
from backend.app.services.image_validator import validate_image  # noqa: F401  (test seam)
from backend.app.services.queue_manager import (
    LEASE_SECONDS,
    claim,
    complete,
    fail,
    list_failed,
    renew_lease,
    retry_job,
)
from backend.app.services.recovery_manager import recover_stuck

#: Jobs claimed per batch (claim's own default is also 5).
CLAIM_BATCH_SIZE = 5

#: Default wall-clock budget for a run (seconds): inside the ~4-min
#: GitHub Actions budget with room for recovery + the final commit.
DEFAULT_MAX_SECONDS = 240.0

#: Default cap on jobs per run (matches the claim batch default).
DEFAULT_MAX_JOBS = 5

#: Extraction failures that are worth retrying (transient): timeouts,
#: bare fetch failures, and HTTP 5xx. Everything else (blocks, 4xx,
#: too_short / no_body) goes straight to the failed queue — retrying
#: it on a timer would not change the outcome, and the failed queue
#: is where a human (or a manual retry) picks it up.
_RETRYABLE_EXTRACTION_ERRORS = ("timeout", "fetch_failed")


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _log_line(event: str, level: str = "INFO", **fields) -> None:
    """One structured JSON log line on stdout."""
    line = {"ts": _utcnow_iso(), "level": level, "component": "run_jobs",
            "event": event, **fields}
    print(json.dumps(line, default=str), flush=True)


def _log_db(session, level: str, message: str, context: dict | None = None) -> None:
    """Persist one ``system_logs`` row (component ``run_jobs``).
    The caller owns the commit."""
    session.add(SystemLog(level=level, component="run_jobs",
                          message=message, context=context or {}))
    session.flush()


def _extract_retryable(error: str | None) -> bool:
    """True when an extraction error code is transient (see the module
    docstring)."""
    if error is None:
        return False
    if error in _RETRYABLE_EXTRACTION_ERRORS:
        return True
    return error.startswith("http_5")


class _OneShotFetcher:
    """A fetcher wrapper around one already-fetched response, so the
    validator can run its fetch-path checks on the real response
    without downloading the image a second time (same pattern as the
    Phase 6 live check)."""

    def __init__(self, result):
        self._result = result

    def fetch(self, url):
        return self._result


def _lease_heartbeat(engine: Engine, job_id: int, worker_id: str,
                     interval_s: float,
                     stop: threading.Event) -> None:
    """Background lease renewal for one in-progress job (Phase 11).

    Every ``interval_s`` seconds (default 60, from
    ``settings.lease_heartbeat_seconds``) this renews the job's
    lease by a full ``LEASE_SECONDS`` from now, in its own fresh
    session, until ``stop`` is set. A renewal failure is logged
    and retried at the next tick — it never kills the worker and
    never touches the job's own session. When the job finishes,
    the caller sets ``stop``; a renewal that races the finish is
    harmless because :func:`renew_lease` only renews ``processing``
    jobs held by this worker (a completed job's lease is already
    released, so the renewal is a no-op).
    """
    while not stop.wait(interval_s):
        try:
            with get_session(engine) as session:
                renewed = renew_lease(session, job_id, worker_id,
                                      extra_seconds=LEASE_SECONDS)
            if renewed is not None:
                _log_line("lease_renewed", job_id=job_id,
                          lease_expires_at=str(
                              renewed.lease_expires_at))
        except Exception as exc:  # noqa: BLE001 - heartbeat must not kill the run
            _log_line("lease_renew_failed", level="WARNING", job_id=job_id,
                      error=repr(exc))


def _start_heartbeat(engine: Engine, job_id: int, worker_id: str,
                     interval_s: float) -> tuple[threading.Thread,
                                                 threading.Event]:
    """Start the daemon heartbeat thread for one job. Returns
    ``(thread, stop_event)``; the caller sets the event (and joins
    briefly) when the job finishes."""
    stop = threading.Event()
    thread = threading.Thread(
        target=_lease_heartbeat,
        args=(engine, job_id, worker_id, interval_s, stop),
        name=f"lease-heartbeat-{job_id}", daemon=True)
    thread.start()
    return thread, stop


# ---------------------------------------------------------------------------
# Mode A / Mode C image store (Phase 6, after a successful extraction)
# ---------------------------------------------------------------------------

def _store_article_image(article: Article, image: dict, session,
                         settings: Settings) -> dict:
    """Validate + process + store one Mode A / Mode C article image.

    Returns ``{"image_stored": bool, "image_id": int|None,
    "image_local_path": str|None, "image_error": str|None}``. Any
    failure here returns ``image_stored=False`` with the error — it
    never raises, and never fails the extraction job (the extraction
    already succeeded; the image is a bonus, not the job).
    """
    url = (image or {}).get("url")
    if not url:
        return {"image_stored": False, "image_id": None,
                "image_local_path": None, "image_error": "no_image"}
    try:
        fetched = fetch_feed(url, settings=settings)
    except Exception as exc:  # noqa: BLE001 - fetch failure is data, not a crash
        return {"image_stored": False, "image_id": None,
                "image_local_path": None,
                "image_error": f"fetch_failed: {exc!r}"}
    validated = validate_image(url, fetcher=_OneShotFetcher(fetched),
                               settings=settings)
    if not validated.get("ok"):
        return {"image_stored": False, "image_id": None,
                "image_local_path": None,
                "image_error": validated.get("error")}
    try:
        derivatives = process_image(fetched.content, settings=settings)
    except ValueError as exc:
        return {"image_stored": False, "image_id": None,
                "image_local_path": None,
                "image_error": f"process_failed: {exc}"}
    stored = store_image(
        article,
        {**image, "width": validated["width"],
         "height": validated["height"],
         "content_type": f"image/{validated['format']}"},
        derivatives, session=session, settings=settings)
    return {"image_stored": bool(stored.get("stored")),
            "image_id": stored.get("image_id"),
            "image_local_path": stored.get("local_path"),
            "image_error": None}


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------

def _dispatch(job: ProcessingJob, session, settings: Settings):
    """Run one claimed job. Returns ``(outcome, payload)``:

    * ``("complete", result_dict)`` — call :func:`complete`.
    * ``("fail", (error, retryable))`` — call :func:`fail`.

    Raises only on an unexpected worker error (a bug, not a job
    outcome); the caller converts that into a retryable failure.
    """
    job_type = job.job_type
    payload = job.payload or {}
    if job_type == "extract":
        article_id = payload.get("article_id")
        if article_id is None:
            return ("fail", (f"extract job {job.id} has no article_id "
                             "in payload", False))
        article = session.get(Article, article_id)
        if article is None:
            return ("fail", (f"article {article_id} not found", False))
        source = session.get(Source, article.source_id)
        if source is None:
            return ("fail", (f"source {article.source_id} not found "
                             f"for article {article_id}", False))
        result = extract_article(article, source, session,
                                 settings=settings)
        if result.get("status") != "extracted":
            error = result.get("error") or "extraction_failed"
            return ("fail", (error, _extract_retryable(error)))
        if result.get("mode") in ("A", "C") and result.get("image"):
            image_result = _store_article_image(
                article, result["image"], session, settings)
            result = {**result, **image_result}
        return ("complete", result)
    return ("fail", (f"unknown job_type: {job_type!r}", False))


def _release_unstarted(session, jobs: list[ProcessingJob]) -> list[int]:
    """Return claimed-but-unstarted jobs to ``pending`` (time budget
    spent). The claim attempt is undone — ``attempts`` decremented,
    lease cleared — because no attempt row was written and no work
    was done. Returns the released job ids."""
    released = []
    for job in jobs:
        fresh = session.get(ProcessingJob, job.id)
        if fresh is None or fresh.status != "processing":
            continue
        fresh.status = "pending"
        fresh.attempts = max(0, fresh.attempts - 1)
        fresh.started_at = None
        fresh.lease_expires_at = None
        fresh.worker_id = None
        fresh.next_retry_at = None
        released.append(fresh.id)
    session.flush()
    return released


def retry_failed(engine: Engine) -> dict:
    """Retry every ``failed`` job (Phase 9, manual operation).

    Resets each failed job to ``pending`` with a fresh attempt budget
    (:func:`queue_manager.retry_job`) and records the run in
    ``system_logs``. Returns ``{"retried": n, "job_ids": [...]}``.
    Raises only when the worker itself fails (bad DB, ...).
    """
    with get_session(engine) as session:
        failed = list_failed(session)
        job_ids = []
        for job in failed:
            retry_job(session, job.id)
            job_ids.append(job.id)
        _log_db(session, "INFO",
                f"manual retry: {len(job_ids)} failed job(s) requeued",
                {"retried": len(job_ids), "job_ids": job_ids})
    _log_line("retry_failed", retried=len(job_ids), job_ids=job_ids)
    return {"retried": len(job_ids), "job_ids": job_ids}


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------

def run_worker(engine: Engine, settings: Settings, worker_id: str,
               max_jobs: int = DEFAULT_MAX_JOBS,
               max_seconds: float | None = DEFAULT_MAX_SECONDS,
               types: list[str] | None = None) -> dict:
    """Run the worker: recovery first, then claim/dispatch until
    ``max_jobs`` jobs are done, the queue is empty, or ``max_seconds``
    is spent. Returns a summary dict. Raises only when the worker
    itself fails (the caller maps that to exit 1)."""
    started = time.monotonic()
    summary: dict = {
        "worker_id": worker_id,
        "started_at": _utcnow_iso(),
        "recovered": 0,
        "recovery_failed": 0,
        "recovered_job_ids": [],
        "claimed": 0,
        "completed": 0,
        "failed": 0,
        "released_unstarted": 0,
        "stopped": None,
        "duration_ms": 0,
    }

    def elapsed() -> float:
        return time.monotonic() - started

    def budget_spent() -> bool:
        return max_seconds is not None and elapsed() >= max_seconds

    reset_jina_budget()

    # 1. Recovery FIRST — before any claim, so a crashed run never
    #    blocks the queue.
    with get_session(engine) as session:
        recovered = recover_stuck(session)
        summary["recovered"] = recovered["recovered"]
        summary["recovery_failed"] = recovered["failed"]
        summary["recovered_job_ids"] = recovered["job_ids"]
        _log_db(session, "INFO",
                f"recovery: {recovered['recovered']} stuck job(s) "
                f"requeued, {recovered['failed']} failed",
                {"recovered": recovered["recovered"],
                 "failed": recovered["failed"],
                 "job_ids": recovered["job_ids"]})
    _log_line("recovered", recovered=summary["recovered"],
              failed=summary["recovery_failed"],
              job_ids=summary["recovered_job_ids"])

    # 2. Claim / dispatch loop.
    done = 0
    while done < max_jobs:
        if budget_spent():
            summary["stopped"] = "max_seconds"
            break
        with get_session(engine) as session:
            batch = claim(session, worker_id,
                          limit=min(CLAIM_BATCH_SIZE, max_jobs - done),
                          types=types)
            for job in batch:
                _log_line("claimed", job_id=job.id, job_type=job.job_type,
                          attempts=job.attempts)
                _log_db(session, "INFO",
                        f"claimed job {job.id} ({job.job_type})",
                        {"job_id": job.id, "job_type": job.job_type,
                         "attempts": job.attempts})
            summary["claimed"] += len(batch)
        if not batch:
            summary["stopped"] = "queue_empty"
            break
        unstarted = list(batch)
        for job in batch:
            if budget_spent():
                # Budget spent mid-batch: release the rest unstarted.
                with get_session(engine) as session:
                    released = _release_unstarted(session, unstarted)
                    for job_id in released:
                        _log_line("released", job_id=job_id,
                                  reason="max_seconds")
                        _log_db(session, "INFO",
                                f"released unstarted job {job_id} "
                                "(time budget spent)",
                                {"job_id": job_id})
                summary["released_unstarted"] += len(released)
                summary["stopped"] = "max_seconds"
                break
            unstarted.remove(job)
            # Phase 11 — lease heartbeat: while this job runs, a
            # daemon thread renews its lease every
            # settings.lease_heartbeat_seconds (default 60 s), so a
            # legitimately long extraction is never recovered and
            # re-run while the first worker is still on it.
            heartbeat, hb_stop = _start_heartbeat(
                engine, job.id, worker_id,
                settings.lease_heartbeat_seconds)
            try:
                with get_session(engine) as session:
                    fresh = session.get(ProcessingJob, job.id)
                    outcome, payload = _dispatch(fresh, session, settings)
                    if outcome == "complete":
                        complete(session, fresh, payload)
                        summary["completed"] += 1
                        _log_line("completed", job_id=job.id,
                                  job_type=job.job_type,
                                  status=payload.get("status"),
                                  words=payload.get("words"),
                                  mode=payload.get("mode"))
                        _log_db(session, "INFO",
                                f"completed job {job.id} "
                                f"({job.job_type})",
                                {"job_id": job.id, "job_type": job.job_type,
                                 "result": payload})
                    else:
                        error, retryable = payload
                        fail(session, fresh, error, retryable=retryable)
                        summary["failed"] += 1
                        _log_line("failed", level="WARNING", job_id=job.id,
                                  job_type=job.job_type, error=error,
                                  retryable=retryable)
                        _log_db(session, "WARNING",
                                f"failed job {job.id} ({job.job_type}): "
                                f"{error}",
                                {"job_id": job.id, "job_type": job.job_type,
                                 "error": error, "retryable": retryable})
            except Exception as exc:  # noqa: BLE001 - a job must never kill the run
                # The dispatch session rolled back on exit; record the
                # failure in a fresh session so it is not lost.
                with get_session(engine) as session:
                    fresh = session.get(ProcessingJob, job.id)
                    if fresh is not None and fresh.status == "processing":
                        fail(session, fresh,
                             f"worker error: {exc!r}", retryable=True)
                        _log_db(session, "ERROR",
                                f"worker error on job {job.id}: {exc!r}",
                                {"job_id": job.id, "error": repr(exc)})
                summary["failed"] += 1
                _log_line("failed", level="ERROR", job_id=job.id,
                          job_type=job.job_type, error=f"worker error: {exc!r}",
                          retryable=True)
            finally:
                hb_stop.set()
                heartbeat.join(timeout=5)
            done += 1
        if summary["stopped"] == "max_seconds":
            break

    summary["duration_ms"] = int(elapsed() * 1000)
    summary["finished_at"] = _utcnow_iso()
    return summary


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None,
         settings: Settings | None = None) -> int:
    """``python -m backend.app.workers.run_jobs --db <path>
    [--max-jobs N] [--max-seconds S] [--types extract ...]
    [--worker-id NAME]``.

    Exit 0 = ran clean (individual job failures are recorded, not
    crashes). Exit 1 = the worker itself crashed.
    """
    parser = argparse.ArgumentParser(
        description="Run the persistent job worker (Phase 7).")
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite DB path (default: ANE_DB_PATH or "
                             "data/ane.db)")
    parser.add_argument("--max-jobs", type=int, default=DEFAULT_MAX_JOBS,
                        help=f"max jobs to process this run "
                             f"(default {DEFAULT_MAX_JOBS})")
    parser.add_argument("--max-seconds", type=float,
                        default=DEFAULT_MAX_SECONDS,
                        help="wall-clock budget in seconds; 0 disables "
                             "claiming after recovery "
                             f"(default {DEFAULT_MAX_SECONDS})")
    parser.add_argument("--types", nargs="+", default=None,
                        help="only claim these job_type values "
                             "(e.g. --types extract)")
    parser.add_argument("--worker-id", default=None,
                        help="worker id for leases/logs "
                             "(default run_jobs-<pid>)")
    parser.add_argument("--retry-failed", action="store_true",
                        help="Phase 9 (manual operation): first requeue "
                             "every failed job to pending (fresh attempt "
                             "budget), then run the worker loop as normal "
                             "so the retried jobs are processed in this run")
    args = parser.parse_args(argv)
    settings = settings or load_settings()
    db_path = args.db or settings.db_path
    worker_id = args.worker_id or f"run_jobs-{os.getpid()}"
    try:
        run_migrations(db_path)
        engine = get_engine(settings, db_path=db_path)
        try:
            if args.retry_failed:
                retry_failed(engine)
            summary = run_worker(engine, settings, worker_id,
                                 max_jobs=args.max_jobs,
                                 max_seconds=args.max_seconds,
                                 types=args.types)
        finally:
            engine.dispose()
    except Exception as exc:  # noqa: BLE001 - worker crash -> exit 1
        _log_line("worker_crashed", level="ERROR", error=repr(exc))
        print(f"run_jobs: worker crashed: {exc!r}", file=sys.stderr)
        return 1
    _log_line("finished", **summary)
    print(f"run_jobs: {summary['completed']} completed, "
          f"{summary['failed']} failed, "
          f"{summary['recovered']} recovered, "
          f"{summary['released_unstarted']} released unstarted "
          f"({summary['duration_ms']} ms)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
