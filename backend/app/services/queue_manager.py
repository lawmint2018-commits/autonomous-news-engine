"""Persistent job queue (Phase 7, spec sections 15 + 24).

The queue lives in the Phase 2 ``processing_jobs`` /
``processing_attempts`` tables — never in memory — so it survives
restarts, killed runs and GitHub Actions timeouts. Statuses used by
this module (Phase 7 lifecycle, migration 0003):

* ``pending`` — waiting to be claimed.
* ``processing`` — claimed by a worker, held under a lease
  (``lease_expires_at`` / ``worker_id``). A job in this state whose
  lease has expired is stuck; see :mod:`recovery_manager`.
* ``retry_scheduled`` — a retryable failure; claimable again once
  ``next_retry_at`` is reached.
* ``completed`` / ``failed`` / ``cancelled`` — terminal. A ``failed``
  job is never silently discarded: it lands in the failed-job review
  queue (:func:`list_failed`) and can be retried by hand
  (:func:`retry_job`).

Attempt accounting: **claiming a job consumes one attempt**
(``attempts`` is incremented by :func:`claim`). ``complete`` /
``fail`` then write the ``processing_attempts`` row for that attempt
number. Recovery never changes ``attempts`` — a crashed attempt was
already counted when it was claimed, so a job that keeps crashing
still reaches ``max_attempts`` and lands in the failed queue instead
of looping forever.

Priorities: the database stores the Phase 2 enum strings
(``low`` / ``normal`` / ``high`` / ``urgent``). :func:`enqueue`
also accepts an int (``<0`` low, ``0`` normal, ``1`` high, ``>=2``
urgent) so callers can pass a plain number. Claiming orders by
priority weight (urgent first) then ``created_at``.

Claim atomicity: SQLite has no ``SELECT ... FOR UPDATE``, so
:func:`claim` takes a ``BEGIN IMMEDIATE`` write lock on a dedicated
raw connection, selects the claimable ids and updates them in the
same transaction. Two workers racing serialize on the lock; the
second sees the jobs already ``processing`` and claims nothing.
Test T7.3 proves this with two threads.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.app.models import (
    JOB_PRIORITIES,
    ProcessingAttempt,
    ProcessingJob,
)

#: Lease length granted by :func:`claim`: 10 minutes. A worker that
#: has not finished (or renewed — Phase 11 added the heartbeat in
#: ``run_jobs``, which renews the lease every 60 s while a job runs)
#: within this window is presumed crashed; recovery requeues the job.
LEASE_SECONDS = 600

#: Backoff base / cap (seconds). Attempt n waits
#: ``min(3600, 60 * 2**(n-1))`` +/- 25% jitter.
BACKOFF_BASE_SECONDS = 60
BACKOFF_MAX_SECONDS = 3600
BACKOFF_JITTER = 0.25

#: Statuses in which an (article_id, job_type) pair already has a
#: live job, so :func:`enqueue` returns the existing row instead of
#: creating a duplicate.
_LIVE_STATUSES = ("pending", "processing", "retry_scheduled")

#: Priority weight used for claim ordering (highest first).
_PRIORITY_WEIGHT = {"low": 0, "normal": 1, "high": 2, "urgent": 3}


def _session_has_open_write_txn(session: Session) -> bool:
    """True when the caller's session currently holds an open write
    transaction (flushed-but-uncommitted INSERT/UPDATE/DELETE).

    Read-only use (SELECTs) reports False: the DBAPI connection has
    no transaction open for reads, so claiming is safe. A fresh
    session also reports False. Any failure to inspect is treated
    as "no write transaction" — the claim's own BEGIN IMMEDIATE
    remains the atomicity guarantee either way.
    """
    try:
        dbapi_conn = session.connection().connection
    except Exception:  # noqa: BLE001 - no connection yet: nothing open
        return False
    return bool(getattr(dbapi_conn, "in_transaction", False))


def _utcnow() -> datetime:
    """Naive UTC now (SQLite stores naive datetimes)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _naive(dt: datetime | None) -> datetime | None:
    """Convert an aware datetime to naive UTC; pass None through."""
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


