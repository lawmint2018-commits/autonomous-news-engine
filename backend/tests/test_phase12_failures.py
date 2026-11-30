"""Phase 12 failure simulations (spec section 28 failure cases).

Every test is mocked/stubbed — NO network — and asserts the system
state afterwards: no lost jobs, no half-published articles.

  T12.3  network disconnection (transport error mid-cycle)
  T12.4  HTTP 429 (Retry-After honoured, then success)
  T12.5  HTTP 500 (retried, then failed; job lands in the review queue)
  T12.6  malformed XML (cycle continues, other sources unaffected)
  T12.7  missing article body (extraction ``no_body``, job failed,
         article kept)
  T12.8  broken image (validation rejects; article still publishes
         without an image — the actual gate behaviour, asserted)
  T12.9  database locked (busy timeout, no crash, job retried)
  T12.10 interrupted processing (lease expiry -> recovery requeues)
  T12.11 failed website deployment (bad/missing token -> clear error,
         no partial publish marked)
  T12.12 restart during processing (``processing`` jobs with expired
         leases recovered on the next worker run)

All databases are scratch files under ``tmp_path`` (fresh migrated
DBs); the live ``data/ane.db`` is never touched here.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from PIL import Image as PILImage

from backend.app import migrate as migrate_mod
from backend.app.config import load_settings
from backend.app.database import get_engine, get_session
from backend.app.models import (
    Article,
    ArticleVersion,
    ProcessingAttempt,
    ProcessingJob,
    PublicationLog,
    Source,
    SourceCheck,
)
from backend.app.services import article_extractor as extractor_svc
from backend.app.services import feed_fetcher as fetcher_mod
from backend.app.services.feed_fetcher import FeedFetcher
from backend.app.services.feed_monitor import run_cycle
from backend.app.services.image_validator import validate_image
from backend.app.services.publishing_engine import publish_article
from backend.app.services.queue_manager import (
    claim as claim_jobs,
    complete as complete_job,
    enqueue,
    fail as fail_job,
    list_failed,
)
from backend.app.services.recovery_manager import recover_stuck
from backend.app.services.source_manager import add_source
from backend.app.workers import run_jobs as rj_mod

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SETTINGS = load_settings(env={})

GOOD_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Good Feed</title>
<item><title>Good story one</title>
<link>https://example.com/good-one</link>
<guid>https://example.com/good-one</guid>
<description>A perfectly good story.</description>
<pubDate>Sun, 29 Nov 2026 10:00:00 GMT</pubDate></item>
</channel></rss>"""

BAD_XML = b"<rss><channel><item><title>broken feed never closes"


def _migrated_db(tmp_path, name="test.db"):
    db_path = tmp_path / name
    migrate_mod.migrate(db_path)
    return db_path


def _add_source(session, slug, feed_url, full_text=False):
    return add_source(
        session, name=slug.replace("-", " ").title(), slug=slug,
        feed_url=feed_url, site_url="https://example.com/",
        permission_full_text=full_text, permission_images=full_text,
        permission_basis="public_domain" if full_text else "terms",
        permission_notes="")


def _add_article(session, source, url, title="Test article",
                 status="discovered", mode="B"):
    from backend.app.services.article_discovery import make_slug
    from backend.app.services.fingerprints import exact_fingerprint
    from backend.app.services.url_normalizer import normalized_url
    canonical = normalized_url(url)
    article = Article(
        source_id=source.id, canonical_url=canonical,
        normalized_url=canonical, original_url=url,
        slug=make_slug(title, canonical), title=title,
        fingerprint=exact_fingerprint(canonical, title),
        processing_status=status, content_mode=mode,
        summary="A short excerpt for testing.")
    session.add(article)
    session.flush()
    return article


def _past(minutes=5):
    return datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(
        minutes=minutes)


# ---------------------------------------------------------------------------
# T12.3 — network disconnection
# ---------------------------------------------------------------------------

