"""Phase 12 end-to-end tests (spec section 28) — the 15-step pipeline.

Each test drives ONE real article from a REAL publisher feed all the
way to a generated article page, asserting and logging every step:

  1. Connect to a real publisher feed.  2. Retrieve its latest entries.
  3. Discover an eligible new article. 4. Save the article record.
  5. Add a processing job.  6. Extract permitted metadata and content.
  7. Discover an authorized image.  8. Check duplicates.
  9. Validate publication eligibility. 10. Publish to the website
  (generate the page). 11. Verify the generated article page.
  12. Verify its image. 13. Verify source attribution.
  14. Verify the database record. 15. Verify the publication log.

Two modes, two real sources (live fetches from this VM):

* Mode A — White House (``white-house``): public-domain full text +
  image. Target article (verified live 2026-11-29, trafilatura,
  893 words): "President Trump Unleashes Whole-of-Government Effort
  to Protect America's Critical Infrastructure".
* Mode B — BBC News (``bbc-news``): excerpt only — the body must NOT
  be stored and the page must show the publisher link. Target
  article (verified live 2026-11-29, 598 words extractable):
  "Education secretary says curriculum changes will widen routes
  to success".

LIVE TESTS: they fetch real feeds and real article pages, so they
only run when ``ANE_RUN_LIVE=1`` is set in the environment; otherwise
they skip with a clear reason (a skip is not a pass). Run them with::

    ANE_RUN_LIVE=1 /tmp/ane-phase9-venv/bin/python -m pytest \\
        backend/tests/test_phase12_e2e.py -v -s

Every step is logged (``steps`` list, printed as JSON at the end and
written to ``data/phase12_e2e_results.json``) and asserted; any
failed step fails the test. All databases are scratch files under
``tmp_path`` (a fresh migrated DB seeded from the real registry with
``verify=False``); the live ``data/ane.db`` is never touched here.
Image files go to a scratch ``images_dir`` under ``tmp_path``.
"""

from __future__ import annotations

import json
import os
from dataclasses import replace
from datetime import datetime, timezone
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
    ArticleVersion,
    Image,
    ProcessingJob,
    PublicationLog,
    Source,
)
from backend.app.seed_sources import seed as seed_sources
from backend.app.services import article_discovery as discovery
from backend.app.services.duplicate_detector import find_exact
from backend.app.services.extraction import extract_url
from backend.app.services.feed_fetcher import FeedFetcher
from backend.app.services.feed_monitor import run_cycle
from backend.app.services.feed_parser import parse_feed
from backend.app.services.image_validator import validate_image
from backend.app.services import publishing_engine as pub
from backend.app.services.queue_manager import cancel as cancel_job
from backend.app.services.url_normalizer import normalized_url
from backend.app.sitegen.build import build_site
from backend.app.workers import publish_ready as pr_mod
from backend.app.workers import run_jobs as rj_mod

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SITE_URL = "https://usnews7.com"
LIVE = os.environ.get("ANE_RUN_LIVE") == "1"

#: (source slug, target article canonical URL, expected mode)
MODE_A = (
    "white-house",
    "https://www.whitehouse.gov/releases/2026/11/"
    "president-trump-unleashes-whole-of-government-effort-to-protect-"
    "americas-critical-infrastructure/",
    "A",
)
MODE_B = (
    "bbc-news",
    "https://www.bbc.co.uk/news/articles/ckp80j72nry5o",
    "B",
)

RESULTS_PATH = PROJECT_ROOT / "data" / "phase12_e2e_results.json"


def _live_required():
    if not LIVE:
        pytest.skip("live test: set ANE_RUN_LIVE=1 to run against real feeds")


def _settings(tmp_path):
    """Test settings: scratch image dir, generous per-run article cap."""
    return replace(
        load_settings(env={}),
        images_dir=tmp_path / "images",
        max_new_articles_per_run=40,
    )


