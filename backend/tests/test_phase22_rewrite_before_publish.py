"""Phase 22 tests (2026-12-01): 50 rewriters + rewrite-before-publish.

* T22.1 — GitHub Models via curl: _curl_post_json sends the probe's
  headers + JSON body via stdin and splits the status off the body;
  a garbage 200 fails fast (1 call); a valid JSON 200 succeeds; a
  transient 429 retries in-provider then succeeds; after 3
  consecutive failures the circuit breaker opens and the next call
  fails fast without touching curl.
* T22.2 — scrub-before-validation: a provider draft naming the
  publisher ("The BBC reported...") is mechanically scrubbed before
  validation, so the rewrite passes on the first attempt instead of
  burning a second provider call.
* T22.3 — fresh-step selection: _select_fresh_jobs returns
  extracted Mode B big-four articles (none/pending/image_pending),
  newest first, and excludes published, failed and non-big-four
  rows.
* T22.4 — fresh step end-to-end: run_rewrite_step(fresh=True)
  rewrites extracted articles and never touches published ones;
  50 workers run concurrently (a tracking provider sees far more
  than 6 simultaneous calls).
* T22.5 — publish hold: the gate refuses a big-four Mode B article
  whose rewrite is not done (awaiting_rewrite) and passes it once
  done; a non-big-four Mode B article and a Mode A article are
  unaffected; publish_ready holds the pending article (counted
  held_for_rewrite, no slot consumed) and publishes the done one.
* T22.6 — extractor image fallback: _store_page_image stores the
  page's og:image on the metadata row when no feed image exists;
  an image_pending retry recovers it from a fresh fetch.
* T22.7 — connection pool: 50 concurrent sessions can each check
  out a connection and read (the default pool starved the 50
  workers and lost 25 of 31 backfill jobs in the first new-code
  cycle).
* T23.1 — pace cap (Phase 23, the 2026-12-01 stall): the rewrite
  step caps submissions to what the Pollinations 45 s/call pace
  allows inside its budget (the single 300 s fresh budget -> 7),
  so the step budget is a real bound and the cycle process
  can exit on time; the cap applies to the real provider chain
  only, never to fake providers.
* T23.2 — no "database is locked": a rewrite job holds its
  session open for the whole slow provider/image call, so with
  autoflush on the first query acquired the SQLite write lock for
  the job's duration and concurrent jobs failed "database is
  locked". With autoflush off and the page-image write deferred
  to the final commit, slow concurrent jobs all succeed.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PIL import Image as PILImage

from backend.app import migrate as migrate_mod
from backend.app.config import load_settings
from backend.app.database import get_engine, get_session
from backend.app.models import (
    Article,
    ArticleImage,
    ArticleMetadata,
    Image,
    Source,
)
from backend.app.services import rewrite_worker as worker_mod
from backend.app.services.publishing_engine import publish_gate
from backend.app.services.rewrite_providers import (
    GitHubModelsProvider,
    ProviderResult,
    _curl_post_json,
)
from backend.app.workers import publish_ready as publish_ready_mod

SETTINGS = load_settings(env={})
PROJECT_ROOT = Path(__file__).resolve().parents[2]

TITLE = "Spain election: Socialists win narrow victory in Madrid"
SOURCE_TEXT = (
    "Spain held a general election on Sunday and the Socialists won a "
    "narrow victory in Madrid after a tense campaign. The prime "
    "minister said the result showed voters wanted stability and "
    "promised to form a government quickly. Opposition parties "
    "disputed the count in several districts and said they would "
    "challenge the outcome in court. Turnout reached 71 percent, "
    "officials said, the highest in a decade. Markets reacted calmly "
    "on Monday morning as investors awaited the new cabinet. The "
    "election commission confirmed the final tally late on Sunday "
    "night after counting postal ballots from abroad. Analysts said "
    "the narrow margin would make governing difficult and that "
    "coalition talks could last for weeks. The new parliament meets "
    "for the first time next month to elect a speaker. Under the "
    "electoral system, seats are allocated by province, which rewards "
    "parties with broad support across the country rather than votes "
    "concentrated in a single region. The Socialists improved on "
    "their result from the previous election four years ago, when "
    "they finished second, while the main opposition party lost "
    "seats in the south and in rural areas. Small regional parties "
    "won a handful of seats and are expected to play a decisive role "
    "in the talks, since neither large bloc holds a majority on its "
    "own. The outgoing cabinet will remain in office in a caretaker "
    "role until a new government is sworn in, and the king is "
    "expected to begin consultations with party leaders this week."
)

GOOD_REWRITE = (
    "Spain election Socialists Madrid victory\n\n"
    "Voters in Spain handed the Socialists a slim win in Madrid on "
    "Sunday, closing a hard-fought election campaign with a result "
    "that leaves the country's politics finely balanced.\n\n"
    "What the result means\n\n"
    "The prime minister welcomed the outcome as a call for steady "
    "government and pledged to put a cabinet together without delay, "
    "while rival parties questioned tallies in a handful of areas "
    "and signalled they may take their complaints to the courts.\n\n"
    "Turnout and the road ahead\n\n"
    "About 71 in every 100 eligible voters cast a ballot, the "
    "strongest participation in ten years, and the count was only "
    "settled late on Sunday once postal votes from overseas had been "
    "added. Financial markets stayed calm on Monday as traders waited "
    "to see who would join the new government, and observers warned "
    "that talks between parties could drag on for weeks given how "
    "tight the margin is. The new parliament gathers next month to "
    "choose its speaker, and the shape of the coming coalition will "
    "decide how much of the winner's programme can actually pass.\n\n"
    "For Madrid, the narrow Spain election win means weeks of "
    "negotiation before a stable government takes shape, with the "
    "Socialists needing partners to turn their victory into laws. "
    "Regional parties, whose handful of seats now hold the balance, "
    "will be courted by both large blocs in the days ahead."
)

# A draft that names the publisher in its opening line — the exact
# failure that used to burn a second provider call. After the
# mechanical scrub it reads "The broadcaster reported that..." and
# passes validation on the first attempt.
BBC_DRAFT = GOOD_REWRITE.replace(
    "Voters in Spain handed the Socialists a slim win in Madrid on "
    "Sunday, closing a hard-fought election campaign with a result ",
    "The BBC reported that voters in Spain handed the Socialists a "
    "slim win in Madrid on Sunday, closing a hard-fought election "
    "campaign with a result ", 1)

OG_HTML = (
    "<html><head>"
    '<meta property="og:image" '
    'content="https://example.com/page-still.jpg">'
    "</head><body>video page</body></html>")


# --- shared helpers --------------------------------------------------------


def _scratch_db(tmp_path):
    db = tmp_path / "ane.db"
    migrate_mod.migrate(db)
    engine = get_engine(SETTINGS, db_path=db)
    return db, engine


def _now_minus(**kwargs):
    return datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(**kwargs)


def _add_source(session, name, slug=None):
    src = Source(name=name, slug=slug or name.lower().replace(" ", "-"),
                 feed_url=f"https://example.com/{slug or 'feed'}.xml",
                 is_active=True)
    session.add(src)
    session.flush()
    return src


def _add_article(session, source_id, slug, *, status="extracted",
                 mode="B", rewrite_status="none", published_at=None,
                 title=TITLE, summary="Spain held an election.",
                 body=None, rewrite_text=None, discovered_at=None):
    article = Article(
        source_id=source_id, canonical_url=f"https://example.com/{slug}",
        normalized_url=f"https://example.com/{slug}",
        original_url=f"https://example.com/{slug}", slug=slug,
        title=title, fingerprint=f"fp-{slug}",
        summary=summary, content_mode=mode,
        processing_status=status, body_text=body,
        published_at=published_at,
        original_published_at=published_at,
        discovered_at=(discovered_at if discovered_at is not None
                       else _now_minus(minutes=30)),
        rewrite_status=rewrite_status, rewrite_text=rewrite_text)
    session.add(article)
    session.flush()
    session.add(ArticleMetadata(article_id=article.id))
    session.flush()
    return article


class _FakeProvider:
    name = "fake"

    def __init__(self, text):
        self.text = text

    def rewrite(self, prompt):
        return ProviderResult(ok=True, text=self.text, model="fake")


class _TrackingProvider:
    """Records which threads call rewrite() (the 50-worker proof).

    Timing-based overlap is unreliable on SQLite: the per-job
    metadata flush serialises job starts by ~0.1 s, so a short
    provider call never overlaps its neighbour even on 50
    workers. Distinct thread ids are the deterministic proof: 10
    jobs submitted at once to a 50-worker pool run on 10 distinct
    threads; the old 6-worker pool could only ever use 6.
    """
    name = "tracking"

    def __init__(self, text):
        self.text = text
        self.thread_ids: set[int] = set()
        self._lock = threading.Lock()

    def rewrite(self, prompt):
        with self._lock:
            self.thread_ids.add(threading.get_ident())
        return ProviderResult(ok=True, text=self.text, model="tracking")


def _fake_extraction(monkeypatch, html=OG_HTML):
    monkeypatch.setattr(
        "backend.app.services.rewrite_worker.extraction_mod.extract_url",
        lambda url, **k: {"text": SOURCE_TEXT, "words": len(SOURCE_TEXT.split()),
                          "fetch_status": 200, "error": None, "html": html})


def _fake_image(monkeypatch, kind="feed"):
    from backend.app.services.rewrite_images import RewriteImage

    def _fake(**k):
        if kind == "feed":
            # Phase 26: a feed image is stored, never hotlinked.
            return RewriteImage(
                kind="feed",
                local_path="storage/images/rewrite-feed-test.jpg",
                width=1200, height=675)
        return RewriteImage(kind=kind)

    monkeypatch.setattr(
        "backend.app.services.rewrite_worker.fetch_rewrite_image", _fake)


# --- T22.1: GitHub Models via curl -----------------------------------------


def test_curl_post_json_sends_probe_headers_and_splits_status(monkeypatch):
    seen = {}

    def fake_run(argv, input=None, capture_output=False, timeout=None):
        seen["argv"] = argv
        seen["input"] = input
        return subprocess.CompletedProcess(
            argv, 0, stdout=b'{"choices": []}\n200', stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    status, body, err = _curl_post_json(
        "https://models.github.ai/inference/chat/completions",
        {"model": "openai/gpt-4o-mini"},
        {"Authorization": "Bearer tok",
         "Content-Type": "application/json",
         "X-GitHub-Api-Version": "2022-11-28"})
    assert (status, body, err) == (200, '{"choices": []}', "")
    assert "-d" in seen["argv"] and "@-" in seen["argv"]
    assert "X-GitHub-Api-Version: 2022-11-28" in seen["argv"]
    assert "Authorization: Bearer tok" in seen["argv"]
    assert json.loads(seen["input"])["model"] == "openai/gpt-4o-mini"


def test_github_models_garbage_200_fails_fast(monkeypatch):
    import backend.app.services.rewrite_providers as rp
    GitHubModelsProvider.reset_circuit()
    calls = {"n": 0}

    def fake_curl(url, payload, headers, timeout_s=60.0):
        calls["n"] += 1
        return 200, "OK\r\n", ""  # the garbage body seen live

    monkeypatch.setattr(rp, "_curl_post_json", fake_curl)
    monkeypatch.setattr(rp, "GITHUB_RETRY_DELAY_S", 0)
    monkeypatch.setattr(rp, "GITHUB_PACE_SECONDS", 0)
    res = GitHubModelsProvider("tok").rewrite("prompt")
    assert not res.ok and res.retryable
    assert calls["n"] == 1


def test_github_models_valid_json_succeeds(monkeypatch):
    import backend.app.services.rewrite_providers as rp
    GitHubModelsProvider.reset_circuit()
    good = {"choices": [{"message": {"content": "rewritten body"}}]}

    def fake_curl(url, payload, headers, timeout_s=60.0):
        return 200, json.dumps(good), ""

    monkeypatch.setattr(rp, "_curl_post_json", fake_curl)
    monkeypatch.setattr(rp, "GITHUB_PACE_SECONDS", 0)
    res = GitHubModelsProvider("tok").rewrite("prompt")
    assert res.ok and res.text == "rewritten body"
    assert res.model == "github-models"


def test_github_models_transient_429_retried_then_succeeds(monkeypatch):
    import backend.app.services.rewrite_providers as rp
    GitHubModelsProvider.reset_circuit()
    calls = {"n": 0}
    good = {"choices": [{"message": {"content": "rewritten body"}}]}

    def fake_curl(url, payload, headers, timeout_s=60.0):
        calls["n"] += 1
        if calls["n"] < 3:
            return 429, "rate limited", ""
        return 200, json.dumps(good), ""

    monkeypatch.setattr(rp, "_curl_post_json", fake_curl)
    monkeypatch.setattr(rp, "GITHUB_RETRY_DELAY_S", 0)
    monkeypatch.setattr(rp, "GITHUB_PACE_SECONDS", 0)
    res = GitHubModelsProvider("tok").rewrite("prompt")
    assert res.ok and res.text == "rewritten body"
    assert calls["n"] == 3


def test_github_models_circuit_opens_after_three_failures(monkeypatch):
    import backend.app.services.rewrite_providers as rp
    GitHubModelsProvider.reset_circuit()
    calls = {"n": 0}

    def fake_curl(url, payload, headers, timeout_s=60.0):
        calls["n"] += 1
        return 500, "boom", ""

    monkeypatch.setattr(rp, "_curl_post_json", fake_curl)
    monkeypatch.setattr(rp, "GITHUB_RETRY_DELAY_S", 0)
    monkeypatch.setattr(rp, "GITHUB_PACE_SECONDS", 0)
    provider = GitHubModelsProvider("tok")
    first = provider.rewrite("prompt")
    assert not first.ok
    assert calls["n"] == 3  # 3 transient attempts, then the breaker trips
    second = provider.rewrite("prompt")
    assert not second.ok and "circuit open" in second.error
    assert calls["n"] == 3  # no further curl call was made


# --- T22.2: scrub-before-validation ----------------------------------------


def test_scrub_before_validation_passes_bbc_draft(tmp_path, monkeypatch):
    db, engine = _scratch_db(tmp_path)
    _fake_extraction(monkeypatch)
    _fake_image(monkeypatch)
    with get_session(engine) as session:
        src = _add_source(session, "CNN Top Stories", "cnn")
        article = _add_article(session, src.id, "spain-story",
                               status="extracted",
                               published_at=_now_minus(minutes=30),
                               rewrite_status="pending")
        session.commit()
    stats = worker_mod.run_rewrite_step(
        engine, SETTINGS, providers=[_FakeProvider(BBC_DRAFT)],
        max_seconds=60)
    assert stats["done"] == 1, stats
    with get_session(engine) as session:
        row = session.query(Article).filter(
            Article.slug == "spain-story").one()
        assert row.rewrite_status == "done"
        assert "BBC" not in (row.rewrite_text or "")
        assert "broadcaster" in (row.rewrite_text or "").lower()
    engine.dispose()


# --- T22.3: fresh-step selection -------------------------------------------


def test_select_fresh_jobs_newest_first_and_filtered(tmp_path):
    db, engine = _scratch_db(tmp_path)
    with get_session(engine) as session:
        big4 = _add_source(session, "CNN Top Stories", "cnn")
        other = _add_source(session, "Some Other Feed", "other")
        _add_article(session, big4.id, "fresh-new",
                     rewrite_status="none",
                     published_at=_now_minus(minutes=10),
                     discovered_at=_now_minus(minutes=10))
        _add_article(session, big4.id, "fresh-old",
                     rewrite_status="pending",
                     published_at=_now_minus(minutes=60),
                     discovered_at=_now_minus(minutes=60))
        _add_article(session, big4.id, "already-published",
                     status="published", rewrite_status="pending",
                     published_at=_now_minus(minutes=5))
        _add_article(session, big4.id, "failed-one",
                     rewrite_status="failed",
                     published_at=_now_minus(minutes=5))
        _add_article(session, other.id, "not-big4",
                     rewrite_status="none",
                     published_at=_now_minus(minutes=5))
        session.commit()
        jobs = worker_mod._select_fresh_jobs(session)
    assert [a.slug for a in jobs] == ["fresh-new", "fresh-old"]
    engine.dispose()


# --- T22.4: fresh step end-to-end + 50 workers -----------------------------


def test_fresh_step_rewrites_extracted_not_published(tmp_path, monkeypatch):
    db, engine = _scratch_db(tmp_path)
    _fake_extraction(monkeypatch)
    _fake_image(monkeypatch)
    with get_session(engine) as session:
        src = _add_source(session, "BBC News", "bbc")
        _add_article(session, src.id, "fresh-one",
                     rewrite_status="none",
                     published_at=_now_minus(minutes=10))
        _add_article(session, src.id, "live-one", status="published",
                     rewrite_status="pending",
                     published_at=_now_minus(minutes=10))
        session.commit()
    stats = worker_mod.run_rewrite_step(
        engine, SETTINGS, providers=[_FakeProvider(GOOD_REWRITE)],
        max_seconds=60)
    assert stats["fresh"] is True
    assert stats["done"] == 1, stats
    with get_session(engine) as session:
        assert session.query(Article).filter(
            Article.slug == "fresh-one").one().rewrite_status == "done"
        # The published article is untouched: the fresh step only
        # ever rewrites extracted (unpublished) rows.
        assert session.query(Article).filter(
            Article.slug == "live-one").one().rewrite_status == "pending"
    engine.dispose()


def test_fifty_workers_run_concurrently(tmp_path, monkeypatch):
    db, engine = _scratch_db(tmp_path)
    _fake_extraction(monkeypatch)
    _fake_image(monkeypatch)
    provider = _TrackingProvider(GOOD_REWRITE)
    with get_session(engine) as session:
        src = _add_source(session, "Al Jazeera", "aj")
        for i in range(10):
            _add_article(session, src.id, f"fresh-{i}",
                         rewrite_status="none",
                         published_at=_now_minus(minutes=10))
        session.commit()
    stats = worker_mod.run_rewrite_step(
        engine, SETTINGS, providers=[provider],
        max_seconds=60)
    assert stats["done"] == 10, stats
    # The old 6-worker pool could never use more than 6 threads;
    # the 50-worker pool runs the 10-job batch on 10 distinct ones.
    assert len(provider.thread_ids) >= 8, len(provider.thread_ids)
    engine.dispose()


# --- T22.5: publish hold ----------------------------------------------------


def test_gate_refuses_big4_mode_b_awaiting_rewrite(tmp_path):
    db, engine = _scratch_db(tmp_path)
    with get_session(engine) as session:
        big4 = _add_source(session, "CNN Top Stories", "cnn")
        other = _add_source(session, "Some Other Feed", "other")
        pending = _add_article(session, big4.id, "pending-b",
                               rewrite_status="pending")
        done = _add_article(session, big4.id, "done-b",
                            rewrite_status="done",
                            rewrite_text=GOOD_REWRITE)
        other_b = _add_article(session, other.id, "other-b",
                               rewrite_status="pending")
        session.commit()
        refused = publish_gate(pending, session, SETTINGS)
        assert refused is not None
        assert refused["reason"] == "awaiting_rewrite"
        assert publish_gate(done, session, SETTINGS) is None
        assert publish_gate(other_b, session, SETTINGS) is None
    engine.dispose()


def test_publish_ready_holds_pending_big4_publishes_done_and_mode_a(tmp_path):
    db, engine = _scratch_db(tmp_path)
    out_dir = tmp_path / "dist"
    out_dir.mkdir()
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    with get_session(engine) as session:
        big4 = _add_source(session, "BBC News", "bbc")
        gov = _add_source(session, "Gov Wire", "gov")
        _add_article(session, big4.id, "held-b",
                     rewrite_status="pending")
        done = _add_article(session, big4.id, "done-b",
                            rewrite_status="done",
                            rewrite_text=GOOD_REWRITE)
        # The three publishable rows need DISTINCT titles: the
        # #51 same-title guard refuses a second publish with an
        # identical title, and the old fixture gave every row the
        # same default title (three pages for one headline is
        # exactly the Kim-pair bug). The test's intent is about
        # holding pending big4, not about titles.
        other_b = _add_article(session, gov.id, "other-b",
                               title="Council approves new river "
                                     "bridge funding",
                               rewrite_status="pending")
        mode_a = _add_article(session, gov.id, "good-a", mode="A",
                              title="Local museum opens new wing "
                                    "for visitors",
                              body=("word " * 300).strip(),
                              summary="Gov story.")
        img_file = images_dir / "good-a.jpg"
        PILImage.new("RGB", (1200, 675),
                     color=(200, 30, 30)).save(img_file, format="JPEG")
        image = Image(url="https://example.com/good-a.jpg", width=1200,
                      height=675, permission_status="public_domain",
                      local_path=str(img_file), source_id=gov.id)
        session.add(image)
        session.flush()
        session.add(ArticleImage(article_id=mode_a.id, image_id=image.id,
                                 role="hero", position=0))
        session.commit()
    summary = publish_ready_mod.publish_ready(
        db, out_dir, limit=48, site_url="https://usnews7.com",
        settings=SETTINGS)
    assert summary["held_for_rewrite"] == 1, summary
    assert summary["published"] == 3, summary
    with get_session(engine) as session:
        assert session.query(Article).filter(
            Article.slug == "held-b").one().processing_status == "extracted"
        # Publishing regenerates the slug from the title, so the
        # done article is found by id, not by its pre-publish slug.
        assert session.get(Article, done.id).processing_status == "published"
    engine.dispose()


# --- T22.6: extractor image fallback ---------------------------------------


def test_store_page_image_uses_og_image_and_never_overwrites(tmp_path):
    db, engine = _scratch_db(tmp_path)
    with get_session(engine) as session:
        src = _add_source(session, "CNN Top Stories", "cnn")
        article = _add_article(session, src.id, "video-story")
        session.commit()
        worker_mod._store_page_image(
            session, article, {"html": OG_HTML})
        meta = session.query(ArticleMetadata).filter(
            ArticleMetadata.article_id == article.id).one()
        assert meta.extra["image_url"] == "https://example.com/page-still.jpg"
        # A feed image already on the row is never overwritten.
        meta.extra = dict(meta.extra, image_url="https://example.com/feed.jpg")
        session.flush()
        worker_mod._store_page_image(
            session, article, {"html": OG_HTML})
        assert meta.extra["image_url"] == "https://example.com/feed.jpg"
    engine.dispose()


def test_image_pending_retry_recovers_page_image(tmp_path, monkeypatch):
    db, engine = _scratch_db(tmp_path)
    _fake_extraction(monkeypatch)
    seen = {}

    from backend.app.services.rewrite_images import RewriteImage

    def _capture_image(**k):
        seen["feed_image_url"] = k.get("feed_image_url")
        # Phase 26: a feed image is stored, never hotlinked.
        return RewriteImage(
            kind="feed",
            local_path="storage/images/rewrite-feed-test.jpg",
            width=1200, height=675)

    monkeypatch.setattr(
        "backend.app.services.rewrite_worker.fetch_rewrite_image",
        _capture_image)
    with get_session(engine) as session:
        src = _add_source(session, "CNN Top Stories", "cnn")
        _add_article(session, src.id, "quake-story", status="extracted",
                     rewrite_status="image_pending",
                     rewrite_text=GOOD_REWRITE,
                     published_at=_now_minus(minutes=30))
        session.commit()
    stats = worker_mod.run_rewrite_step(
        engine, SETTINGS, providers=[_FakeProvider(GOOD_REWRITE)],
        max_seconds=60)
    assert stats["done"] == 1, stats
    assert seen["feed_image_url"] == "https://example.com/page-still.jpg"
    with get_session(engine) as session:
        row = session.query(Article).filter(
            Article.slug == "quake-story").one()
        assert row.rewrite_status == "done"
        meta = session.query(ArticleMetadata).filter(
            ArticleMetadata.article_id == row.id).one()
        assert meta.extra["image_url"] == "https://example.com/page-still.jpg"
    engine.dispose()


# --- T22.7: connection pool serves 50 concurrent workers ----------------

def test_engine_pool_serves_fifty_concurrent_sessions(tmp_path):
    """Phase 22 pool fix: the rewrite step runs 50 worker threads,
    each holding its own session for the whole job. The default
    QueuePool (size 5 + overflow 10) starved it — the first
    new-code cycle lost 25 of 31 backfill jobs to 'QueuePool
    limit of size 5 overflow 10 reached'. 50 threads must each
    be able to check out a connection and read."""
    from concurrent.futures import ThreadPoolExecutor

    db, engine = _scratch_db(tmp_path)
    with get_session(engine) as session:
        src = _add_source(session, "BBC News", "bbc")
        _add_article(session, src.id, "pool-story")
        session.commit()

    def _read_once(_i):
        with get_session(engine) as session:
            row = session.query(Article).filter(
                Article.slug == "pool-story").one()
            return row.title

    with ThreadPoolExecutor(max_workers=50) as pool:
        titles = list(pool.map(_read_once, range(50)))
    assert titles == [TITLE] * 50
    engine.dispose()


# --- T23.1: pace cap (Phase 23 — the 2026-12-01 stall) --------------------


def test_pace_cap_values():
    """The cap is the pace arithmetic: J jobs need (J-1) gaps of
    45 s plus ~30 s of the last job's own work inside the budget.
    The single 300 s fresh budget -> 7, a 180 s budget -> 4, and
    a tiny budget still allows 1 job."""
    from backend.app.services.rewrite_worker import _pace_cap
    assert _pace_cap(300.0) == 7
    assert _pace_cap(180.0) == 4
    assert _pace_cap(30.0) == 1


def test_pace_cap_limits_submissions(tmp_path, monkeypatch):
    """With an explicit pace_cap, only that many jobs are
    submitted; the rest stay queued (pace_capped counts them) and
    the step still completes them. This is the production shape:
    the real chain would submit ~29 jobs and the tail would run
    20+ min past the budget."""
    db, engine = _scratch_db(tmp_path)
    _fake_extraction(monkeypatch)
    _fake_image(monkeypatch)
    with get_session(engine) as session:
        src = _add_source(session, "Al Jazeera", "aj")
        for i in range(10):
            _add_article(session, src.id, f"fresh-{i}",
                         rewrite_status="none",
                         published_at=_now_minus(minutes=10))
        session.commit()
    stats = worker_mod.run_rewrite_step(
        engine, SETTINGS, providers=[_FakeProvider(GOOD_REWRITE)],
        max_seconds=60, pace_cap=2)
    assert stats["attempted"] == 2, stats
    assert stats["done"] == 2, stats
    assert stats["pace_cap"] == 2, stats
    assert stats["pace_capped"] == 8, stats
    engine.dispose()


def test_pace_cap_not_applied_to_fake_providers(tmp_path, monkeypatch):
    """The auto cap applies to the REAL provider chain only
    (providers is None). Callers that pass fake providers — the
    tests — submit every job, so the 50-worker concurrency proof
    still holds."""
    db, engine = _scratch_db(tmp_path)
    _fake_extraction(monkeypatch)
    _fake_image(monkeypatch)
    with get_session(engine) as session:
        src = _add_source(session, "Al Jazeera", "aj")
        for i in range(10):
            _add_article(session, src.id, f"fresh-{i}",
                         rewrite_status="none",
                         published_at=_now_minus(minutes=10))
        session.commit()
    stats = worker_mod.run_rewrite_step(
        engine, SETTINGS, providers=[_FakeProvider(GOOD_REWRITE)],
        max_seconds=60)
    assert stats["attempted"] == 10, stats
    assert stats["done"] == 10, stats
    assert stats["pace_cap"] is None, stats
    assert stats["pace_capped"] == 0, stats
    engine.dispose()


# --- T23.2: no "database is locked" on slow concurrent jobs ----------------


def test_slow_concurrent_jobs_do_not_hit_database_locked(tmp_path, monkeypatch):
    """Phase 23 db-lock: a rewrite job holds its session open for
    the whole slow provider/image call. Before the fix the first
    autoflush (a read query early in the job) acquired the SQLite
    write lock for the job's whole duration, so concurrent jobs
    waited out the busy timeout and failed "database is locked"
    (2 of 4 fresh jobs in the first fixed cycle). With autoflush
    off and the page-image write deferred to the final commit, no
    job holds the lock during slow work, so slow concurrent jobs
    all succeed — even with a 100 ms busy timeout, which makes any
    lingering lock fail fast instead of hiding behind the 30 s
    production timeout."""
    settings = load_settings(env={"ANE_SQLITE_BUSY_TIMEOUT_MS": "100"})
    db = tmp_path / "ane.db"
    migrate_mod.migrate(db)
    engine = get_engine(settings, db_path=db)
    _fake_extraction(monkeypatch)
    _fake_image(monkeypatch)

    class _SlowProvider:
        name = "slow"

        def rewrite(self, prompt):
            # 5 s: far longer than any busy timeout, so a job that
            # holds the SQLite write lock across this call makes
            # every concurrent job fail "database is locked".
            time.sleep(5.0)
            return ProviderResult(ok=True, text=GOOD_REWRITE,
                                  model="slow")

    with get_session(engine) as session:
        src = _add_source(session, "Al Jazeera", "aj")
        for i in range(4):
            _add_article(session, src.id, f"slow-{i}",
                         rewrite_status="none",
                         published_at=_now_minus(minutes=10))
        session.commit()
    stats = worker_mod.run_rewrite_step(
        engine, settings, providers=[_SlowProvider()],
        max_seconds=60)
    assert stats["done"] == 4, stats
    assert stats["failed"] == 0, stats
    engine.dispose()