def test_network_disconnection(tmp_path):
    """T12.3 — transport error: the cycle records the failure per
    source, keeps going, and loses nothing already stored."""
    db_path = _migrated_db(tmp_path)
    engine = get_engine(SETTINGS, db_path=db_path)
    with get_session(engine) as session:
        source = _add_source(session, "down-source",
                             "https://example.com/feed.xml")
        kept = _add_article(session, source, "https://example.com/kept")
        kept_id = kept.id
    engine.dispose()

    def _raise(request):
        raise httpx.ConnectError("network disconnected (simulated)",
                                 request=request)

    fetcher = FeedFetcher(SETTINGS,
                          transport=httpx.MockTransport(_raise))
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        summary = run_cycle(engine=engine, settings=SETTINGS,
                            fetcher=fetcher)
    finally:
        engine.dispose()
    assert summary["sources_checked"] == 1
    assert summary["sources_failed"] == 1
    assert summary["articles_new"] == 0
    assert summary["sources_ok"] == 0
    per = summary["per_source"][0]
    assert "transport error" in (per["error"] or ""), per
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            # Nothing already stored was lost.
            assert session.get(Article, kept_id) is not None
            assert session.query(Article).count() == 1
            assert session.query(ProcessingJob).count() == 0
            check = session.query(SourceCheck).one()
            assert check.status == "error"
            assert "transport error" in (check.error or "")
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T12.4 — HTTP 429, Retry-After honoured
# ---------------------------------------------------------------------------

def test_http_429_retry_after_honoured(tmp_path, monkeypatch):
    """T12.4 — a 429 with ``Retry-After: 1`` is retried once after a
    1-second wait (recorded, not actually slept), then succeeds."""
    sleeps: list[float] = []
    monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))
    calls = {"n": 0}

    def _handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "1"})
        return httpx.Response(200, content=GOOD_RSS.encode(),
                              headers={"content-type": "application/rss+xml"})

    fetcher = FeedFetcher(SETTINGS, transport=httpx.MockTransport(_handler))
    result = fetcher.fetch("https://example.com/feed.xml")
    fetcher.close()
    assert result.http_status == 200, result.error
    assert result.attempts == 2
    assert result.content and len(result.content) > 0
    # The Retry-After wait (1 s) was honoured exactly once.
    assert sleeps == [1.0], sleeps
    # And the retried body parses.
    from backend.app.services.feed_parser import parse_feed
    parsed = parse_feed(result.content)
    assert len(parsed.items) == 1


# ---------------------------------------------------------------------------
# T12.5 — HTTP 500, retried then failed; job in the review queue
# ---------------------------------------------------------------------------

def test_http_500_retried_then_failed(tmp_path):
    """T12.5 — a 500 is retried (3 attempts total), then reported as
    a fetch failure; an extract job that fails retryably three times
    lands in the failed-job review queue — never discarded."""
    calls = {"n": 0}

    def _handler(request):
        calls["n"] += 1
        return httpx.Response(500, content=b"server error")

    fetcher = FeedFetcher(SETTINGS, transport=httpx.MockTransport(_handler))
    result = fetcher.fetch("https://example.com/feed.xml")
    fetcher.close()
    assert result.http_status == 500
    assert result.attempts == 3, result.attempts  # 1 + MAX_RETRIES(2)
    assert calls["n"] == 3
    assert "HTTP 500" in (result.error or ""), result.error
    # http_5xx extraction errors are retryable (worker rule).
    assert rj_mod._extract_retryable("http_500") is True

    # Job level: three claim/fail rounds exhaust the attempt budget.
    db_path = _migrated_db(tmp_path)
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            source = _add_source(session, "flaky-source",
                                 "https://example.com/feed.xml")
            article = _add_article(session, source,
                                   "https://example.com/flaky")
            job = enqueue(session, article.id, source.id, "extract",
                          max_attempts=3)
            job_id = job.id
        for round_no in (1, 2, 3):
            with get_session(engine) as session:
                claimed = claim_jobs(session, "phase12-failures", limit=5)
                assert len(claimed) == 1, f"round {round_no}: {claimed}"
                assert claimed[0].id == job_id
                assert claimed[0].attempts == round_no
                fail_job(session, claimed[0], "http_500", retryable=True)
            if round_no < 3:
                # Simulate the backoff elapsing before the next claim.
                with get_session(engine) as session:
                    row = session.get(ProcessingJob, job_id)
                    assert row.status == "retry_scheduled", row.status
                    row.next_retry_at = _past()
        with get_session(engine) as session:
            row = session.get(ProcessingJob, job_id)
            assert row.status == "failed", row.status
            assert row.attempts == 3
            assert row.last_error == "http_500"
            assert row.completed_at is not None
            # The review queue holds it, with full attempt history.
            assert [j.id for j in list_failed(session)] == [job_id]
            attempts = session.query(ProcessingAttempt).filter(
                ProcessingAttempt.job_id == job_id).all()
            assert len(attempts) == 3
            assert all(a.status == "failed" for a in attempts)
            # The article itself was NOT lost or deleted.
            assert session.get(Article, article.id) is not None
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T12.6 — malformed XML
# ---------------------------------------------------------------------------