# ---------------------------------------------------------------------------
# Backoff
# ---------------------------------------------------------------------------

def backoff(attempt: int, rng: random.Random | None = None,
            seed: int | None = None) -> float:
    """Seconds to wait before retrying after ``attempt`` attempts.

    Exponential: ``min(3600, 60 * 2**(attempt-1))`` seconds, with
    +/-25% jitter so a burst of failures does not retry in lockstep.
    Attempt 1 -> ~60 s, attempt 2 -> ~120 s, attempt 3 -> ~240 s,
    attempt 7+ -> capped at 3600 s (jittered to 2700–3600 s).
    ``attempt`` <= 0 is treated as 1 (first retry waits ~60 s).

    Pure function: pass ``rng`` (a ``random.Random``) or ``seed`` for
    deterministic tests; with neither, a fresh ``random.Random`` is
    used. Returns a float.
    """
    if rng is None:
        rng = random.Random(seed)
    base = min(BACKOFF_MAX_SECONDS,
               BACKOFF_BASE_SECONDS * 2 ** max(0, int(attempt) - 1))
    return base * rng.uniform(1 - BACKOFF_JITTER, 1 + BACKOFF_JITTER)


# ---------------------------------------------------------------------------
# Priority
# ---------------------------------------------------------------------------

def normalize_priority(priority: int | str) -> str:
    """Map an int or enum-string priority to the stored enum string.

    Ints: ``<0`` -> ``low``, ``0`` -> ``normal``, ``1`` -> ``high``,
    ``>=2`` -> ``urgent``. Strings must already be a valid enum value.
    Raises ValueError on anything else.
    """
    if isinstance(priority, bool):
        raise ValueError(f"invalid priority {priority!r}: use an int or "
                         f"one of {JOB_PRIORITIES}")
    if isinstance(priority, int):
        if priority < 0:
            return "low"
        if priority == 0:
            return "normal"
        if priority == 1:
            return "high"
        return "urgent"
    if isinstance(priority, str) and priority in JOB_PRIORITIES:
        return priority
    raise ValueError(f"invalid priority {priority!r}: use an int or one "
                     f"of {JOB_PRIORITIES}")


# ---------------------------------------------------------------------------
# Enqueue (idempotent)
# ---------------------------------------------------------------------------

def enqueue(session: Session, article_id: int | None, source_id: int | None,
            job_type: str, priority: int | str = 0, max_attempts: int = 3,
            run_after: datetime | None = None) -> ProcessingJob:
    """Enqueue one job, idempotently.

    A second call with the same ``(article_id, job_type)`` while a job
    for that pair is ``pending`` / ``processing`` / ``retry_scheduled``
    returns the existing job — never a duplicate. (Terminal jobs do
    not block: a completed/failed/cancelled job for the pair allows a
    fresh enqueue, e.g. a re-extraction.) ``article_id`` is read from
    the job payload (``payload.article_id``), so this also dedups
    against jobs enqueued by discovery (Phase 4), which carry the
    same payload shape. ``article_id=None`` (e.g. a ``collect`` job
    with no article) skips the dedup check and always inserts.

    ``run_after`` in the future schedules the job: it is created as
    ``retry_scheduled`` with ``next_retry_at=run_after`` so the claim
    rule (due retries only) keeps it out of workers' hands until then.
    A past/absent ``run_after`` creates a plain ``pending`` job.

    Flushes; the caller commits. Raises ValueError on a bad priority
    or ``max_attempts < 1``.
    """
    if max_attempts < 1:
        raise ValueError(f"max_attempts={max_attempts} must be >= 1")
    priority_str = normalize_priority(priority)
    run_after = _naive(run_after)

    if article_id is not None:
        existing = (
            session.query(ProcessingJob)
            .filter(ProcessingJob.status.in_(_LIVE_STATUSES))
            .filter(ProcessingJob.job_type == job_type)
            .filter(func.json_extract(ProcessingJob.payload,
                                      "$.article_id") == article_id)
            .order_by(ProcessingJob.created_at.asc())
            .first()
        )
        if existing is not None:
            return existing

    now = _utcnow()
    if run_after is not None and run_after > now:
        status, next_retry_at = "retry_scheduled", run_after
    else:
        status, next_retry_at = "pending", None
    job = ProcessingJob(
        job_type=job_type,
        priority=priority_str,
        status=status,
        attempts=0,
        max_attempts=max_attempts,
        payload={"article_id": article_id, "source_id": source_id},
        created_at=now,
        next_retry_at=next_retry_at,
    )
    session.add(job)
    session.flush()
    return job


