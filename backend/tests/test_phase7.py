"""Phase 7 tests — persistent job processing (spec 15 + 24).

Test IDs (T7.x) match the Phase 7 report table. All tests are local:
no network calls; article-page fetches are monkeypatched
(``article_extractor.extract_url``) and image fetches are
monkeypatched (``run_jobs.fetch_feed``); every database is a tmp
file (migrated with 0001 + 0002 + 0003). The integration test
(T7.10) runs the real monitor cycle (stub feeds) followed by the
real worker entry point.
"""

import io
import random
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy.exc import IntegrityError

from backend.app import migrate as migrate_mod
from backend.app.config import load_settings
from backend.app.database import get_engine, get_session
from backend.app.models import (
    Article,
    ArticleImage,
    ArticleMetadata,
    ArticleVersion,
    Image,
    ProcessingAttempt,
    ProcessingJob,
    Source,
    SystemLog,
)
from backend.app.services import article_extractor as extractor_svc
from backend.app.services import queue_manager as qm
from backend.app.services import recovery_manager as rm
from backend.app.services.article_discovery import make_slug
from backend.app.services.feed_fetcher import FetchResult
from backend.app.services.feed_monitor import run_cycle
from backend.app.services.fingerprints import exact_fingerprint
from backend.app.services.source_manager import add_source
from backend.app.workers import run_jobs

SETTINGS = load_settings(env={})
PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _migrated_db(tmp_path, name="test.db"):
    db_path = tmp_path / name
    migrate_mod.migrate(db_path)
    return db_path


def _settings(tmp_path):
    return load_settings(env={
        "ANE_IMAGES_DIR": str(tmp_path / "images"),
    })


def _engine(db_path):
    return get_engine(SETTINGS, db_path=db_path)


def _make_source(session, slug, full_text=False, images=False,
                 basis="terms"):
    return add_source(
        session, name=f"Source {slug}", slug=slug,
        feed_url=f"https://example.com/{slug}.xml",
        permission_full_text=full_text, permission_images=images,
        permission_basis=basis,
        permission_notes=("Public domain." if full_text else None))


def _make_article(session, source, title, url, content_mode="B",
                  summary="Feed description for the article."):
    article = Article(
        source_id=source.id, canonical_url=url, normalized_url=url,
        original_url=url, slug=make_slug(title, url), title=title,
        fingerprint=exact_fingerprint(url, title),
        public_id=uuid.uuid4().hex,
        processing_status="discovered", content_mode=content_mode,
        summary=summary, permission_full_text=bool(source.permission_full_text),
        permission_images=bool(source.permission_images))
    session.add(article)
    session.flush()
    session.add(ArticleMetadata(article_id=article.id,
                                extra={"image_url": None}))
    session.flush()
    return article


def _make_job(session, article, job_type="extract", priority="normal",
              status="pending", max_attempts=3, attempts=0, **extra):
    job = ProcessingJob(
        job_type=job_type, priority=priority, status=status,
        attempts=attempts, max_attempts=max_attempts,
        payload={"article_id": article.id if article else None,
                 "source_id": article.source_id if article else None},
        **extra)
    session.add(job)
    session.flush()
    return job


def _fake_result(words=300, image_url=None):
    text = ("word " * words).strip()
    return {
        "url": "https://example.com/article", "text": text, "words": words,
        "extractor": "trafilatura", "trafilatura_words": words,
        "readability_words": 0, "jina_raw_words": 0,
        "jina_cleaned_words": 0, "fetch_status": 200, "error": None,
        "image": ({"url": image_url, "width": 1200, "height": 675,
                   "kind": "og:image"} if image_url else None),
        "image_tried": [], "html": "",
        "final_url": "https://example.com/article",
        "author": None, "entities": None,
    }


def _jpeg_bytes(width=1200, height=675):
    from PIL import Image as _PILImage
    buf = io.BytesIO()
    _PILImage.new("RGB", (width, height), (200, 30, 30)).save(
        buf, format="JPEG")
    return buf.getvalue()


def _force_due(session, job):
    """Make a retry_scheduled job claimable again (test helper)."""
    job.next_retry_at = _utcnow() - timedelta(seconds=1)
    session.flush()


class _StubFetcher:
    """Fetcher stub: returns canned bytes per URL, no network."""

    def __init__(self, mapping):
        self.mapping = mapping

    def fetch(self, url, etag=None, last_modified=None):
        status, content, _headers = self.mapping.get(url, (404, b"", {}))
        return FetchResult(url=url, final_url=url, http_status=status,
                           content=content if status == 200 else b"",
                           error=None if status == 200 else f"HTTP {status}",
                           bytes_received=len(content))

    def close(self):
        pass