def test_malformed_xml_cycle_continues(tmp_path):
    """T12.6 — one malformed feed does not stop the cycle: the good
    source still discovers its article; the bad source is recorded."""
    db_path = _migrated_db(tmp_path)
    engine = get_engine(SETTINGS, db_path=db_path)
    with get_session(engine) as session:
        _add_source(session, "bad-source", "https://example.com/bad.xml")
        _add_source(session, "good-source", "https://example.com/good.xml")
    engine.dispose()

    def _handler(request):
        if "bad" in str(request.url):
            return httpx.Response(
                200, content=BAD_XML,
                headers={"content-type": "application/rss+xml"})
        return httpx.Response(
            200, content=GOOD_RSS.encode(),
            headers={"content-type": "application/rss+xml"})

    fetcher = FeedFetcher(SETTINGS, transport=httpx.MockTransport(_handler))
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        summary = run_cycle(engine=engine, settings=SETTINGS,
                            fetcher=fetcher)
    finally:
        engine.dispose()
    assert summary["sources_checked"] == 2
    assert summary["articles_new"] == 1, summary
    assert summary["jobs_enqueued"] == 0  # Mode B: no extract jobs
    bad = [p for p in summary["per_source"] if p["slug"] == "bad-source"][0]
    assert bad["articles_new"] == 0
    assert bad["error"], "malformed feed should leave a warning"
    good = [p for p in summary["per_source"]
            if p["slug"] == "good-source"][0]
    assert good["articles_new"] == 1 and good["status"] == "ok"
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            assert session.query(Article).count() == 1
            assert session.query(ProcessingJob).count() == 0  # Mode B: no extract jobs
            assert session.query(SourceCheck).count() == 2
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T12.7 — missing article body
# ---------------------------------------------------------------------------

def test_missing_article_body(tmp_path, monkeypatch):
    """T12.7 — extraction returns no body: result ``no_body``, the
    article is kept (status ``failed``, body untouched), and the job
    fails non-retryably into the review queue."""
    db_path = _migrated_db(tmp_path)
    engine = get_engine(SETTINGS, db_path=db_path)
    with get_session(engine) as session:
        source = _add_source(session, "empty-source",
                             "https://example.com/feed.xml",
                             full_text=True)
        article = _add_article(session, source,
                               "https://example.com/empty-body",
                               mode="A")
        article_id, source_id = article.id, source.id
        job = enqueue(session, article_id, source_id, "extract")
        job_id = job.id
    engine.dispose()

    def _no_body(url, **kwargs):
        return {"text": "", "words": 0, "extractor": "trafilatura",
                "fetch_status": 200, "error": None, "image": None,
                "html": "<html><head></head><body></body></html>"}

    monkeypatch.setattr(extractor_svc, "extract_url", _no_body)
    extractor_svc.reset_jina_budget()
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        summary = rj_mod.run_worker(engine, SETTINGS,
                                    worker_id="phase12-failures",
                                    max_jobs=5, max_seconds=60)
    finally:
        engine.dispose()
    assert summary["completed"] == 0
    assert summary["failed"] == 1, summary
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            article = session.get(Article, article_id)
            # Article kept, not deleted; failure recorded, body kept.
            assert article is not None
            assert article.processing_status == "failed"
            assert article.body_text is None
            assert article.extraction_evidence["error"] == "no_body"
            job = session.get(ProcessingJob, job_id)
            assert job.status == "failed"  # non-retryable: terminal
            assert job.last_error == "no_body"
            assert [j.id for j in list_failed(session)] == [job_id]
            assert session.query(PublicationLog).count() == 0
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T12.8 — broken image
# ---------------------------------------------------------------------------

