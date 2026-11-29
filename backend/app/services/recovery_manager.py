"""Stuck-job recovery (Phase 7, spec section 24 recovery rules).

A worker can die mid-job: the process is killed, the VM restarts,
the GitHub Actions run times out. Its jobs sit in ``processing``
with a lease that will never be renewed. This module finds those
jobs and puts them back in the queue — or, when their attempt budget
is spent, into the failed-job review queue. Nothing is ever silently
discarded: every recovery writes a ``processing_attempts`` row
noting ``lease_expired``.

Recovery runs at the START of every worker run (``run_jobs`` calls
:func:`recover_stuck` before claiming anything), so a crashed run
never blocks the queue: the next run picks the work back up after
its backoff instead of waiting on a dead worker's lease.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from backend.app.models import ProcessingAttempt, ProcessingJob
from backend.app.services.queue_manager import backoff

#: A ``processing`` job with no lease at all (legacy rows, or a job
#: claimed before migration 0003) cannot be judged by its lease.
#: ``stuck_report`` counts these separately so they stay visible
#: instead of being silently ignored; ``recover_stuck`` only acts on
#: jobs with an expired lease, per the spec rule.
NO_LEASE_LABEL = "processing_without_lease"


def _utcnow() -> datetime:
    """Naive UTC now (SQLite stores naive datetimes)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _naive(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def recover_stuck(session: Session, now: datetime | None = None) -> dict:
    """Recover jobs stuck in ``processing`` with an expired lease.

    For each stuck job, in ``started_at`` order (oldest first):

    * write a ``processing_attempts`` row (status ``failed``, error
      ``lease_expired: ...``) for the attempt that was claimed — the
      attempt was already counted at claim time, so ``attempts`` is
      NOT changed here;
    * if ``attempts < max_attempts`` -> ``retry_scheduled`` with
      ``next_retry_at = now + backoff(attempts)`` (lease released);
    * otherwise -> ``failed`` (terminal, ``completed_at`` set) — the
      job lands in the failed-job review queue, never discarded.

    Returns ``{"recovered": n, "failed": m, "job_ids": [...]}``.
    Flushes; the caller commits.
    """
    now = _naive(now) or _utcnow()
    stuck = (
        session.query(ProcessingJob)
        .filter(ProcessingJob.status == "processing")
        .filter(ProcessingJob.lease_expires_at.isnot(None))
        .filter(ProcessingJob.lease_expires_at < now)
        .order_by(ProcessingJob.started_at.asc().nullsfirst(),
                  ProcessingJob.id.asc())
        .all()
    )
    recovered = 0
    failed = 0
    job_ids: list[int] = []
    for job in stuck:
        attempt_number = job.attempts if job.attempts and job.attempts >= 1 else 1
        if not job.attempts or job.attempts < 1:
            job.attempts = 1
        session.add(ProcessingAttempt(
            job_id=job.id,
            attempt_number=attempt_number,
            status="failed",
            started_at=job.started_at or job.created_at,
            completed_at=now,
            error=(f"lease_expired: worker {job.worker_id!r} held job "
                   f"{job.id} past lease {job.lease_expires_at} "
                   f"(recovered at {now})"),
        ))
        job.last_error = "lease_expired"
        job.lease_expires_at = None
        job.worker_id = None
        if job.attempts < job.max_attempts:
            job.status = "retry_scheduled"
            job.next_retry_at = now + timedelta(
                seconds=backoff(job.attempts))
            recovered += 1
        else:
            job.status = "failed"
            job.completed_at = now
            job.next_retry_at = None
            failed += 1
        job_ids.append(job.id)
    session.flush()
    return {"recovered": recovered, "failed": failed, "job_ids": job_ids}


def stuck_report(session: Session, now: datetime | None = None) -> dict:
    """A snapshot of queue health::

        {"by_status": {"pending": n, "processing": n, ...},
         "stuck_processing": n,          # processing + lease expired
         "processing_without_lease": n,  # processing + lease NULL
         "oldest_stuck_job": {...} | None}

    ``oldest_stuck_job`` carries the id, job_type, worker_id,
    lease expiry and start time of the longest-stuck job, so an
    operator can see at a glance what is wedged and since when.
    """
    now = _naive(now) or _utcnow()
    from sqlalchemy import func as _func
    by_status = {
        status: count
        for status, count in session.query(
            ProcessingJob.status, _func.count(ProcessingJob.id))
        .group_by(ProcessingJob.status).all()
    }
    stuck = (
        session.query(ProcessingJob)
        .filter(ProcessingJob.status == "processing")
        .filter(ProcessingJob.lease_expires_at.isnot(None))
        .filter(ProcessingJob.lease_expires_at < now)
        .order_by(ProcessingJob.started_at.asc().nullsfirst(),
                  ProcessingJob.id.asc())
        .all()
    )
    without_lease = (
        session.query(ProcessingJob)
        .filter(ProcessingJob.status == "processing")
        .filter(ProcessingJob.lease_expires_at.is_(None))
        .count()
    )
    oldest = None
    if stuck:
        job = stuck[0]
        oldest = {
            "id": job.id,
            "job_type": job.job_type,
            "worker_id": job.worker_id,
            "lease_expires_at": (
                job.lease_expires_at.isoformat()
                if job.lease_expires_at else None),
            "started_at": (
                job.started_at.isoformat() if job.started_at else None),
            "attempts": job.attempts,
            "max_attempts": job.max_attempts,
        }
    return {
        "by_status": by_status,
        "stuck_processing": len(stuck),
        "processing_without_lease": without_lease,
        "oldest_stuck_job": oldest,
    }