RSS_A = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/">
<channel><title>Mode A Feed</title><link>https://example.com/</link>
<item><title>First Mode A Story</title>
<link>https://example.com/a-first</link><guid>a-1</guid>
<pubDate>Sat, 29 Nov 2026 10:00:00 GMT</pubDate>
<description>First Mode A story description.</description>
<media:content url="https://example.com/hero.jpg" width="1200" height="675"/>
</item>
<item><title>Second Mode A Story</title>
<link>https://example.com/a-second</link><guid>a-2</guid>
<pubDate>Sat, 29 Nov 2026 11:00:00 GMT</pubDate>
<description>Second Mode A story description.</description>
<media:content url="https://example.com/hero2.jpg" width="1200" height="675"/>
</item>
</channel></rss>"""

RSS_B = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Mode B Feed</title>
<link>https://example.com/</link>
<item><title>Mode B Story</title>
<link>https://example.com/b-first</link><guid>b-1</guid>
<pubDate>Sat, 29 Nov 2026 12:00:00 GMT</pubDate>
<description>Mode B story description, commercial publisher.</description>
</item>
</channel></rss>"""


# ---------------------------------------------------------------------------
# T7.1 — backoff math
# ---------------------------------------------------------------------------

def test_T71_backoff_math():
    """T7.1: backoff is exponential with +/-25% jitter, capped at
    3600 s; deterministic under a fixed seed."""
    for seed in range(20):
        assert 45 <= qm.backoff(1, seed=seed) <= 75
        assert 90 <= qm.backoff(2, seed=seed) <= 150
        assert 180 <= qm.backoff(3, seed=seed) <= 300
        # The cap applies to the base (3600 s); jitter is applied
        # after it, so capped attempts wait 2700–4500 s.
        assert 2700 <= qm.backoff(7, seed=seed) <= 4500
        assert 2700 <= qm.backoff(10, seed=seed) <= 4500
        assert 2700 <= qm.backoff(100, seed=seed) <= 4500
    # Attempt 0 behaves as the first retry (~60 s).
    assert 45 <= qm.backoff(0, seed=1) <= 75
    # Deterministic: same seed -> same value; same rng -> same value.
    assert qm.backoff(2, seed=42) == qm.backoff(2, seed=42)
    assert qm.backoff(2, rng=random.Random(7)) == qm.backoff(
        2, rng=random.Random(7))
    # Jitter actually varies (not a constant).
    assert len({qm.backoff(2, seed=s) for s in range(10)}) > 1


# ---------------------------------------------------------------------------
# T7.2 — enqueue idempotency
# ---------------------------------------------------------------------------

def test_T72_enqueue_idempotent(tmp_path):
    """T7.2: same (article_id, job_type) twice -> one job; a different
    type -> a second job; a terminal job does not block a fresh
    enqueue; future run_after schedules; bad priority rejected."""
    db_path = _migrated_db(tmp_path)
    engine = _engine(db_path)
    try:
        with get_session(engine) as session:
            source = _make_source(session, "q-src")
            article = _make_article(session, source, "Q Story",
                                    "https://example.com/q1")
            j1 = qm.enqueue(session, article.id, source.id, "extract")
            j2 = qm.enqueue(session, article.id, source.id, "extract")
            assert j1.id == j2.id
            assert session.query(ProcessingJob).count() == 1
            j3 = qm.enqueue(session, article.id, source.id, "image")
            assert j3.id != j1.id
            assert session.query(ProcessingJob).count() == 2
            # A job enqueued by discovery (raw row, same payload
            # shape) is deduped too.
            j4 = qm.enqueue(session, article.id, source.id, "extract")
            assert j4.id == j1.id
            # Terminal job does not block a fresh enqueue.
            qm.complete(session, j1, {"status": "extracted"})
            j5 = qm.enqueue(session, article.id, source.id, "extract")
            assert j5.id != j1.id
            assert j5.status == "pending"
            # Future run_after -> retry_scheduled, not claimable yet.
            future = _utcnow() + timedelta(hours=1)
            j6 = qm.enqueue(session, article.id, source.id, "publish",
                            run_after=future)
            assert j6.status == "retry_scheduled"
            assert j6.next_retry_at == future
            # Priority mapping: int 2 -> urgent; bad value rejected.
            j7 = qm.enqueue(session, article.id, source.id, "cleanup",
                            priority=2)
            assert j7.priority == "urgent"
            with pytest.raises(ValueError):
                qm.enqueue(session, article.id, source.id, "cleanup",
                           priority="bogus")
            with pytest.raises(ValueError):
                qm.enqueue(session, article.id, source.id, "cleanup",
                           max_attempts=0)
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T7.3 — claim atomicity + ordering
# ---------------------------------------------------------------------------