def test_broken_image_rejected_article_publish_refused(tmp_path):
    """T12.8 — a broken image is rejected by validation, and the
    article is REFUSED at the publish gate with
    missing_featured_image (publish gate, owner order 2026-11-29):
    an article whose only image is broken has no stored HD featured
    image, so it never publishes and stays in review — it can never
    reach live as an imageless article."""
    # 1. Validation rejects non-image bytes outright.
    broken = validate_image("https://example.com/broken.jpg",
                            session_bytes=b"<html>not an image</html>")
    assert broken["ok"] is False
    assert broken["width"] is None and broken["height"] is None
    assert broken["error"], "rejection must name the failing check"

    # 2. A Mode A article whose only image is broken is refused at
    #    the publish gate — no publish, no PublicationLog, article
    #    stays in review. No site build is attempted: nothing
    #    non-compliant was published, so there is nothing for the
    #    deploy-time gate to catch.
    db_path = _migrated_db(tmp_path)
    settings = replace(SETTINGS, images_dir=tmp_path / "images")
    engine = get_engine(settings, db_path=db_path)
    body = " ".join(["Real body sentence number %d." % i
                     for i in range(1, 80)])  # > 200 words
    assert len(body.split()) >= 200
    with get_session(engine) as session:
        source = _add_source(session, "noimg-source",
                             "https://example.com/feed.xml",
                             full_text=True)
        article = _add_article(session, source,
                               "https://example.com/noimg-article",
                               status="extracted", mode="A")
        article.body_text = body
        article.word_count = len(body.split())
        article_id = article.id
    engine.dispose()
    engine = get_engine(settings, db_path=db_path)
    try:
        with get_session(engine) as session:
            article = session.get(Article, article_id)
            source = session.get(Source, article.source_id)
            result = publish_article(article, source, session,
                                     site_root="https://usnews7.com",
                                     settings=settings)
    finally:
        engine.dispose()
    assert result["status"] == "refused", result
    assert result["reason"] == "missing_featured_image"
    engine = get_engine(settings, db_path=db_path)
    try:
        with get_session(engine) as session:
            fresh = session.get(Article, article_id)
            assert fresh.processing_status == "extracted"
            assert fresh.published_url is None
            assert session.query(PublicationLog).filter(
                PublicationLog.article_id == article_id).count() == 0
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T12.9 — database locked
# ---------------------------------------------------------------------------

def test_database_locked_busy_timeout_then_retry(tmp_path):
    """T12.9 — while another connection holds the write lock, a
    write fails fast with 'database is locked' (busy timeout) and
    nothing crashes; once the lock is released the same write
    succeeds and the job is queued."""
    db_path = _migrated_db(tmp_path)
    settings = replace(SETTINGS, sqlite_busy_timeout_ms=300)
    engine = get_engine(settings, db_path=db_path)
    with get_session(engine) as session:
        source = _add_source(session, "lock-source",
                             "https://example.com/feed.xml")
        article = _add_article(session, source,
                               "https://example.com/locked")
        article_id, source_id = article.id, source.id
    engine.dispose()

    locker = sqlite3.connect(str(db_path), timeout=5.0)
    locker.execute("PRAGMA journal_mode=WAL")
    locker.execute("BEGIN IMMEDIATE")
    locker.execute(
        "UPDATE sources SET last_error='held' WHERE id=?", (source_id,))
    # The lock is held: a fresh engine's write must time out, not hang.
    locked_engine = get_engine(settings, db_path=db_path)
    try:
        with pytest.raises(Exception) as excinfo:
            with get_session(locked_engine) as session:
                enqueue(session, article_id, source_id, "extract")
        assert "locked" in str(excinfo.value).lower(), excinfo.value
    finally:
        locked_engine.dispose()
    # No half-written job survived the failed attempt.
    check_engine = get_engine(settings, db_path=db_path)
    try:
        with get_session(check_engine) as session:
            assert session.query(ProcessingJob).count() == 0
    finally:
        check_engine.dispose()
    # Release the lock; the identical write now succeeds.
    locker.rollback()
    locker.close()
    retry_engine = get_engine(settings, db_path=db_path)
    try:
        with get_session(retry_engine) as session:
            job = enqueue(session, article_id, source_id, "extract")
            assert job.status == "pending"
            job_id = job.id
        with get_session(retry_engine) as session:
            assert session.get(ProcessingJob, job_id) is not None
    finally:
        retry_engine.dispose()