def get_job(session: Session, job_id: int) -> ProcessingJob | None:
    """Load one job by id, or None."""
    return session.get(ProcessingJob, job_id)


def renew_lease(session: Session, job_id: int, worker_id: str,
                extra_seconds: int = LEASE_SECONDS) -> ProcessingJob | None:
    """Renew the lease of a currently-processing job (Phase 11
    heartbeat, spec section 15 open point 1).

    Sets ``lease_expires_at = now + extra_seconds`` (measured from
    *now*, not from the old expiry) and returns the job. Returns
    None — and changes nothing — when there is no job with that id,
    when the job is not ``processing``, or when ``worker_id`` does
    not match the lease holder (a worker may only renew its own
    jobs). Raises ValueError on ``extra_seconds < 1``. Flushes;
    the caller commits.
    """
    if extra_seconds < 1:
        raise ValueError(f"extra_seconds={extra_seconds} must be >= 1")
    job = session.get(ProcessingJob, job_id)
    if job is None:
        return None
    if job.status != "processing":
        return None
    if job.worker_id != worker_id:
        return None
    job.lease_expires_at = _utcnow() + timedelta(seconds=extra_seconds)
    session.flush()
    return job


# ---------------------------------------------------------------------------
# Claim (atomic)
# ---------------------------------------------------------------------------