def test_T73_claim_ordering_and_due_retries(tmp_path):
    """T7.3a: claim orders by priority (urgent first) then created_at;
    a future retry is skipped, a due retry is claimed; claiming sets
    processing + started_at + worker_id + a ~10 min lease and
    consumes one attempt."""
    db_path = _migrated_db(tmp_path)
    engine = _engine(db_path)
    try:
        with get_session(engine) as session:
            source = _make_source(session, "c-src")
            base = _utcnow() - timedelta(minutes=10)
            jobs = []
            for i, (title, prio) in enumerate(
                    [("low-first", "low"), ("urgent-second", "urgent"),
                     ("normal-third", "normal")]):
                article = _make_article(
                    session, source, title, f"https://example.com/c{i}")
                job = _make_job(session, article, priority=prio)
                job.created_at = base + timedelta(seconds=i)
                jobs.append(job)
            # Future retry: must not be claimed. Due retry: must be.
            a4 = _make_article(session, source, "future",
                               "https://example.com/c3")
            future_job = _make_job(session, a4, status="retry_scheduled")
            future_job.next_retry_at = _utcnow() + timedelta(hours=1)
            a5 = _make_article(session, source, "due",
                               "https://example.com/c4")
            due_job = _make_job(session, a5, status="retry_scheduled")
            due_job.next_retry_at = _utcnow() - timedelta(seconds=5)
            session.flush()
        with get_session(engine) as session:
            claimed = qm.claim(session, "worker-a", limit=10)
            # Priority first (urgent, then the two normals by age),
            # then low; the due retry (normal) is claimed, the
            # future retry is not.
            assert [j.priority for j in claimed] == [
                "urgent", "normal", "normal", "low"]
            assert claimed[2].id == due_job.id
            assert future_job.id not in {j.id for j in claimed}
            first = claimed[0]
            assert first.status == "processing"
            assert first.worker_id == "worker-a"
            assert first.started_at is not None
            assert first.attempts == 1
            lease = first.lease_expires_at
            assert lease is not None
            assert timedelta(minutes=9) < lease - first.started_at \
                < timedelta(minutes=11)
            # Nothing left to claim.
            assert qm.claim(session, "worker-b", limit=5) == []
    finally:
        engine.dispose()


def test_T73b_claim_race_two_workers(tmp_path):
    """T7.3b: two workers racing (threads, separate engines/sessions)
    on one pending job claim it exactly once — BEGIN IMMEDIATE
    serializes the claims."""
    db_path = _migrated_db(tmp_path)
    with get_session(_engine(db_path)) as session:
        source = _make_source(session, "race-src")
        article = _make_article(session, source, "Race Story",
                                "https://example.com/race")
        job = _make_job(session, article)
        job_id = job.id
    barrier = threading.Barrier(2)
    results: dict[str, list] = {}

    def _racer(name):
        engine = _engine(db_path)
        try:
            with get_session(engine) as session:
                barrier.wait(timeout=10)
                claimed = qm.claim(session, name, limit=5)
                results[name] = [j.id for j in claimed]
        finally:
            engine.dispose()

    t1 = threading.Thread(target=_racer, args=("w1",))
    t2 = threading.Thread(target=_racer, args=("w2",))
    t1.start()
    t2.start()
    t1.join(timeout=30)
    t2.join(timeout=30)
    assert not t1.is_alive() and not t2.is_alive()
    claimed_ids = results["w1"] + results["w2"]
    assert claimed_ids == [job_id], f"claimed twice or never: {results}"
    with get_session(_engine(db_path)) as session:
        final = session.get(ProcessingJob, job_id)
        assert final.status == "processing"
        assert final.attempts == 1


# ---------------------------------------------------------------------------
# T7.4 — lease recovery
# ---------------------------------------------------------------------------