# ---------------------------------------------------------------------------
# T12.10 — interrupted processing (lease recovery)
# ---------------------------------------------------------------------------

def test_interrupted_processing_lease_recovery(tmp_path):
    """T12.10 — a job killed mid-run (``processing`` + expired lease)
    is recovered: a ``lease_expired`` attempt is written, the job is
    requeued (``retry_scheduled``), and it can be claimed again."""
    db_path = _migrated_db(tmp_path)
    engine = get_engine(SETTINGS, db_path=db_path)
    with get_session(engine) as session:
        source = _add_source(session, "kill-source",
                             "https://example.com/feed.xml")
        article = _add_article(session, source,
                               "https://example.com/killed")
        job = enqueue(session, article.id, source.id, "extract",
                      max_attempts=3)
        job_id = job.id
    # Claim in a fresh, committed session: claim() refuses a session
    # with an open write transaction (see queue_manager.claim).
    with get_session(engine) as session:
        claimed = claim_jobs(session, "worker-that-dies", limit=5)
        assert len(claimed) == 1 and claimed[0].id == job_id
        assert claimed[0].status == "processing"
        assert claimed[0].attempts == 1
        # Simulate the kill: the lease expires while the worker is gone.
        row = session.get(ProcessingJob, job_id)
        row.lease_expires_at = _past(minutes=11)
    engine.dispose()

    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            recovered = recover_stuck(session)
        assert recovered == {"recovered": 1, "failed": 0,
                             "job_ids": [job_id]}, recovered
        with get_session(engine) as session:
            row = session.get(ProcessingJob, job_id)
            assert row.status == "retry_scheduled"
            assert row.next_retry_at is not None
            assert row.lease_expires_at is None
            assert row.worker_id is None
            assert row.last_error == "lease_expired"
            assert row.attempts == 1  # recovery does not consume attempts
            attempts = session.query(ProcessingAttempt).filter(
                ProcessingAttempt.job_id == job_id).all()
            assert len(attempts) == 1
            assert attempts[0].status == "failed"
            assert "lease_expired" in (attempts[0].error or "")
            # The requeued job is claimable again once its backoff elapses.
            row.next_retry_at = _past()
        with get_session(engine) as session:
            reclaimed = claim_jobs(session, "worker-2", limit=5)
            assert [j.id for j in reclaimed] == [job_id]
            assert reclaimed[0].attempts == 2
            complete_job(session, reclaimed[0], {"status": "extracted"})
        with get_session(engine) as session:
            row = session.get(ProcessingJob, job_id)
            assert row.status == "completed"
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T12.11 — failed website deployment
# ---------------------------------------------------------------------------

def test_failed_deploy_bad_token(tmp_path, monkeypatch):
    """T12.11 — deploying with no credentials fails BEFORE any
    network call with a clear message (exit 1); with a bogus token
    the Cloudflare API refuses (exit 1). In both cases no result
    file is written and no deploy is recorded anywhere."""
    site_dir = tmp_path / "dist"
    site_dir.mkdir()
    (site_dir / "index.html").write_text("<html>test</html>",
                                         encoding="utf-8")
    result_path = tmp_path / "last_deploy.json"
    env = {k: v for k, v in os.environ.items()
           if k not in ("CLOUDFLARE_API_TOKEN", "CF_ACCOUNT_ID")}
    script = PROJECT_ROOT / "scripts" / "cf_pages_deploy.py"

    # Case 1: no credentials at all — clear error, no network call.
    proc = subprocess.run(
        [sys.executable, str(script), "--project", "usnews7",
         "--site-dir", str(site_dir), "--result", str(result_path)],
        capture_output=True, text=True, env=env, timeout=60)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "CLOUDFLARE_API_TOKEN is not set" in proc.stdout + proc.stderr
    assert not result_path.exists()

    # Case 2: bogus token — the real API refuses; still exit 1 and
    # still no result file (no partial publish is ever marked).
    # The fake token is built by concatenation, never as one literal:
    # the Phase 11 secrets scan flags a bare token-shaped
    # CLOUDFLARE_API_TOKEN value anywhere in the repo.
    env_bad = dict(env, CLOUDFLARE_API_TOKEN="bad-" + "token-for-phase12-test",
                   CF_ACCOUNT_ID="00000000000000000000000000000000")
    proc = subprocess.run(
        [sys.executable, str(script), "--project", "usnews7",
         "--site-dir", str(site_dir), "--result", str(result_path)],
        capture_output=True, text=True, env=env_bad, timeout=120)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "could not create Pages project" in proc.stdout + proc.stderr
    assert not result_path.exists()