def claim(session: Session, worker_id: str, limit: int = 5,
          types: list[str] | None = None,
          now: datetime | None = None) -> list[ProcessingJob]:
    """Atomically claim up to ``limit`` jobs for ``worker_id``.

    Claimable: ``pending`` jobs, plus ``retry_scheduled`` jobs whose
    ``next_retry_at`` has been reached. Ordered by priority weight
    (urgent first) then ``created_at`` (oldest first). Each claimed
    job is marked ``processing`` with ``started_at=now``,
    ``worker_id``, a lease of ``LEASE_SECONDS`` (10 min) and
    ``attempts`` incremented by one (this claim consumes an attempt;
    see the module docstring).

    Atomicity: the select + update run inside one ``BEGIN IMMEDIATE``
    transaction on a dedicated raw connection, so two workers racing
    serialize on the write lock and a job can be claimed exactly
    once. The claim transaction commits before this function returns;
    the caller's session is expired and the claimed rows reloaded, so
    the returned jobs are attached to ``session``. Call this on a
    session with no uncommitted changes and no open write transaction
    (a fresh or committed session; plain SELECTs are fine) — an open
    write transaction on the caller's session would hold the write
    lock and deadlock the claim, so that raises ValueError
    immediately instead of waiting out the busy timeout.

    ``types`` restricts the claim to those ``job_type`` values
    (e.g. ``["extract"]``); None claims any type.
    """
    if limit < 1:
        return []
    engine = session.get_bind()
    if engine is None:
        raise ValueError("claim needs a session bound to an engine")
    if session.in_transaction() and (
            session.new or session.dirty or session.deleted):
        # Unflushed changes on the caller's session: claiming would
        # expire them and the claim transaction would race the
        # session's own work. Commit or roll back first.
        raise ValueError(
            "claim needs a session with no uncommitted changes: "
            "commit or roll back the session first, then claim")
    # Flushed-but-uncommitted writes are invisible to the check above
    # (new/dirty are empty after a flush) but they hold the database
    # write lock: the claim's BEGIN IMMEDIATE on its own connection
    # would block for the whole busy timeout and deadlock the claim
    # against the caller's own session. The DBAPI connection reports
    # exactly this state (True after a flushed write, False after a
    # mere SELECT — reads hold no write lock), so check it and fail
    # fast instead of hanging.
    if _session_has_open_write_txn(session):
        raise ValueError(
            "claim needs a session with no open write transaction: "
            "commit or roll back the session first, then claim")
    now = _naive(now) or _utcnow()
    lease_expires_at = now + timedelta(seconds=LEASE_SECONDS)
    due = ("(status = 'pending' OR "
           "(status = 'retry_scheduled' AND next_retry_at <= :now))")
    order = ("CASE priority WHEN 'urgent' THEN 3 WHEN 'high' THEN 2 "
             "WHEN 'normal' THEN 1 ELSE 0 END DESC, created_at ASC, id ASC")
    type_clause = ""
    params: dict = {"now": now}
    if types:
        placeholders = []
        for i, job_type in enumerate(types):
            key = f"type_{i}"
            placeholders.append(f":{key}")
            params[key] = job_type
        type_clause = f" AND job_type IN ({', '.join(placeholders)})"

    # Dedicated raw connection: BEGIN IMMEDIATE takes the database
    # write lock up front, so the SELECT + UPDATE below are atomic
    # against every other writer (including another worker's claim).
    # SQLAlchemy's own transaction handling is bypassed deliberately:
    # the claim is a standalone unit that commits here, not with the
    # caller's session.
    dbapi_conn = engine.raw_connection()
    try:
        cursor = dbapi_conn.cursor()
        try:
            cursor.execute("BEGIN IMMEDIATE")
            try:
                cursor.execute(
                    f"SELECT id FROM processing_jobs WHERE {due}"
                    f"{type_clause} ORDER BY {order} LIMIT :limit",
                    {**params, "limit": limit},
                )
                ids = [row[0] for row in cursor.fetchall()]
                if ids:
                    id_list = ", ".join(str(int(job_id)) for job_id in ids)
                    cursor.execute(
                        "UPDATE processing_jobs SET status = 'processing', "
                        "started_at = :now, worker_id = :worker_id, "
                        "lease_expires_at = :lease, next_retry_at = NULL, "
                        "attempts = attempts + 1 "
                        f"WHERE id IN ({id_list}) AND {due}",
                        {"now": now, "worker_id": worker_id,
                         "lease": lease_expires_at},
                    )
                dbapi_conn.commit()
            except Exception:
                dbapi_conn.rollback()
                raise
        finally:
            cursor.close()
    finally:
        dbapi_conn.close()

    if not ids:
        return []
    # The caller's session may hold stale rows (it did not see the
    # claim transaction); expire and reload so callers read the
    # claimed state, not a cached pre-claim snapshot.
    session.expire_all()
    jobs = session.query(ProcessingJob).filter(
        ProcessingJob.id.in_(ids)).all()
    order_index = {job_id: i for i, job_id in enumerate(ids)}
    jobs.sort(key=lambda job: order_index[job.id])
    return jobs


# ---------------------------------------------------------------------------
# Complete / fail
# ---------------------------------------------------------------------------

def _attached(session: Session, job: ProcessingJob) -> ProcessingJob:
    """Return ``job`` attached to ``session`` (reload by id when the
    job came from another session, e.g. a claim session)."""
    from sqlalchemy.orm import object_session
    if object_session(job) is session:
        return job
    reloaded = session.get(ProcessingJob, job.id)
    if reloaded is None:
        raise ValueError(f"no job with id {job.id}")
    return reloaded


def _record_attempt(session: Session, job: ProcessingJob, status: str,
                    now: datetime, error: str | None = None,
                    result: dict | None = None) -> ProcessingAttempt:
    """Write the ``processing_attempts`` row for the job's current
    attempt (``job.attempts``, set to at least 1)."""
    if not job.attempts or job.attempts < 1:
        job.attempts = 1
    attempt = ProcessingAttempt(
        job_id=job.id,
        attempt_number=job.attempts,
        status=status,
        started_at=job.started_at or now,
        completed_at=now,
        error=error,
        result=dict(result) if result is not None else None,
    )
    session.add(attempt)
    return attempt