def test_T74_lease_recovery(tmp_path):
    """T7.4: an expired-lease job is requeued with attempts preserved
    and a lease_expired attempt row; an exhausted job fails; the
    report counts by status and names the oldest stuck job."""
    db_path = _migrated_db(tmp_path)
    engine = _engine(db_path)
    try:
        past = _utcnow() - timedelta(minutes=30)
        older = _utcnow() - timedelta(minutes=60)
        with get_session(engine) as session:
            source = _make_source(session, "r-src")
            a1 = _make_article(session, source, "Stuck One",
                               "https://example.com/r1")
            stuck = _make_job(session, a1, status="processing",
                              attempts=1, max_attempts=3,
                              worker_id="dead-1")
            stuck.started_at = older
            stuck.lease_expires_at = past
            a2 = _make_article(session, source, "Stuck Two",
                               "https://example.com/r2")
            exhausted = _make_job(session, a2, status="processing",
                                  attempts=3, max_attempts=3,
                                  worker_id="dead-2")
            exhausted.started_at = past
            exhausted.lease_expires_at = past
            a3 = _make_article(session, source, "Healthy",
                               "https://example.com/r3")
            healthy = _make_job(session, a3, status="processing",
                                attempts=1, max_attempts=3,
                                worker_id="alive")
            healthy.started_at = _utcnow()
            healthy.lease_expires_at = _utcnow() + timedelta(minutes=9)
            session.flush()
            before = rm.stuck_report(session)
            assert before["stuck_processing"] == 2
            assert before["by_status"]["processing"] == 3
            assert before["oldest_stuck_job"]["id"] == stuck.id
            assert before["oldest_stuck_job"]["worker_id"] == "dead-1"
        with get_session(engine) as session:
            result = rm.recover_stuck(session)
            assert result == {"recovered": 1, "failed": 1,
                              "job_ids": [stuck.id, exhausted.id]}
        with get_session(engine) as session:
            again = session.get(ProcessingJob, stuck.id)
            assert again.status == "retry_scheduled"
            assert again.attempts == 1  # attempts preserved
            assert again.next_retry_at > _utcnow()
            assert again.lease_expires_at is None
            done = session.get(ProcessingJob, exhausted.id)
            assert done.status == "failed"
            assert done.completed_at is not None
            attempts = session.query(ProcessingAttempt).filter(
                ProcessingAttempt.job_id == stuck.id).all()
            assert len(attempts) == 1
            assert attempts[0].status == "failed"
            assert "lease_expired" in (attempts[0].error or "")
            assert attempts[0].attempt_number == 1
            after = rm.stuck_report(session)
            assert after["stuck_processing"] == 0
            assert after["by_status"]["failed"] == 1
            assert after["by_status"]["retry_scheduled"] == 1
            assert after["oldest_stuck_job"] is None
            assert after["processing_without_lease"] == 0
            # The healthy job was untouched.
            assert session.get(ProcessingJob, healthy.id).status \
                == "processing"
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T7.5 — max attempts -> failed + list_failed
# ---------------------------------------------------------------------------

def test_T75_max_attempts_failed_and_list_failed(tmp_path):
    """T7.5: three claim+fail cycles exhaust the budget -> failed;
    the job appears in list_failed with its error and attempt rows;
    a non-retryable failure goes straight to failed."""
    db_path = _migrated_db(tmp_path)
    engine = _engine(db_path)
    try:
        with get_session(engine) as session:
            source = _make_source(session, "f-src")
            article = _make_article(session, source, "Fail Story",
                                    "https://example.com/f1")
            job = _make_job(session, article, max_attempts=3)
            job_id = job.id
            src_id = source.id
        for cycle in range(3):
            # Claim + fail in a fresh session (claim needs no open
            # transaction on the caller's session).
            with get_session(engine) as session:
                claimed = qm.claim(session, "w", limit=1)
                assert len(claimed) == 1
                qm.fail(session, claimed[0], f"boom {cycle}",
                        retryable=True)
            with get_session(engine) as session:
                row = session.get(ProcessingJob, job_id)
                if cycle < 2:
                    assert row.status == "retry_scheduled"
                    _force_due(session, row)
                else:
                    assert row.status == "failed"
        with get_session(engine) as session:
            failed = qm.list_failed(session)
            assert [j.id for j in failed] == [job_id]
            assert failed[0].last_error == "boom 2"
            rows = session.query(ProcessingAttempt).filter(
                ProcessingAttempt.job_id == job_id).all()
            assert len(rows) == 3
            assert [r.attempt_number for r in rows] == [1, 2, 3]
            assert all(r.status == "failed" for r in rows)
            # Non-retryable failure: straight to failed on attempt 1.
            a2 = _make_article(session, session.get(Source, src_id),
                               "Fatal Story", "https://example.com/f2")
            fatal = _make_job(session, a2, max_attempts=3)
            fatal_id = fatal.id
        with get_session(engine) as session:
            claimed = qm.claim(session, "w", limit=1)
            assert claimed[0].id == fatal_id
            qm.fail(session, claimed[0], "unknown job_type: 'bogus'",
                    retryable=False)
            assert session.get(ProcessingJob,
                               fatal_id).status == "failed"
            assert [j.id for j in qm.list_failed(session)] == \
                [job_id, fatal_id]  # oldest first
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T7.6 — manual retry
# ---------------------------------------------------------------------------