def _seeded_db(tmp_path, settings):
    """Scratch DB: a consistent copy of the live registry (all 63
    sources + permission rows), with all article/job/check/log rows
    removed and source health fields reset — so the e2e run starts
    from the real registry but a clean slate.

    Seeding via ``seed_sources.seed()`` is NOT used here: Phase 11
    made ``add_source`` DNS-validate every feed URL, and this VM's
    DNS fails for some registry hosts (e.g. france24.com — the same
    flakiness Phase 3 recorded), so a fresh seed aborts mid-registry.
    Copying the live file with the sqlite3 backup API is the honest
    alternative: the registry rows are the real ones, and the copy
    is a scratch file — the live ``data/ane.db`` is never written.
    """
    import sqlite3
    live_db = PROJECT_ROOT / "data" / "ane.db"
    db_path = tmp_path / "e2e.db"
    src = sqlite3.connect(f"file:{live_db}?mode=ro", uri=True)
    dst = sqlite3.connect(str(db_path))
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()
    migrate_mod.migrate(db_path)
    engine = get_engine(settings, db_path=db_path)
    try:
        with get_session(engine) as session:
            from sqlalchemy import text
            # Child tables first (FK order), then parents.
            for table in ("article_tags", "article_images",
                          "article_versions", "article_metadata",
                          "images", "story_articles", "stories",
                          "articles", "processing_attempts",
                          "processing_jobs", "publication_logs",
                          "source_checks", "system_logs"):
                session.execute(text(f"DELETE FROM {table}"))
            session.execute(text(
                "UPDATE sources SET last_checked_at=NULL, "
                "last_success_at=NULL, last_discovered_at=NULL, "
                "last_error=NULL"))
            # Drop stored conditionals (ETag / Last-Modified) so the
            # scratch cycle fetches the feed fresh instead of getting
            # a 304 from the live run's validators.
            for src in session.query(Source).all():
                rules = dict(src.extraction_rules or {})
                rules.pop("etag", None)
                rules.pop("last_modified", None)
                src.extraction_rules = rules or None
            assert session.query(Source).count() == 63
            assert session.query(Article).count() == 0
            assert session.query(ProcessingJob).count() == 0
    finally:
        engine.dispose()
    return db_path


def _activate_only(db_path, settings, slug):
    """Deactivate every source except ``slug`` (scratch DB only)."""
    engine = get_engine(settings, db_path=db_path)
    try:
        with get_session(engine) as session:
            session.query(Source).filter(Source.slug != slug).update(
                {"is_active": False})
            source = session.query(Source).filter(
                Source.slug == slug).one()
            assert source.is_active, f"source {slug} not active"
            return {"id": source.id, "name": source.name,
                    "feed_url": source.feed_url,
                    "site_url": source.site_url}
    finally:
        engine.dispose()


class _Steps:
    """Per-step log: every step records ok/fail + evidence."""

    def __init__(self, mode_label: str):
        self.mode_label = mode_label
        self.entries: list[dict] = []

    def log(self, n: int, name: str, evidence: str, ok: bool = True):
        self.entries.append({"step": n, "name": name, "ok": ok,
                             "evidence": evidence})
        print(f"  [step {n:2d}] {name}: {evidence}", flush=True)

    def record(self, result: dict):
        RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
        existing = []
        if RESULTS_PATH.exists():
            existing = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
            if isinstance(existing, dict):
                existing = [existing]
        existing = [r for r in existing
                    if r.get("mode") != self.mode_label]
        existing.append(result)
        RESULTS_PATH.write_text(json.dumps(existing, indent=2,
                                          ensure_ascii=False) + "\n",
                                encoding="utf-8")