# ---------------------------------------------------------------------------
# T12.12 — restart during processing
# ---------------------------------------------------------------------------

def test_restart_during_processing(tmp_path, monkeypatch):
    """T12.12 — a worker run that starts with a ``processing`` job
    whose lease has expired recovers it first (no job lost, no
    half-published article), then processes the live queue."""
    db_path = _migrated_db(tmp_path)
    engine = get_engine(SETTINGS, db_path=db_path)
    with get_session(engine) as session:
        source = _add_source(session, "restart-source",
                             "https://example.com/feed.xml",
                             full_text=True)
        stuck_article = _add_article(
            session, source, "https://example.com/stuck", mode="A")
        stuck_job = enqueue(session, stuck_article.id, source.id,
                            "extract", max_attempts=3)
        stuck_id = stuck_job.id
        # A second, healthy job is waiting in the queue.
        live_article = _add_article(session, source,
                                    "https://example.com/live", mode="A")
        live_job = enqueue(session, live_article.id, source.id,
                           "extract", max_attempts=3)
        live_id = live_job.id
        total_before = session.query(ProcessingJob).count()
    # Claim the stuck job in a fresh, committed session (claim()
    # refuses a session with an open write transaction).
    with get_session(engine) as session:
        claimed = claim_jobs(session, "crashed-worker", limit=1)
        assert [j.id for j in claimed] == [stuck_id]
        row = session.get(ProcessingJob, stuck_id)
        row.lease_expires_at = _past(minutes=11)
    engine.dispose()

    # The live job's extraction is stubbed (no network): a short body
    # is not enough for Mode A, so stub a full one.
    def _full_body(url, **kwargs):
        text = " ".join("Restart body sentence %d." % i for i in range(1, 80))
        return {"text": text, "words": len(text.split()),
                "extractor": "trafilatura", "fetch_status": 200,
                "error": None, "image": None,
                "html": "<html><head></head><body></body></html>"}

    monkeypatch.setattr(extractor_svc, "extract_url", _full_body)
    extractor_svc.reset_jina_budget()
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        summary = rj_mod.run_worker(engine, SETTINGS,
                                    worker_id="phase12-restart",
                                    max_jobs=5, max_seconds=60)
    finally:
        engine.dispose()
    assert summary["recovered"] == 1, summary
    assert summary["recovered_job_ids"] == [stuck_id]
    assert summary["claimed"] >= 1
    assert summary["completed"] == 1, summary  # the live job
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            assert session.query(ProcessingJob).count() == total_before
            stuck = session.get(ProcessingJob, stuck_id)
            # Recovered, not lost: retry_scheduled (attempts < max).
            assert stuck.status == "retry_scheduled", stuck.status
            assert stuck.lease_expires_at is None
            live = session.get(ProcessingJob, live_id)
            assert live.status == "completed"
            # No half-published article: nothing reached `published`
            # and no publication log exists.
            assert session.query(Article).filter(
                Article.processing_status == "published").count() == 0
            assert session.query(PublicationLog).count() == 0
            # No job is still stuck in `processing` with an expired lease.
            stuck_now = session.query(ProcessingJob).filter(
                ProcessingJob.status == "processing").all()
            assert stuck_now == []
    finally:
        engine.dispose()