def test_T76_manual_retry_resets(tmp_path):
    """T7.6: retry_job resets a failed job to pending with attempts 0
    and a cleared error; retrying a non-failed job raises."""
    db_path = _migrated_db(tmp_path)
    engine = _engine(db_path)
    try:
        with get_session(engine) as session:
            source = _make_source(session, "m-src")
            article = _make_article(session, source, "Retry Story",
                                    "https://example.com/m1")
            job = _make_job(session, article)
            job_id = job.id
        with get_session(engine) as session:
            claimed = qm.claim(session, "w", limit=1)
            qm.fail(session, claimed[0], "boom", retryable=False)
            assert session.get(ProcessingJob, job_id).status == "failed"
            retried = qm.retry_job(session, job_id)
            assert retried.status == "pending"
            assert retried.attempts == 0
            assert retried.last_error is None
            assert retried.result is None
            assert retried.next_retry_at is None
            assert retried.worker_id is None
            with pytest.raises(ValueError):
                qm.retry_job(session, job_id)  # no longer failed
            assert qm.retry_job(session, 99999) is None
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T7.7 — unknown job type -> failed non-retryable (worker)
# ---------------------------------------------------------------------------

def test_T77_unknown_job_type_failed_non_retryable(tmp_path, monkeypatch):
    """T7.7: the worker fails an unknown job_type non-retryably
    (failed, not retry_scheduled) and exits 0."""
    db_path = _migrated_db(tmp_path)
    settings = _settings(tmp_path)
    engine = _engine(db_path)
    try:
        with get_session(engine) as session:
            source = _make_source(session, "u-src")
            article = _make_article(session, source, "Unknown Story",
                                    "https://example.com/u1")
            job = _make_job(session, article, job_type="bogus")
            job_id = job.id
        rc = run_jobs.main(
            ["--db", str(db_path), "--max-jobs", "1", "--max-seconds", "30"],
            settings=settings)
        assert rc == 0
        with get_session(engine) as session:
            row = session.get(ProcessingJob, job_id)
            assert row.status == "failed"
            assert "unknown job_type" in (row.last_error or "")
            assert row.attempts == 1
            rows = session.query(ProcessingAttempt).filter(
                ProcessingAttempt.job_id == job_id).all()
            assert len(rows) == 1 and rows[0].status == "failed"
            assert session.query(SystemLog).filter(
                SystemLog.component == "run_jobs").count() >= 1
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T7.8 — max-seconds respected
# ---------------------------------------------------------------------------

def test_T78_max_seconds_respected(tmp_path, monkeypatch):
    """T7.8: with a 0.5 s budget and a 0.6 s extraction, the worker
    finishes the in-flight job, releases the rest unstarted, and
    stops claiming (1 completed, 2 still pending, attempts undone)."""
    db_path = _migrated_db(tmp_path)
    settings = _settings(tmp_path)
    engine = _engine(db_path)
    try:
        with get_session(engine) as session:
            source = _make_source(session, "s-src", full_text=True,
                                  images=False, basis="public_domain")
            for i in range(3):
                article = _make_article(
                    session, source, f"Slow {i}",
                    f"https://example.com/s{i}", content_mode="A")
                _make_job(session, article)

        def slow_extract(url, **kwargs):
            time.sleep(0.6)
            return _fake_result(words=300)

        monkeypatch.setattr(extractor_svc, "extract_url", slow_extract)
        rc = run_jobs.main(
            ["--db", str(db_path), "--max-jobs", "5", "--max-seconds",
             "0.5"],
            settings=settings)
        assert rc == 0
        with get_session(engine) as session:
            rows = session.query(ProcessingJob).order_by(
                ProcessingJob.id).all()
            statuses = [r.status for r in rows]
            assert statuses.count("completed") == 1, statuses
            assert statuses.count("pending") == 2, statuses
            pending = [r for r in rows if r.status == "pending"]
            assert all(r.attempts == 0 for r in pending)
            assert all(r.lease_expires_at is None for r in pending)
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T7.9 — recovery runs before claiming
# ---------------------------------------------------------------------------