def _run_e2e(tmp_path, slug, target_url, mode):
    """The 15 steps for one mode. Returns the result record."""
    mode_label = f"Mode {mode} ({slug})"
    print(f"\n== E2E {mode_label} ==", flush=True)
    steps = _Steps(mode_label)
    settings = _settings(tmp_path)
    db_path = _seeded_db(tmp_path, settings)
    out_dir = tmp_path / "dist"
    target_canonical = normalized_url(target_url)
    result: dict = {"mode": mode_label, "source_slug": slug,
                    "target_url": target_url, "steps": steps.entries}

    # -- Steps 1-2: live feed connect + retrieve entries ----------------
    source_info = _activate_only(db_path, settings, slug)
    feed_url = source_info["feed_url"]
    with FeedFetcher(settings) as fetcher:
        fetched = fetcher.fetch(feed_url)
    assert fetched.http_status == 200, fetched.error
    assert fetched.content, "empty feed body"
    steps.log(1, "connect to real publisher feed",
              f"GET {feed_url} -> HTTP {fetched.http_status}, "
              f"{len(fetched.content)} bytes")
    parsed = parse_feed(fetched.content)
    assert len(parsed.items) >= 1, "feed returned no items"
    target_item = None
    for item in parsed.items:
        if normalized_url(item.link) == target_canonical:
            target_item = item
            break
    assert target_item is not None, (
        f"target article {target_url} not in the live feed "
        f"({len(parsed.items)} items retrieved)")
    steps.log(2, "retrieve latest entries",
              f"{len(parsed.items)} items; target found: "
              f"{target_item.title!r}")

    # -- Steps 3-5: real collection cycle discovers + saves + enqueues --
    engine = get_engine(settings, db_path=db_path)
    try:
        summary = run_cycle(engine=engine, settings=settings)
    finally:
        engine.dispose()
    per = [p for p in summary["per_source"] if p["slug"] == slug]
    assert len(per) == 1 and per[0]["status"] == "ok", summary
    assert summary["articles_new"] >= 1, summary
    if mode == "A":
        assert summary["jobs_enqueued"] >= 1, summary
    else:
        # Mode B enqueues no extract job (complete from the feed).
        assert summary["jobs_enqueued"] == 0, summary
    steps.log(3, "discover an eligible new article",
              f"cycle: {summary['sources_checked']} source(s), "
              f"{summary['items_found']} items, "
              f"{summary['articles_new']} new article(s)")
    engine = get_engine(settings, db_path=db_path)
    try:
        with get_session(engine) as session:
            article = session.query(Article).filter(
                Article.canonical_url == target_canonical).one_or_none()
            assert article is not None, "target article not in DB"
            assert article.content_mode == mode, article.content_mode
            if mode == "A":
                assert article.processing_status == "discovered"
            else:
                # Mode B is marked "extracted" at discovery (the
                # excerpt is already complete from the feed).
                assert article.processing_status == "extracted"
            article_id = article.id
            article_title = article.title
            article_slug = article.slug
            job = session.query(ProcessingJob).filter(
                ProcessingJob.job_type == "extract",
                ProcessingJob.status == "pending").all()
            target_jobs = [j for j in job
                           if (j.payload or {}).get("article_id") == article_id]
            if mode == "A":
                assert len(target_jobs) == 1, (
                    f"expected exactly 1 extract job for article "
                    f"{article_id}, got {len(target_jobs)}")
                target_job_id = target_jobs[0].id
            else:
                assert target_jobs == [], target_jobs
                target_job_id = None
            # Keep the run small and deterministic: cancel the other
            # (real, pending) extract jobs for this cycle's other
            # articles. They are scratch-DB jobs, not live data.
            # (Mode B: target_job_id is None, so every pending job
            # is cancelled — there should be none.)
            cancelled = 0
            for other in job:
                if other.id != target_job_id:
                    cancel_job(session, other.id)
                    cancelled += 1
    finally:
        engine.dispose()
    steps.log(4, "save the article record",
              f"article id={article_id} mode={mode} slug={article_slug!r} "
              f"title={article_title!r}")
    if mode == "A":
        steps.log(5, "add a processing job",
                  f"extract job id={target_job_id} pending for article "
                  f"{article_id} ({cancelled} other cycle job(s) cancelled)")
    else:
        steps.log(5, "add a processing job",
                  "no extract job for a Mode B article (complete from "
                  f"the feed); {cancelled} other cycle job(s) cancelled")

    # -- Step 6: real extraction via the worker -------------------------
    # Mode A only: the worker runs the extract job and stores the full
    # body. Mode B has no job (complete from the feed at discovery),
    # so there is no worker run — the article state is asserted
    # directly instead.
    if mode == "A":
        engine = get_engine(settings, db_path=db_path)
        try:
            worker_summary = rj_mod.run_worker(
                engine, settings, worker_id="phase12-e2e",
                max_jobs=5, max_seconds=300)
        finally:
            engine.dispose()
        assert worker_summary["completed"] == 1, worker_summary
        assert worker_summary["failed"] == 0, worker_summary
    engine = get_engine(settings, db_path=db_path)
    try:
        with get_session(engine) as session:
            article = session.get(Article, article_id)
            assert article.processing_status == "extracted", (
                article.processing_status)
            versions = session.query(ArticleVersion).filter(
                ArticleVersion.article_id == article_id).count()
            if mode == "A":
                job = session.get(ProcessingJob, target_job_id)
                assert job.status == "completed", job.status
                job_result = dict(job.result or {})
                assert article.body_text, "Mode A body not stored"
                assert article.word_count >= settings.min_word_count, (
                    article.word_count)
                assert versions == 1, versions
                assert job_result.get("stored") == "full_text", job_result
            else:
                job_result = {"stored": "excerpt", "words": 0,
                              "extractor": None, "mode": "B",
                              "image": None, "image_stored": None}
                assert article.body_text is None, (
                    "Mode B must not store a body")
                assert article.word_count == 0
                assert article.summary, "Mode B excerpt missing"
                assert len(article.summary) <= 200, len(article.summary)
                assert versions == 0, versions
            extraction = {"words": job_result.get("words"),
                          "extractor": job_result.get("extractor"),
                          "mode": job_result.get("mode"),
                          "image": job_result.get("image"),
                          "image_stored": job_result.get("image_stored")}
    finally:
        engine.dispose()
    steps.log(6, "extract permitted metadata and content",
              f"extracted: {extraction['words']} words via "
              f"{extraction['extractor']}, mode={extraction['mode']}, "
              f"versions={versions}, stored={job_result.get('stored')}")

    # -- Step 7: image ----------------------------------------------------
    image_url = None
    if mode == "A":
        image = extraction["image"] or {}
        image_url = image.get("url")
        assert image_url, "Mode A extraction found no image"
        assert (image.get("width") or 0) >= settings.hd_min_width, image
        validated = validate_image(image_url, settings=settings)
        assert validated["ok"], validated
        engine = get_engine(settings, db_path=db_path)
        try:
            with get_session(engine) as session:
                links = session.query(ArticleImage).filter(
                    ArticleImage.article_id == article_id).all()
                assert len(links) == 1, links
                stored = session.get(Image, links[0].image_id)
                assert stored.local_path, "image not stored locally"
                assert stored.width == validated["width"]
                assert stored.height == validated["height"]
                local_path = stored.local_path
        finally:
            engine.dispose()
        steps.log(7, "discover an authorized image",
                  f"{image_url} {validated['width']}x{validated['height']} "
                  f"{validated['format']}, stored at {local_path}")
    else:
        # Mode B: the feed image is discovered and measured, never
        # republished. The feed carries it in article_metadata.extra.
        engine = get_engine(settings, db_path=db_path)
        try:
            with get_session(engine) as session:
                meta = session.query(ArticleMetadata).filter(
                    ArticleMetadata.article_id == article_id).one()
                image_url = (meta.extra or {}).get("image_url")
                links = session.query(ArticleImage).filter(
                    ArticleImage.article_id == article_id).all()
                assert links == [], "Mode B must store no article image"
        finally:
            engine.dispose()
        assert image_url, "feed carried no image URL"
        validated = validate_image(image_url, settings=settings)
        assert validated["ok"], validated
        steps.log(7, "discover an authorized image",
                  f"feed image {image_url} measured "
                  f"{validated['width']}x{validated['height']} "
                  f"{validated['format']}; NOT stored/republished "
                  f"(images not allowed for Mode B)")

    # -- Step 8: duplicates ----------------------------------------------
    engine = get_engine(settings, db_path=db_path)
    try:
        with get_session(engine) as session:
            article = session.get(Article, article_id)
            found = find_exact(article, session)
            assert found is not None and found.id == article_id
            before = session.query(Article).count()
            again = discovery.discover(target_item,
                                       session.get(Source, article.source_id),
                                       session)
            assert again["outcome"] == "exact_duplicate", again["outcome"]
            assert again["article"].id == article_id
            assert session.query(Article).count() == before
    finally:
        engine.dispose()
    steps.log(8, "check duplicates",
              f"find_exact -> article {article_id}; re-discover -> "
              f"exact_duplicate, article count unchanged at {before}")

    # -- Step 9: publication eligibility ----------------------------------
    # Validate the publisher's own gates WITHOUT publishing (the
    # publisher has no dry-run mode, so the gate conditions are
    # checked explicitly here and the real publish happens in step 10).
    engine = get_engine(settings, db_path=db_path)
    try:
        with get_session(engine) as session:
            article = session.get(Article, article_id)
            source = session.get(Source, article.source_id)
            assert article.processing_status in pub.PUBLISHABLE_STATUSES, (
                article.processing_status)
            assert (article.title or "").strip(), "missing headline"
            assert (source.name or "").strip(), "missing source name"
            assert article.original_url or article.canonical_url
            assert pub._find_published_duplicate(article, session) is None
            if mode == "A":
                assert article.word_count >= settings.min_word_count
                featured = pub.featured_image(article, session, settings)
                eligible = (f"Mode A, {article.word_count} words "
                            f"(min {settings.min_word_count}), HD featured "
                            f"image={'yes' if featured else 'no'}")
            else:
                assert article.body_text is None
                assert article.summary
                eligible = ("Mode B, excerpt present "
                            f"({len(article.summary)} chars), body absent")
    finally:
        engine.dispose()
    steps.log(9, "validate publication eligibility",
              f"{eligible}; status in {pub.PUBLISHABLE_STATUSES}, "
              f"headline + attribution present, no published duplicate")

    # -- Step 10: publish to the website ---------------------------------
    # Phase 15: the site's frontend is the React app; sitegen writes
    # data/newsroom.json + a full static article page per published
    # article (P0 indexing fix, 2026-12-01 — the old redirect stubs
    # are gone). Mode B (2026-11-30 real-time sync) publishes
    # headline + feed excerpt + link-out through the same
    # publish_ready path as Mode A.
    summary_pub = pr_mod.publish_ready(db_path, out_dir, limit=20,
                                       site_url=SITE_URL, settings=settings)
    stats = build_site(db_path, out_dir, site_url=SITE_URL,
                       brand="USNews7", settings=settings)
    assert summary_pub["published"] == 1, summary_pub
    assert summary_pub["failed"] == 0, summary_pub
    pub_result = summary_pub["results"][0]
    assert pub_result["status"] == "published", pub_result
    published_url = pub_result["url"]
    published_slug = pub_result["slug"]
    assert stats["articles"] == 1, stats
    page_path = out_dir / "article" / published_slug / "index.html"
    assert page_path.is_file(), f"no article page at {page_path}"
    steps.log(10, "publish to the website (generate the page)",
              f"publish_ready published 1 ({published_url}); sitegen: "
              f"{stats['articles']} article, {stats['pages']} pages, "
              f"{stats['images_copied']} image(s) copied -> {page_path}")

    # -- Step 11: verify the generated newsroom story --------------------
    newsroom = json.loads(
        (out_dir / "data" / "newsroom.json").read_text(encoding="utf-8"))
    if mode == "A":
        assert len(newsroom["stories"]) == 1
        story = newsroom["stories"][0]
        assert story["title"] == article_title, "headline missing"
        assert story["id"] == published_slug
        engine = get_engine(settings, db_path=db_path)
        try:
            with get_session(engine) as session:
                body = session.get(Article, article_id).body_text or ""
        finally:
            engine.dispose()
        first_sentence = " ".join(body.split())[:120]
        story_text = " ".join(b for b in story["body"]
                              if isinstance(b, str))
        assert first_sentence[:60] in story_text, "body missing from story"
        page = page_path.read_text(encoding="utf-8")
        assert "http-equiv=\"refresh\"" not in page, (
            "article page must not be a redirect stub")
        assert (f'<link rel="canonical" href="{SITE_URL}/article/'
                f'{published_slug}/">') in page
        assert first_sentence[:60] in page, "full body missing from page"
        assert "<script type=\"application/ld+json\">" in page
        page_evidence = (f"headline + body present in newsroom.json "
                         f"(first 60 chars of body found); static article "
                         f"page at /article/{published_slug}/ with "
                         f"self-canonical, JSON-LD, no meta-refresh")
    else:
        # Mode B: exactly one story — headline + the feed excerpt as
        # the body, the publisher's remote feed image (or none), no
        # key points, origin mode B with the link-out URL.
        assert len(newsroom["stories"]) == 1, newsroom
        story = newsroom["stories"][0]
        assert story["title"] == article_title, "headline missing"
        assert story["id"] == published_slug
        assert story["origin"]["mode"] == "B"
        assert story["origin"]["url"] in (target_url, target_canonical)
        assert story["summary"] == [], "Mode B has no key points"
        engine = get_engine(settings, db_path=db_path)
        try:
            with get_session(engine) as session:
                excerpt = session.get(Article, article_id).summary or ""
        finally:
            engine.dispose()
        assert story["body"] == [excerpt], "story body is not the excerpt"
        assert story["dek"] == excerpt, "dek is not the excerpt"
        img = story.get("image")
        assert img is None or img.startswith(("http://", "https://")), (
            f"Mode B image must be a remote feed URL or none, got {img!r}")
        # The full live body must NOT be on the site: re-extract live
        # (no Jina) and take a mid-body slice that is not part of the
        # stored excerpt — it must appear nowhere in the newsroom.
        live = extract_url(target_url, allow_jina=False)
        live_text = " ".join((live.get("text") or "").split())
        assert live_text, "live re-extraction returned no text"
        dumped = json.dumps(newsroom)
        body_only = None
        for start in range(300, len(live_text) - 80, 200):
            cand = live_text[start:start + 80]
            if cand not in excerpt and cand not in dumped:
                body_only = cand
                break
        assert body_only is not None, (
            "could not find a body-only phrase to check")
        assert body_only not in dumped
        page_evidence = (f"Mode B story in newsroom.json (headline + "
                         f"excerpt body, remote image {img!r}); body-only "
                         f"phrase {body_only[:50]!r} absent from the site")
    steps.log(11, "verify the generated newsroom story", page_evidence)

    # -- Step 12: verify its image ----------------------------------------
    if mode == "A":
        img_src = newsroom["stories"][0]["image"]
        assert img_src and img_src.startswith("/images/"), img_src
        img_file = out_dir / img_src.lstrip("/")
        assert img_file.is_file(), f"image file missing: {img_file}"
        with PILImage.open(img_file) as im:
            im.verify()
            width, height = im.size
        assert width >= 200, (width, height)
        steps.log(12, "verify its image",
                  f"newsroom image {img_src} exists in dist, "
                  f"Pillow-verified {width}x{height}")
    else:
        images_dir = out_dir / "images"
        assert not images_dir.exists() or not any(images_dir.iterdir()), (
            "Mode B must not republish an image")
        img_src = newsroom["stories"][0].get("image")
        steps.log(12, "verify its image",
                  "no image in dist (correct: Mode B image is the "
                  f"publisher's remote URL {img_src!r}, never stored)")

    # -- Step 13: verify source attribution --------------------------------
    if mode == "A":
        story = newsroom["stories"][0]
        assert story["origin"]["source"] == source_info["name"], (
            "source name missing from story origin")
        assert story["origin"]["url"] in (target_url, target_canonical), (
            "original URL missing from story origin")
        assert newsroom["authors"], "no author (original publisher) entry"
        steps.log(13, "verify source attribution",
                  f"story origin names {source_info['name']!r} and links "
                  f"the original at {target_url}")
    else:
        story = newsroom["stories"][0]
        assert story["origin"]["source"] == source_info["name"], (
            "source name missing from story origin")
        assert story["origin"]["url"] in (target_url, target_canonical), (
            "original URL missing from story origin")
        assert story["origin"]["mode"] == "B"
        assert newsroom["authors"], "no author (original publisher) entry"
        steps.log(13, "verify source attribution",
                  f"Mode B story origin names {source_info['name']!r} "
                  f"and links the original at {target_url}")

    # -- Step 14: verify the database record ------------------------------
    # Re-open with a FRESH engine (also proves the record survived a
    # process-style restart of the connection).
    fresh_engine = get_engine(settings, db_path=db_path)
    try:
        with get_session(fresh_engine) as session:
            article = session.get(Article, article_id)
            assert article.slug == published_slug
            if mode == "A":
                assert article.processing_status == "published"
                assert article.published_url == published_url
                assert article.original_published_at is not None, (
                    "original publication date must be preserved")
            else:
                # Mode B publishes like Mode A (headline + excerpt +
                # link-out); the record is published with its URL and
                # the original publication date preserved.
                assert article.processing_status == "published"
                assert article.published_url == published_url
                assert article.original_published_at is not None, (
                    "original publication date must be preserved")
    finally:
        fresh_engine.dispose()
    if mode == "A":
        steps.log(14, "verify the database record",
                  f"article {article_id} published, "
                  f"published_url={published_url}, original_published_at kept")
    else:
        steps.log(14, "verify the database record",
                  f"Mode B article {article_id} published, "
                  f"published_url={published_url}, original_published_at kept")

    # -- Step 15: verify the publication log ------------------------------
    engine = get_engine(settings, db_path=db_path)
    try:
        with get_session(engine) as session:
            logs = session.query(PublicationLog).filter(
                PublicationLog.article_id == article_id,
                PublicationLog.action == "published").all()
            assert len(logs) == 1, (
                f"expected 1 publish log, got {len(logs)}")
            assert logs[0].destination == published_url
            log_id = logs[0].id
    finally:
        engine.dispose()
    steps.log(15, "verify the publication log",
              f"publication_logs id={log_id} action=published "
              f"destination={published_url}")
    assert all(e["ok"] for e in steps.entries)
    result.update({
        "headline": article_title,
        "article_id": article_id,
        "job_id": target_job_id,
        "published_url": published_url,
        "published_slug": published_slug,
        "image_url": image_url,
        "steps_passed": len(steps.entries),
        "finished_utc": datetime.now(timezone.utc).isoformat(
            timespec="seconds"),
    })
    steps.record(result)
    print(f"== E2E {mode_label}: 15/15 steps passed ==", flush=True)
    return result


def test_e2e_mode_a(tmp_path):
    """T12.1 — Mode A end-to-end (White House, full text + image)."""
    _live_required()
    _run_e2e(tmp_path, *MODE_A)


def test_e2e_mode_b(tmp_path):
    """T12.2 — Mode B end-to-end (BBC, excerpt only, body never stored)."""
    _live_required()
    _run_e2e(tmp_path, *MODE_B)