def complete(session: Session, job: ProcessingJob,
             result: dict | None = None) -> ProcessingJob:
    """Mark ``job`` completed with its result JSON and write the
    ``completed`` attempt row. The lease is released
    (``lease_expires_at=None``); ``worker_id`` is kept as the audit
    record of which worker did the work. Flushes; the caller commits.
    """
    job = _attached(session, job)
    now = _utcnow()
    result = dict(result) if result is not None else {}
    _record_attempt(session, job, "completed", now, result=result)
    job.status = "completed"
    job.completed_at = now
    job.result = result
    job.lease_expires_at = None
    job.next_retry_at = None
    session.flush()
    return job


def fail(session: Session, job: ProcessingJob, error: str,
         retryable: bool = True) -> ProcessingJob:
    """Record a failed attempt and move the job on.

    Always writes the ``failed`` attempt row with the error — a
    failure is never silent. Then:

    * retryable AND ``attempts < max_attempts`` -> ``retry_scheduled``
      with ``next_retry_at = now + backoff(attempts)``;
    * otherwise (non-retryable, or attempts exhausted) -> ``failed``,
      terminal, with ``completed_at`` set. The job is now in the
      failed-job review queue (:func:`list_failed`); it is never
      discarded.

    The lease is released in both cases. Flushes; the caller commits.
    """
    job = _attached(session, job)
    now = _utcnow()
    _record_attempt(session, job, "failed", now, error=error)
    job.last_error = error
    job.lease_expires_at = None
    if retryable and job.attempts < job.max_attempts:
        job.status = "retry_scheduled"
        job.next_retry_at = now + timedelta(seconds=backoff(job.attempts))
    else:
        job.status = "failed"
        job.completed_at = now
        job.next_retry_at = None
    session.flush()
    return job


# ---------------------------------------------------------------------------
# Cancel / failed queue / manual retry
# ---------------------------------------------------------------------------

def cancel(session: Session, job_id: int) -> ProcessingJob | None:
    """Mark a job ``cancelled``. Only ``pending`` and
    ``retry_scheduled`` jobs can be cancelled; anything else raises
    ValueError (a ``processing`` job must finish or be recovered
    first — cancelling it under a live worker would lose the work).
    Returns None when no job has that id. Flushes; caller commits."""
    job = session.get(ProcessingJob, job_id)
    if job is None:
        return None
    if job.status not in ("pending", "retry_scheduled"):
        raise ValueError(
            f"cannot cancel job {job_id} in status {job.status!r}: "
            "only pending / retry_scheduled jobs can be cancelled")
    job.status = "cancelled"
    job.lease_expires_at = None
    job.next_retry_at = None
    session.flush()
    return job


def list_failed(session: Session) -> list[ProcessingJob]:
    """The failed-job review queue: all ``failed`` jobs, oldest
    first. Every failure lands here with its error in
    ``last_error`` and its attempt history in ``processing_attempts``.
    """
    return (session.query(ProcessingJob)
            .filter(ProcessingJob.status == "failed")
            .order_by(ProcessingJob.created_at.asc(),
                      ProcessingJob.id.asc())
            .all())


def retry_job(session: Session, job_id: int) -> ProcessingJob | None:
    """Manually retry a failed job: reset ``attempts`` to 0 and put it
    back to ``pending`` (fresh attempt budget, old errors cleared).
    Only ``failed`` jobs can be retried — anything else raises
    ValueError. Returns None when no job has that id. Flushes;
    caller commits."""
    job = session.get(ProcessingJob, job_id)
    if job is None:
        return None
    if job.status != "failed":
        raise ValueError(
            f"cannot retry job {job_id} in status {job.status!r}: "
            "only failed jobs can be retried")
    job.status = "pending"
    job.attempts = 0
    job.started_at = None
    job.completed_at = None
    job.next_retry_at = None
    job.last_error = None
    job.result = None
    job.lease_expires_at = None
    job.worker_id = None
    session.flush()
    return job