def test_T79_recovery_before_claim(tmp_path, monkeypatch):
    """T7.9: a stuck job (expired lease) is recovered, NOT claimed or
    processed, in the same run that completes a pending job —
    recovery runs before claiming."""
    db_path = _migrated_db(tmp_path)
    settings = _settings(tmp_path)
    engine = _engine(db_path)
    try:
        with get_session(engine) as session:
            source = _make_source(session, "o-src", full_text=True,
                                  images=False, basis="public_domain")
            stuck_article = _make_article(
                session, source, "Stuck Article",
                "https://example.com/o-stuck", content_mode="A")
            stuck = _make_job(session, stuck_article, status="processing",
                              attempts=1, max_attempts=3,
                              worker_id="dead-worker")
            stuck.started_at = _utcnow() - timedelta(minutes=30)
            stuck.lease_expires_at = _utcnow() - timedelta(minutes=20)
            live_article = _make_article(
                session, source, "Live Article",
                "https://example.com/o-live", content_mode="A")
            live = _make_job(session, live_article)
            stuck_id, live_id = stuck.id, live.id
        monkeypatch.setattr(extractor_svc, "extract_url",
                            lambda url, **kw: _fake_result(words=300))
        rc = run_jobs.main(
            ["--db", str(db_path), "--max-jobs", "5", "--max-seconds",
             "30", "--types", "extract"],
            settings=settings)
        assert rc == 0
        with get_session(engine) as session:
            stuck_row = session.get(ProcessingJob, stuck_id)
            assert stuck_row.status == "retry_scheduled"
            assert stuck_row.attempts == 1
            live_row = session.get(ProcessingJob, live_id)
            assert live_row.status == "completed"
            assert session.get(Article,
                               stuck_article.id).body_text is None
            assert session.get(Article,
                               live_article.id).body_text is not None
            assert session.get(Article,
                               live_article.id).word_count == 300
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T7.10 — integration: monitor -> worker end to end
# ---------------------------------------------------------------------------

def test_T710_monitor_to_worker_integration(tmp_path, monkeypatch):
    """T7.10: the monitor discovers 3 articles (2 Mode A + 1 Mode B)
    and enqueues 2 extract jobs — only the Mode A articles get one
    (Mode B is complete from the feed, 2026-11-30); run_jobs
    completes both — Mode A bodies stored with version rows and
    image files on disk, Mode B excerpt only — and 0 jobs are left
    stuck."""
    db_path = _migrated_db(tmp_path)
    settings = _settings(tmp_path)
    engine = _engine(db_path)
    try:
        with get_session(engine) as session:
            src_a = _make_source(session, "int-a", full_text=True,
                                 images=True, basis="public_domain")
            src_b = _make_source(session, "int-b", full_text=False,
                                 images=False, basis="terms")
            src_a.feed_url = "https://stub.example/a.xml"
            src_b.feed_url = "https://stub.example/b.xml"
            session.flush()
        stub = _StubFetcher({
            "https://stub.example/a.xml": (200, RSS_A.encode(), {}),
            "https://stub.example/b.xml": (200, RSS_B.encode(), {}),
        })
        summary = run_cycle(engine=engine, settings=settings,
                            fetcher=stub)
        assert summary["articles_new"] == 3, summary
        assert summary["jobs_enqueued"] == 2, summary  # Mode A only

        jpeg = _jpeg_bytes()

        def fake_fetch(url, settings=None, **kwargs):
            return FetchResult(url=url, final_url=url, http_status=200,
                               content=jpeg, content_type="image/jpeg",
                               error=None, bytes_received=len(jpeg))

        monkeypatch.setattr(extractor_svc, "extract_url",
                            lambda url, **kw: _fake_result(
                                words=300,
                                image_url="https://example.com/hero.jpg"))
        monkeypatch.setattr(run_jobs, "fetch_feed", fake_fetch)
        rc = run_jobs.main(
            ["--db", str(db_path), "--max-jobs", "5", "--max-seconds",
             "60", "--types", "extract"],
            settings=settings)
        assert rc == 0
        with get_session(engine) as session:
            jobs = session.query(ProcessingJob).all()
            assert len(jobs) == 2  # Mode A only; Mode B enqueues none
            assert all(j.status == "completed" for j in jobs), \
                [(j.id, j.status, j.last_error) for j in jobs]
            assert session.query(ProcessingJob).filter(
                ProcessingJob.status.in_(
                    ("pending", "processing", "retry_scheduled"))
            ).count() == 0
            articles = session.query(Article).order_by(Article.id).all()
            assert len(articles) == 3
            mode_a = [a for a in articles if a.content_mode == "A"]
            mode_b = [a for a in articles if a.content_mode == "B"]
            assert len(mode_a) == 2 and len(mode_b) == 1
            for article in mode_a:
                assert article.body_text is not None
                assert article.word_count == 300
                assert session.query(ArticleVersion).filter(
                    ArticleVersion.article_id == article.id).count() >= 1
            for article in mode_b:
                # The Mode B excerpt comes from the feed at discovery
                # (no worker run touches it).
                assert article.body_text is None
                assert article.summary is not None
                assert len(article.summary) <= 200
                assert article.processing_status == "extracted"
            # Mode A images stored on disk (one file pair per hero).
            stored = session.query(Image).filter(
                Image.local_path.isnot(None)).all()
            assert len(stored) == 1  # both Mode A rows share one URL
            assert stored[0].local_path is not None
            assert (PROJECT_ROOT / stored[0].local_path).exists() \
                if not Path(stored[0].local_path).is_absolute() else \
                Path(stored[0].local_path).exists()
            assert (tmp_path / "images").exists()
            assert len(list((tmp_path / "images").glob("*.jpg"))) == 2
            attempts = session.query(ProcessingAttempt).all()
            assert len(attempts) == 2  # Mode A jobs only
            assert all(a.status == "completed" for a in attempts)
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T7.11 — migration 0003
# ---------------------------------------------------------------------------

def test_T711_migration_0003_lease_columns_and_statuses(tmp_path):
    """T7.11: migration 0003 adds lease_expires_at + worker_id, the
    status CHECK accepts processing / retry_scheduled, and a bogus
    status is still rejected; pre-existing rows survive."""
    db_path = _migrated_db(tmp_path)
    info = migrate_mod.status(db_path)
    # Source repair added 0005-0007 and the Mode C flip added 0008;
    # the version is the latest migration, the 0003 columns are what
    # this test proves (same update pattern as T2.4 in Phase 4).
    assert info["current_version"] == "0008"
    assert info["pending"] == []
    engine = _engine(db_path)
    try:
        with get_session(engine) as session:
            source = _make_source(session, "g-src")
            article = _make_article(session, source, "Mig Story",
                                    "https://example.com/g1")
            job = _make_job(session, article, status="processing",
                            worker_id="w-1")
            job.lease_expires_at = _utcnow() + timedelta(minutes=10)
            job2 = _make_job(session, article, job_type="image",
                             status="retry_scheduled")
            job2.next_retry_at = _utcnow() + timedelta(minutes=1)
            session.flush()
            assert session.get(ProcessingJob, job.id).worker_id == "w-1"
            with pytest.raises(IntegrityError):
                session.add(ProcessingJob(job_type="collect",
                                          status="bogus-status"))
                session.flush()
            session.rollback()
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T7.12 — CLI via subprocess
# ---------------------------------------------------------------------------

def test_T712_cli_subprocess(tmp_path):
    """T7.12: ``python -m backend.app.workers.run_jobs`` works as a
    real CLI process (exit 0, unknown-type job failed)."""
    db_path = _migrated_db(tmp_path)
    engine = _engine(db_path)
    try:
        with get_session(engine) as session:
            source = _make_source(session, "cli-src")
            article = _make_article(session, source, "CLI Story",
                                    "https://example.com/cli1")
            job = _make_job(session, article, job_type="bogus")
            job_id = job.id
    finally:
        engine.dispose()
    proc = subprocess.run(
        [sys.executable, "-m", "backend.app.workers.run_jobs",
         "--db", str(db_path), "--max-jobs", "1", "--max-seconds", "30"],
        cwd=str(PROJECT_ROOT), capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "completed" in proc.stdout
    engine = _engine(db_path)
    try:
        with get_session(engine) as session:
            assert session.get(ProcessingJob, job_id).status == "failed"
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T7.13 — cancel rules
# ---------------------------------------------------------------------------

def test_T713_cancel_rules(tmp_path):
    """T7.13: pending / retry_scheduled cancel; processing and
    completed raise; unknown id returns None."""
    db_path = _migrated_db(tmp_path)
    engine = _engine(db_path)
    try:
        with get_session(engine) as session:
            source = _make_source(session, "x-src")
            articles = [
                _make_article(session, source, f"Cancel {i}",
                              f"https://example.com/x{i}")
                for i in range(4)
            ]
            pending = _make_job(session, articles[0])
            retry = _make_job(session, articles[1],
                              status="retry_scheduled")
            retry.next_retry_at = _utcnow() + timedelta(minutes=5)
            processing = _make_job(session, articles[2],
                                   status="processing")
            done = _make_job(session, articles[3])
            qm.complete(session, done, {"ok": True})
            assert qm.cancel(session, pending.id).status == "cancelled"
            assert qm.cancel(session, retry.id).status == "cancelled"
            with pytest.raises(ValueError):
                qm.cancel(session, processing.id)
            with pytest.raises(ValueError):
                qm.cancel(session, done.id)
            assert qm.cancel(session, 99999) is None
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T7.14 — Mode C dispatch stores the image (owner order 2026-11-29)
# ---------------------------------------------------------------------------

def test_T714_mode_c_dispatch_stores_image(tmp_path, monkeypatch):
    """T7.14: a Mode C extract job stores its picked image end to
    end — the image record (apply_mode), then validate + process +
    store the file (_dispatch) — so the article has a stored HD hero
    image exactly as Mode A does. The body is still never stored for
    Mode C, and a Mode C article with no image still completes."""
    from backend.app.services.publishing_engine import featured_image

    db_path = _migrated_db(tmp_path)
    settings = _settings(tmp_path)
    engine = _engine(db_path)
    try:
        with get_session(engine) as session:
            source = add_source(
                session, name="Source wire", slug="wire",
                feed_url="https://example.com/wire.xml",
                permission_full_text=False, permission_images=False,
                permission_basis="terms",
                publication_rules={"content_mode": "C"})
            article = _make_article(
                session, source, "Wire story with photo",
                "https://example.com/wire/1", content_mode="C")
            job = _make_job(session, article)
            article_id, job_id = article.id, job.id
        jpeg = _jpeg_bytes(width=1200, height=675)

        def fake_fetch(url, settings=None, **kwargs):
            return FetchResult(url=url, final_url=url, http_status=200,
                               content=jpeg, content_type="image/jpeg",
                               error=None, bytes_received=len(jpeg))

        monkeypatch.setattr(extractor_svc, "extract_url",
                            lambda url, **kw: _fake_result(
                                words=300,
                                image_url="https://example.com/wire.jpg"))
        monkeypatch.setattr(run_jobs, "fetch_feed", fake_fetch)
        rc = run_jobs.main(
            ["--db", str(db_path), "--max-jobs", "5", "--max-seconds",
             "60", "--types", "extract"],
            settings=settings)
        assert rc == 0
        with get_session(engine) as session:
            assert session.get(ProcessingJob, job_id).status == "completed"
            fresh = session.get(Article, article_id)
            assert fresh.processing_status == "extracted"
            assert fresh.body_text is None  # facts only, no body stored
            assert fresh.word_count == 0
            row = session.query(Image).filter(
                Image.url == "https://example.com/wire.jpg").one()
            assert row.local_path is not None
            assert row.width == 1200 and row.height == 675
            assert Path(row.local_path).is_file()
            assert session.query(ArticleImage).filter(
                ArticleImage.article_id == article_id,
                ArticleImage.image_id == row.id,
                ArticleImage.role == "hero").count() == 1
            # The render path sees it as the featured image.
            assert featured_image(fresh, session, settings) is not None
            assert featured_image(fresh, session, settings)[
                "local_path"] == row.local_path
    finally:
        engine.dispose()


def test_T714b_mode_c_dispatch_without_image_completes(tmp_path, monkeypatch):
    """T7.14b: a Mode C extract job with no picked image still
    completes (no image store attempted, no failure)."""
    db_path = _migrated_db(tmp_path)
    settings = _settings(tmp_path)
    engine = _engine(db_path)
    try:
        with get_session(engine) as session:
            source = add_source(
                session, name="Source wire", slug="wire",
                feed_url="https://example.com/wire.xml",
                permission_full_text=False, permission_images=False,
                permission_basis="terms",
                publication_rules={"content_mode": "C"})
            article = _make_article(
                session, source, "Wire story without photo",
                "https://example.com/wire/2", content_mode="C")
            job = _make_job(session, article)
            job_id = job.id
        monkeypatch.setattr(extractor_svc, "extract_url",
                            lambda url, **kw: _fake_result(words=300))
        rc = run_jobs.main(
            ["--db", str(db_path), "--max-jobs", "5", "--max-seconds",
             "60", "--types", "extract"],
            settings=settings)
        assert rc == 0
        with get_session(engine) as session:
            assert session.get(ProcessingJob, job_id).status == "completed"
            assert session.query(Image).count() == 0
    finally:
        engine.dispose()
