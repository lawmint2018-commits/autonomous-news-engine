"""Phase 10 tests — Mode C summary writer + admin dashboard + manual ops.

Test IDs (T10.x) match the Phase 10 report table. All tests are
local: no network calls anywhere — the feed-test CLI is exercised
with a monkeypatched ``test_feed``; every database is a tmp file.
Workflow YAML is parsed with PyYAML (test-only dependency, see
``backend/requirements-test.txt``).
"""

import json
import re
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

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
    PublicationLog,
    Source,
    SourceCheck,
    SourcePermission,
    SystemLog,
)
from backend.app.services import source_manager as source_manager_mod
from backend.app.services.article_discovery import make_slug
from backend.app.services.content_processor import (
    GLUE_WORDS,
    PARAPHRASE_WORDS,
    has_verbatim_overlap,
    pending_mode_c_articles,
    process_pending,
    write_independent_summary,
)
from backend.app.services.fingerprints import exact_fingerprint
from backend.app.services.publishing_engine import (
    publish_article,
    unpublish_article,
)
from backend.app.services.source_manager import add_source, toggle_source
from backend.app.sitegen import dashboard as dashboard_mod
from backend.app.sitegen.build import build_site

PROJECT_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS_DIR = PROJECT_ROOT / ".github" / "workflows"
MANUAL_URL = dashboard_mod.MANUAL_DISPATCH_URL
SETTINGS = load_settings(env={
    "ANE_IMAGES_DIR": "/tmp/ane-phase10-images",
    "ANE_DIST_DIR": "/tmp/ane-phase10-dist",
})

TITLE = ("City council approves new riverside park after long debate "
         "over funding")
DESCRIPTION = ("The council voted on Tuesday to approve the riverside "
               "park plan, ending months of argument about how the "
               "project would be paid for and when building work "
               "could begin.")

# Realistic extracted source text for the riverside-park story
# (headline + "- Published" header + body, as trafilatura returns
# it): multi-paragraph, with a quoted line to drop, numbers,
# entities and a future phase. The full-article writer must turn
# this into a >= 200-word independent article with no 9-word run
# shared with it and no token outside the fact/source/glue/
# paraphrase sets.
SOURCE_TEXT = """City council approves new riverside park after long debate over funding
- Published
The council voted on Tuesday to approve the riverside park plan, ending months of argument about how the project would be paid for and when building work could begin.
Councillors backed the scheme by 34 votes to 11 after a debate lasting more than four hours in the town hall.
The park will cover 12 hectares of riverside land and include a playground, a cafe, walking paths and a wildlife area.
Building work is expected to begin in March 2027 and finish by the autumn of 2028, according to the council's timetable.
The project will cost an estimated £4.2m, with £2.8m from the council and the rest from a government regeneration grant.
"This is a great day for our town," the mayor said after the vote.
Opposition councillors warned that the council had not set aside enough money for maintenance, and said the running costs could reach £180,000 a year.
The council's parks director said the site had been derelict for more than a decade and had attracted complaints about fly-tipping and antisocial behaviour.
A public consultation held in June found that 78% of the 1,400 residents who responded supported the plan, while 12% opposed it.
The wildlife area will include a pond, reed beds and nesting boxes for kingfishers and herons, the council said.
Work on the playground will start first, followed by the cafe and the walking paths in the summer of 2027.
The council also agreed to plant 300 trees along the riverbank as part of the scheme.
Residents living near the site had raised concerns about noise and traffic during construction, and the council promised to limit working hours to weekdays between 08:00 and 18:00.
The park is the largest single investment in green space in the town for more than 30 years, the council's statement said.
A second phase, including a sports pavilion and tennis courts, will be considered after the first phase opens, subject to funding.
The parks director added that volunteers would help maintain the wildlife area, and local schools would use the pond for nature lessons.
Councillors also approved a separate plan to resurface the road beside the park, at a cost of £620,000, with work due to start in January 2027.
The mayor said the park would open in stages, with the playground and walking paths ready first and the cafe following later in the year.
Local businesses near the river welcomed the decision, saying the park would bring more visitors to the area at weekends.
The council will publish a full timetable for the work on its website next week, and residents will be able to track progress online.
"""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _migrated_db(tmp_path, name="test.db"):
    db_path = tmp_path / name
    migrate_mod.migrate(db_path)
    return db_path


def _make_source(session, slug="mode-c", publication_rules=None,
                 category="world", name=None):
    return add_source(
        session, name=name or f"Source {slug}", slug=slug,
        feed_url=f"https://example.com/{slug}.xml",
        category=category,
        permission_full_text=False, permission_images=False,
        permission_basis="terms",
        publication_rules=publication_rules)


def _make_mode_c_source(session, slug="mode-c"):
    return _make_source(session, slug=slug,
                        publication_rules={"content_mode": "C"})


def _make_article(session, source, title=TITLE, url=None,
                  summary=DESCRIPTION, content_mode="C",
                  status="extracted", published_at=None,
                  author="Test Author", keywords=("park", "funding"),
                  entities=("Riverside Park", "City Council")):
    url = url or f"https://example.com/{uuid.uuid4().hex[:8]}"
    article = Article(
        source_id=source.id, canonical_url=url, normalized_url=url,
        original_url=url, slug=make_slug(title, url), title=title,
        fingerprint=exact_fingerprint(url, title),
        public_id=uuid.uuid4().hex,
        processing_status=status, content_mode=content_mode,
        summary=summary, published_at=published_at,
        permission_full_text=False, permission_images=False,
        extraction_evidence={"summary_status": "pending"}
        if content_mode == "C" else None)
    session.add(article)
    session.flush()
    extra = {}
    if entities:
        extra["entities"] = list(entities)
    session.add(ArticleMetadata(
        article_id=article.id, author=author,
        keywords=list(keywords) if keywords else None,
        extra=extra or None))
    session.flush()
    return article


def _tokens(text):
    return re.findall(r"[a-z0-9]+", (text or "").lower())


def _ngrams(tokens, n=9):
    return {tuple(tokens[i:i + n]) for i in range(len(tokens) - n + 1)}


def _fact_token_set(article, source, source_text=None):
    """Tokens the summary may legitimately contain (test-side,
    computed independently of the writer's own helper): the stored
    facts plus, when the writer was given the extracted text, every
    token of that text (names, numbers and dates can only come from
    the source text)."""
    tokens = set()
    tokens.update(_tokens(article.title))
    tokens.update(_tokens(article.summary))
    tokens.update(_tokens(source.name))
    tokens.update(_tokens(source.category))
    tokens.update(_tokens("Test Author"))
    tokens.update(_tokens("park funding"))
    tokens.update(_tokens("Riverside Park City Council"))
    tokens.update({"29", "november", "2026"})
    tokens.update(_tokens(source_text))
    return tokens


def _rich_article(db_path, tmp_path):
    """A Mode C article with full stored facts, committed. Returns
    (article_id, source_id)."""
    engine = get_engine(SETTINGS, db_path=db_path)
    with get_session(engine) as session:
        source = _make_mode_c_source(session)
        article = _make_article(
            session, source,
            published_at=datetime(2026, 11, 29, 10, 0, 0))
        ids = (article.id, source.id)
    engine.dispose()
    return ids


# ---------------------------------------------------------------------------
# T10.1 — full-article writer: no 9-word verbatim overlap, 200–600 words, ready
# ---------------------------------------------------------------------------

def test_t10_1_summary_no_verbatim_overlap(tmp_path):
    db_path = _migrated_db(tmp_path)
    article_id, _ = _rich_article(db_path, tmp_path)
    engine = get_engine(SETTINGS, db_path=db_path)
    with get_session(engine) as session:
        article = session.get(Article, article_id)
        result = write_independent_summary(article, session,
                                           source_text=SOURCE_TEXT)
        assert result["status"] == "ready"
        assert 200 <= result["words"] <= 600
        metadata = session.query(ArticleMetadata).filter(
            ArticleMetadata.article_id == article_id).first()
        summary = metadata.extra["independent_summary"]
        assert 200 <= len(summary.split()) <= 600
        # Independent 9-gram check (recomputed here, not via the
        # writer's own function): no 9-word run is shared with the
        # FULL source text, nor with the feed description.
        assert not (_ngrams(_tokens(summary))
                    & _ngrams(_tokens(SOURCE_TEXT)))
        assert not (_ngrams(_tokens(summary))
                    & _ngrams(_tokens(DESCRIPTION)))
        assert not has_verbatim_overlap(summary, SOURCE_TEXT)
        assert not has_verbatim_overlap(summary, DESCRIPTION)
        assert metadata.extra["summary_status"] == "ready"
        assert article.extraction_evidence["summary_status"] == "ready"
    engine.dispose()


# ---------------------------------------------------------------------------
# T10.2 — no invented facts: only fact/source tokens + glue + paraphrase
# ---------------------------------------------------------------------------

def test_t10_2_summary_contains_only_fact_tokens_plus_glue(tmp_path):
    db_path = _migrated_db(tmp_path)
    article_id, source_id = _rich_article(db_path, tmp_path)
    engine = get_engine(SETTINGS, db_path=db_path)
    with get_session(engine) as session:
        article = session.get(Article, article_id)
        source = session.get(Source, source_id)
        allowed = (_fact_token_set(article, source, SOURCE_TEXT)
                   | set(GLUE_WORDS) | set(PARAPHRASE_WORDS))
        result = write_independent_summary(article, session,
                                           source_text=SOURCE_TEXT)
        assert result["status"] == "ready"
        metadata = session.query(ArticleMetadata).filter(
            ArticleMetadata.article_id == article_id).first()
        summary = metadata.extra["independent_summary"]
        invented = [t for t in _tokens(summary) if t not in allowed]
        assert invented == [], f"invented tokens: {invented}"
        # No quotations and no invented statistics in the text.
        assert '"' not in summary and "“" not in summary
    engine.dispose()


# ---------------------------------------------------------------------------
# T10.3 — thin facts refused, article stays in review
# ---------------------------------------------------------------------------

def test_t10_3_thin_facts_refused_insufficient(tmp_path):
    db_path = _migrated_db(tmp_path)
    engine = get_engine(SETTINGS, db_path=db_path)
    with get_session(engine) as session:
        source = _make_source(session, slug="thin", category=None,
                              name="Tiny Source")
        article = _make_article(
            session, source, title="Park opens", summary=None,
            author=None, keywords=(), entities=(),
            published_at=None)
        result = write_independent_summary(article, session)
        assert result["status"] == "insufficient_facts"
        assert "reason" in result
        metadata = session.query(ArticleMetadata).filter(
            ArticleMetadata.article_id == article.id).first()
        assert "independent_summary" not in (metadata.extra or {})
        assert article.processing_status == "extracted"
        versions = session.query(ArticleVersion).filter(
            ArticleVersion.article_id == article.id).count()
        assert versions == 0
        # A source text too thin to support 200 honest words is
        # refused the same way — never padded, never invented.
        thin_text = ("The council approved the park plan on Tuesday. "
                     "The mayor welcomed the decision.")
        thin = _make_article(
            session, source, title="Park plan approved today",
            summary="The council approved the park plan.",
            url="https://example.com/thin-text",
            published_at=datetime(2026, 11, 29, 10, 0, 0))
        result = write_independent_summary(thin, session,
                                           source_text=thin_text)
        assert result["status"] == "insufficient_facts"
        assert session.query(ArticleVersion).filter(
            ArticleVersion.article_id == thin.id).count() == 0
    engine.dispose()


# ---------------------------------------------------------------------------
# T10.4 — success stores summary + ready + version row; publisher refuses
# (owner decision 2026-11-30: summaries are dropped, never published)
# ---------------------------------------------------------------------------

def test_t10_4_success_stores_summary_and_version_but_does_not_publish(tmp_path):
    db_path = _migrated_db(tmp_path)
    article_id, source_id = _rich_article(db_path, tmp_path)
    engine = get_engine(SETTINGS, db_path=db_path)
    with get_session(engine) as session:
        article = session.get(Article, article_id)
        source = session.get(Source, source_id)
        result = write_independent_summary(article, session,
                                           source_text=SOURCE_TEXT)
        assert result == {"status": "ready", "words": result["words"],
                          "article_id": article_id}
        versions = session.query(ArticleVersion).filter(
            ArticleVersion.article_id == article_id).all()
        assert len(versions) == 1
        assert versions[0].version_number == 1
        assert versions[0].extractor == "independent_summary"
        assert versions[0].word_count == result["words"]
        assert versions[0].body_text.startswith("On 29 November 2026")
        # The publish gate needs a stored HD featured image: link
        # one (DB-only fixture — the gate checks the stored record,
        # not the file).
        image = Image(url="https://example.com/img.jpg", width=1200,
                      height=675, permission_status="public_domain",
                      local_path="storage/images/t10-hero.jpg",
                      source_id=source.id)
        session.add(image)
        session.flush()
        session.add(ArticleImage(article_id=article.id,
                                 image_id=image.id, role="hero",
                                 position=0))
        session.flush()
        # The publisher refuses every Mode C article since the owner
        # decision of 2026-11-30 (summaries dropped, never published):
        # the writer still works, the summary is stored, but the
        # article stays in review. (The fixture date is moved to
        # 2026-12-01 here so the newest-only gate does not refuse
        # it as too_old first — the refusal under test is the
        # Mode C one.)
        article.published_at = datetime(2026, 12, 1, 10, 0, 0)
        session.flush()
        published = publish_article(article, source, session)
        assert published["status"] == "refused", published
        assert published["reason"] == "mode_c_summary_not_publishable"
        assert article.processing_status == "extracted"
    engine.dispose()


# ---------------------------------------------------------------------------
# T10.5 — verbatim overlap is refused, never shipped
# ---------------------------------------------------------------------------

def test_t10_5_verbatim_overlap_refused_and_recorded(tmp_path):
    # The 9-gram guard itself: a sentence sharing a 9-word run with
    # the source is verbatim, a reworded one is not.
    assert has_verbatim_overlap(
        "The council voted on Tuesday to approve the riverside park plan",
        DESCRIPTION)
    assert not has_verbatim_overlap(
        "The council backed the riverside scheme after months of debate",
        DESCRIPTION)
    # An article whose description repeats the headline verbatim
    # cannot be rewritten into 200 honest original words: the
    # headline itself shares a 9-word run with the description, so
    # the writer refuses with insufficient_facts (nothing stored,
    # article stays in review) rather than shipping a verbatim
    # article. The summary_rejected status is the safety net for
    # the same failure caught later — see T10.18.
    db_path = _migrated_db(tmp_path)
    engine = get_engine(SETTINGS, db_path=db_path)
    with get_session(engine) as session:
        source = _make_mode_c_source(session, slug="overlap")
        article = _make_article(
            session, source,
            summary=TITLE + " and the mayor welcomed the decision today.",
            published_at=datetime(2026, 11, 29, 10, 0, 0))
        result = write_independent_summary(article, session)
        assert result["status"] == "insufficient_facts"
        assert "reason" in result
        metadata = session.query(ArticleMetadata).filter(
            ArticleMetadata.article_id == article.id).first()
        assert "independent_summary" not in (metadata.extra or {})
        assert metadata.extra["summary_status"] == "pending"
        assert article.extraction_evidence["summary_status"] == "pending"
        versions = session.query(ArticleVersion).filter(
            ArticleVersion.article_id == article.id).count()
        assert versions == 0
    engine.dispose()


# ---------------------------------------------------------------------------
# T10.6 — CLI: --article-id and --pending (pending only, bounded)
# ---------------------------------------------------------------------------

def test_t10_6_cli_article_id_and_pending(tmp_path):
    db_path = _migrated_db(tmp_path)
    engine = get_engine(SETTINGS, db_path=db_path)
    with get_session(engine) as session:
        source = _make_mode_c_source(session)
        pending_ids = [
            _make_article(session, source,
                          title=TITLE + f" number {i}",
                          url=f"https://example.com/pending-{i}",
                          published_at=datetime(2026, 11, 29, 10, 0, 0)).id
            for i in range(2)]
        # The already-ready article was written in-process WITH the
        # source text (the CLI never sees extracted text, so a
        # text-less pending article can only be refused).
        ready = _make_article(
            session, source, title=TITLE + " already done",
            url="https://example.com/already-done",
            published_at=datetime(2026, 11, 29, 10, 0, 0))
        write_independent_summary(ready, session,
                                  source_text=SOURCE_TEXT)
        ready_versions = session.query(ArticleVersion).filter(
            ArticleVersion.article_id == ready.id).count()
        assert ready_versions == 1
        mode_b = _make_article(
            session, source, title="Commercial story here today",
            url="https://example.com/mode-b", content_mode="B",
            summary="A commercial story.", status="discovered")
    engine.dispose()

    # --article-id on the already-ready article returns ready
    # (already=True) and exits 0 — it is returned, not rewritten.
    proc = subprocess.run(
        [sys.executable, "-m",
         "backend.app.services.content_processor",
         "--article-id", str(ready.id), "--db", str(db_path)],
        cwd=PROJECT_ROOT, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["status"] == "ready"
    assert json.loads(proc.stdout)["already"] is True

    # --pending --limit 1 processes exactly one of the remaining
    # pending articles — and, without the extracted text (never
    # stored for Mode C), honestly refuses it with
    # insufficient_facts instead of inventing a summary. The
    # already-ready and Mode B rows are untouched.
    proc = subprocess.run(
        [sys.executable, "-m",
         "backend.app.services.content_processor",
         "--pending", "--limit", "1", "--db", str(db_path)],
        cwd=PROJECT_ROOT, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    summary = json.loads(proc.stdout)
    assert summary["processed"] == 1
    assert summary["ready"] == 0
    assert summary["insufficient_facts"] == 1
    engine = get_engine(SETTINGS, db_path=db_path)
    with get_session(engine) as session:
        assert session.query(ArticleVersion).filter(
            ArticleVersion.article_id == ready.id).count() == 1
        assert session.query(ArticleVersion).filter(
            ArticleVersion.article_id == mode_b.id).count() == 0
        # Both pending articles are still pending: a text-less
        # refusal leaves them in review for re-extraction, it does
        # not mark them done.
        remaining = pending_mode_c_articles(session, limit=10)
        assert sorted(a.id for a in remaining) == sorted(pending_ids)
    engine.dispose()


# ---------------------------------------------------------------------------
# Dashboard fixtures
# ---------------------------------------------------------------------------

def _dashboard_db(tmp_path):
    """Seeded DB: 2 sources (1 healthy, 1 failed), articles in
    several statuses, jobs, checks, images, logs. Returns db_path."""
    db_path = _migrated_db(tmp_path)
    engine = get_engine(SETTINGS, db_path=db_path)
    with get_session(engine) as session:
        healthy = _make_source(session, slug="healthy", name="Healthy News")
        failing = _make_source(session, slug="failing", name="Failing News")
        session.add(SourceCheck(
            source_id=healthy.id, status="ok", http_status=200,
            items_found=5, new_items=2, duration_ms=1200,
            checked_at=datetime(2026, 11, 29, 10, 45, 0)))
        session.add(SourceCheck(
            source_id=failing.id, status="error", http_status=500,
            items_found=0, new_items=0, duration_ms=300,
            error="HTTP 500", checked_at=datetime(2026, 11, 29, 10, 44, 0)))
        healthy.last_checked_at = datetime(2026, 11, 29, 10, 45, 0)
        healthy.last_success_at = datetime(2026, 11, 29, 10, 45, 0)
        failing.last_checked_at = datetime(2026, 11, 29, 10, 44, 0)
        failing.last_error = "HTTP 500"
        # The published article is Mode A with a full body and a
        # stored HD image (the deploy-time gate refuses a published
        # article without either). A Mode B excerpt-only row can
        # never be published any more — see publish_gate — so the
        # fixture keeps the one published article gate-compliant.
        published = _make_article(
            session, healthy, title="Published story about the city budget",
            url="https://example.com/published",
            content_mode="A", status="published",
            summary="Budget story.", author=None, keywords=(),
            entities=(), published_at=datetime(2026, 11, 29, 9, 0, 0))
        published.published_url = "https://usnews7.com/article/published-story-about-the-city-budget/"
        published.published_at = datetime(2026, 11, 29, 11, 0, 0)
        published.body_text = ("word " * 250).strip()
        published.word_count = 250
        _make_article(session, healthy, title="Discovered story waiting here",
                      url="https://example.com/discovered",
                      content_mode="B", status="discovered",
                      summary="Waiting story.", author=None, keywords=(),
                      entities=())
        mode_c = _make_article(
            session, healthy, title=TITLE,
            url="https://example.com/mode-c-one",
            published_at=datetime(2026, 11, 29, 10, 0, 0))
        # The writer needs the extracted text (never stored for
        # Mode C) — without it the article stays pending and the
        # inspect page shows no summary.
        write_independent_summary(mode_c, session,
                                  source_text=SOURCE_TEXT)
        image = Image(url="https://example.com/img.jpg", width=1200,
                      height=675, permission_status="public_domain",
                      local_path="storage/images/abcd1234.jpg",
                      source_id=healthy.id)
        session.add(image)
        session.flush()
        session.add(ArticleImage(article_id=published.id,
                                 image_id=image.id, role="hero",
                                 position=0))
        session.add(ProcessingJob(
            job_type="extract", priority="normal", status="failed",
            attempts=3, max_attempts=3,
            payload={"article_id": published.id,
                     "source_id": healthy.id},
            last_error="boom"))
        session.flush()
        job = session.query(ProcessingJob).first()
        session.add(ProcessingAttempt(
            job_id=job.id, attempt_number=1, status="failed",
            error="boom"))
        session.add(SystemLog(
            level="INFO", component="feed_monitor",
            message="cycle: 2 sources checked, 2 ok",
            context={"sources_checked": 2}))
        session.add(PublicationLog(
            article_id=published.id, action="published",
            destination=published.published_url, detail="mode A"))
        ids = {"published": published.id, "mode_c": mode_c.id,
               "healthy": healthy.id, "failing": failing.id}
    engine.dispose()
    return db_path, ids


# ---------------------------------------------------------------------------
# T10.7 — dashboard figures equal direct DB queries
# ---------------------------------------------------------------------------

def test_t10_7_dashboard_figures_match_direct_queries(tmp_path):
    db_path, ids = _dashboard_db(tmp_path)
    engine = get_engine(SETTINGS, db_path=db_path)
    with get_session(engine) as session:
        stats = dashboard_mod.collect_stats(session, db_path)
        # Independent recomputation (direct queries, not the stats
        # function's own code path).
        assert stats["sources"]["total"] == session.query(Source).count()
        assert stats["sources"]["active"] == session.query(Source).filter(
            Source.is_active.is_(True)).count()
        assert stats["sources"]["inactive"] == 0
        assert stats["sources"]["healthy"] == 1
        assert stats["sources"]["failed"] == 1
        assert stats["sources"]["never_checked"] == 0
        assert stats["articles"]["total"] == session.query(Article).count()
        assert stats["articles"]["published_total"] == session.query(
            Article).filter(
            Article.processing_status == "published").count()
        assert stats["articles"]["awaiting_processing"] == session.query(
            Article).filter(
            Article.processing_status == "discovered").count()
        assert stats["articles"]["discovered_today"] == session.query(
            Article).filter(
            Article.discovered_at >= datetime.combine(
                _utcnow().date(), datetime.min.time())).count()
        assert stats["jobs"]["failed"] == session.query(
            ProcessingJob).filter(ProcessingJob.status == "failed").count()
        assert stats["checks"]["total"] == session.query(
            SourceCheck).count()
        assert stats["checks"]["new_items"] == sum(
            c.new_items for c in session.query(SourceCheck).all())
        assert stats["images"]["stored"] == session.query(Image).filter(
            Image.local_path.is_not(None)).count()
        assert stats["images"]["total"] == session.query(Image).count()
        assert stats["last_collection_time"] == session.query(
            Source).order_by(Source.last_success_at.desc()).first(
            ).last_success_at
        assert stats["deploy"] is None  # no last_deploy.json on tmp DB
        # Next collection is the next 15-minute boundary after now.
        nxt = stats["next_collection_time"]
        assert nxt.minute % 15 == 0 and nxt.second == 0
        assert nxt > stats["generated_at"]
    engine.dispose()
    out_dir = tmp_path / "dist"
    stats = dashboard_mod.build_admin(db_path, out_dir)
    html = (out_dir / "admin" / "index.html").read_text(encoding="utf-8")
    assert ">2<" in html or "2</strong>" in html  # total sources
    assert "Failing News" in html
    assert "Healthy News" in html
    assert "Never deployed" in html


# ---------------------------------------------------------------------------
# T10.8 — every action button links to the real manual.yml dispatch URL
# ---------------------------------------------------------------------------

def test_t10_8_action_buttons_link_to_real_dispatch(tmp_path):
    db_path, ids = _dashboard_db(tmp_path)
    out_dir = tmp_path / "dist"
    dashboard_mod.build_admin(db_path, out_dir)
    pages = [out_dir / "admin" / "index.html",
             out_dir / "admin" / "articles.html",
             out_dir / "admin" / "monitoring.html"]
    # Every per-article admin page too.
    pages += sorted((out_dir / "admin" / "article").glob("*.html"))
    assert pages, "no dashboard pages built"
    for page in pages:
        html = page.read_text(encoding="utf-8")
        # No fake controls: no <button>, no onclick, no form that
        # pretends to act.
        assert "<button" not in html.lower()
        assert "onclick" not in html.lower()
        assert "<form" not in html.lower()
    index = (out_dir / "admin" / "index.html").read_text(encoding="utf-8")
    assert MANUAL_URL in index
    assert index.count(MANUAL_URL) >= 4  # 4 overview actions
    assert "opens Actions dispatch" in index
    # Every href that mentions an operation goes to the dispatch URL.
    for href in re.findall(r'href="([^"]+)"', index):
        if "toggle_source" in href or "test_feed" in href:
            assert href == MANUAL_URL
    article_page = next(
        p for p in (out_dir / "admin" / "article").glob("*.html")
        if "Published story about the city budget"
        in p.read_text(encoding="utf-8"))
    assert MANUAL_URL in article_page.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# T10.9 — empty DB: honest empty states, no crash, no fake numbers
# ---------------------------------------------------------------------------

def test_t10_9_empty_db_honest_empty_states(tmp_path):
    db_path = _migrated_db(tmp_path)
    out_dir = tmp_path / "dist"
    stats = dashboard_mod.build_admin(db_path, out_dir)
    assert stats["sources"]["total"] == 0
    assert stats["articles"]["total"] == 0
    assert stats["jobs"]["total"] == 0
    assert stats["checks"]["total"] == 0
    assert stats["deploy"] is None
    index = (out_dir / "admin" / "index.html").read_text(encoding="utf-8")
    assert "No sources registered yet" in index
    assert "Never deployed" in index
    assert "No feed requests recorded yet" in index
    articles = (out_dir / "admin" / "articles.html").read_text(
        encoding="utf-8")
    assert "No discovered articles" in articles
    monitoring = (out_dir / "admin" / "monitoring.html").read_text(
        encoding="utf-8")
    assert "No collection executions recorded yet" in monitoring
    assert "No system-log entries recorded yet" in monitoring


# ---------------------------------------------------------------------------
# T10.10 — monitoring screen shows checks + logs + job counts
# ---------------------------------------------------------------------------

def test_t10_10_monitoring_screen(tmp_path):
    db_path, ids = _dashboard_db(tmp_path)
    out_dir = tmp_path / "dist"
    dashboard_mod.build_admin(db_path, out_dir)
    html = (out_dir / "admin" / "monitoring.html").read_text(
        encoding="utf-8")
    assert "Healthy News" in html and "Failing News" in html
    assert "HTTP 500" in html
    assert "cycle: 2 sources checked, 2 ok" in html
    assert "failed: 1" in html
    assert "new articles:" in html


# ---------------------------------------------------------------------------
# T10.11 — article inspect page: text, images, permissions, jobs, versions
# ---------------------------------------------------------------------------

def test_t10_11_article_inspect_page(tmp_path):
    db_path, ids = _dashboard_db(tmp_path)
    out_dir = tmp_path / "dist"
    dashboard_mod.build_admin(db_path, out_dir)
    detail_files = sorted((out_dir / "admin" / "article").glob("*.html"))
    assert len(detail_files) == 3  # published + discovered + Mode C
    published_page = None
    for path in detail_files:
        html = path.read_text(encoding="utf-8")
        if "Published story about the city budget" in html:
            published_page = html
    assert published_page is not None
    assert "storage/images/abcd1234.jpg" in published_page
    assert "1200 × 675" in published_page
    assert "full_text" in published_page  # permission records
    assert "boom" in published_page  # job attempt error
    assert "published" in published_page  # publication log
    assert "Unpublish article — opens Actions dispatch" in published_page
    # The Mode C page shows its independent summary.
    mode_c_page = "".join(
        p.read_text(encoding="utf-8") for p in detail_files
        if "City council approves" in p.read_text(encoding="utf-8"))
    assert "Independent summary" in mode_c_page
    assert "On 29 November 2026" in mode_c_page


# ---------------------------------------------------------------------------
# T10.12 — manual.yml new operations parse + dispatch to real code paths
# ---------------------------------------------------------------------------

def test_t10_12_manual_yml_new_operations_and_clis(tmp_path, monkeypatch):
    doc, path = yaml.safe_load(
        (WORKFLOWS_DIR / "manual.yml").read_text(encoding="utf-8")), \
        WORKFLOWS_DIR / "manual.yml"
    on = doc.get(True, doc.get("on"))
    inputs = on["workflow_dispatch"]["inputs"]
    assert set(inputs["operation"]["options"]) >= {
        "fetch_now", "retry_failed_jobs", "requeue_review",
        "rebuild_site", "toggle_source", "test_feed",
        "unpublish_article"}
    assert "source_id" in inputs and "article_id" in inputs
    text = path.read_text(encoding="utf-8")
    assert "source_manager --toggle-source" in text or \
        "--toggle-source ${{ inputs.source_id }}" in text
    assert "--test-feed ${{ inputs.source_id }}" in text
    assert "--unpublish ${{ inputs.article_id }}" in text
    assert "last_feed_test.json" in text

    # The underlying CLIs (real code paths, no network).
    db_path = _migrated_db(tmp_path)
    engine = get_engine(SETTINGS, db_path=db_path)
    with get_session(engine) as session:
        source = _make_source(session, slug="toggle-me")
        source_id = source.id
    engine.dispose()
    proc = subprocess.run(
        [sys.executable, "-m", "backend.app.services.source_manager",
         "--toggle-source", str(source_id), "--db", str(db_path)],
        cwd=PROJECT_ROOT, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["is_active"] is False
    proc = subprocess.run(
        [sys.executable, "-m", "backend.app.services.source_manager",
         "--toggle-source", str(source_id), "--db", str(db_path)],
        cwd=PROJECT_ROOT, capture_output=True, text=True)
    assert json.loads(proc.stdout)["is_active"] is True

    # test_feed CLI with the fetch stubbed in-process (no network):
    # the result JSON is written to <db-parent>/last_feed_test.json.
    # (A subprocess call is deliberately NOT used here: the stub
    # lives in this process, and the real fetch would hit the
    # network, which unit tests never do.)
    monkeypatch.setattr(
        source_manager_mod, "test_feed",
        lambda feed_url, settings=None: {
            "feed_url": feed_url, "ok": True, "http_status": 200,
            "items": [{"title": "Stub item"}], "item_count": 1,
            "feed_title": "Stub", "feed_format": "rss",
            "warnings": [], "error": None, "duration_ms": 5})
    result = source_manager_mod.main(
        ["--test-feed", str(source_id), "--db", str(db_path)])
    assert result == 0
    written = json.loads(
        (tmp_path / "last_feed_test.json").read_text(encoding="utf-8"))
    assert written["ok"] is True and written["item_count"] == 1
    assert written["source_id"] == source_id


# ---------------------------------------------------------------------------
# T10.13 — unpublish_article: published -> extracted, log row, site regen
# ---------------------------------------------------------------------------

def test_t10_13_unpublish_article(tmp_path):
    db_path, ids = _dashboard_db(tmp_path)
    engine = get_engine(SETTINGS, db_path=db_path)
    with get_session(engine) as session:
        article = session.get(Article, ids["published"])
        result = unpublish_article(article, session)
        assert result["status"] == "unpublished"
        assert article.processing_status == "extracted"
        assert article.published_url is None
        logs = session.query(PublicationLog).filter(
            PublicationLog.article_id == ids["published"],
            PublicationLog.action == "unpublished").count()
        assert logs == 1
        # Refusal for a non-published article.
        discovered = session.query(Article).filter(
            Article.processing_status == "discovered").first()
        refused = unpublish_article(discovered, session)
        assert refused["status"] == "refused"
        assert refused["reason"] == "wrong_status"
    engine.dispose()
    # CLI: unpublish + regenerate the site (page leaves dist/).
    proc = subprocess.run(
        [sys.executable, "-m",
         "backend.app.services.publishing_engine",
         "--unpublish", str(ids["published"]), "--db", str(db_path),
         "--out", str(tmp_path / "dist")],
        cwd=PROJECT_ROOT, capture_output=True, text=True)
    # Already unpublished above, so the CLI refuses (exit 1) — the
    # refusal path is the behaviour under test here.
    assert proc.returncode == 1, proc.stderr
    assert json.loads(proc.stdout)["status"] == "refused"


# ---------------------------------------------------------------------------
# T10.14 — sitegen --with-admin regenerates the dashboard with the build
# ---------------------------------------------------------------------------

def test_t10_14_sitegen_with_admin_flag(tmp_path):
    db_path, ids = _dashboard_db(tmp_path)
    # The dashboard DB's published article is already gate-compliant
    # (Mode A, 250-word body, HD image record) — but its image path
    # is dangling, and the deploy-time gate refuses to build a page
    # whose image file cannot be copied into dist/. Point it at a
    # real HD image file in this test's copy only.
    from PIL import Image as PILImage
    image_file = tmp_path / "dash-hero.jpg"
    PILImage.new("RGB", (1200, 675), (200, 30, 30)).save(
        image_file, format="JPEG")
    engine = get_engine(SETTINGS, db_path=db_path)
    with get_session(engine) as session:
        image = session.query(Image).filter(
            Image.local_path == "storage/images/abcd1234.jpg").one()
        image.local_path = str(image_file)
        session.flush()
    engine.dispose()
    out_dir = tmp_path / "dist"
    stats = build_site(db_path, out_dir, with_admin=False)
    assert stats["admin_pages"] == 0
    assert not (out_dir / "admin").exists()
    stats = build_site(db_path, out_dir, with_admin=True)
    assert stats["admin_pages"] >= 3
    assert (out_dir / "admin" / "index.html").is_file()
    assert (out_dir / "admin" / "monitoring.html").is_file()
    proc = subprocess.run(
        [sys.executable, "-m", "backend.app.sitegen.build",
         "--db", str(db_path), "--out", str(out_dir), "--with-admin"],
        cwd=PROJECT_ROOT, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["admin_pages"] >= 3


# ---------------------------------------------------------------------------
# T10.15 — summary writer is idempotent (no duplicate version rows)
# ---------------------------------------------------------------------------

def test_t10_15_summary_writer_idempotent(tmp_path):
    db_path = _migrated_db(tmp_path)
    article_id, _ = _rich_article(db_path, tmp_path)
    engine = get_engine(SETTINGS, db_path=db_path)
    with get_session(engine) as session:
        article = session.get(Article, article_id)
        first = write_independent_summary(article, session,
                                          source_text=SOURCE_TEXT)
        second = write_independent_summary(article, session,
                                           source_text=SOURCE_TEXT)
        assert first["status"] == "ready"
        assert second["status"] == "ready"
        assert second.get("already") is True
        assert second["words"] == first["words"]
        assert session.query(ArticleVersion).filter(
            ArticleVersion.article_id == article_id).count() == 1
    engine.dispose()


# ---------------------------------------------------------------------------
# T10.16 — full-article writer: sections, length cap, no invented facts
# ---------------------------------------------------------------------------

def test_t10_16_full_article_writer_sections_and_cap(tmp_path):
    db_path = _migrated_db(tmp_path)
    article_id, source_id = _rich_article(db_path, tmp_path)
    engine = get_engine(SETTINGS, db_path=db_path)
    with get_session(engine) as session:
        article = session.get(Article, article_id)
        source = session.get(Source, source_id)
        result = write_independent_summary(article, session,
                                           source_text=SOURCE_TEXT)
        assert result["status"] == "ready"
        assert 200 <= result["words"] <= 600
        metadata = session.query(ArticleMetadata).filter(
            ArticleMetadata.article_id == article_id).first()
        text = metadata.extra["independent_summary"]
        # Structure: lead (date + source + headline) + sectioned
        # body + closing attribution line.
        assert text.startswith("On 29 November 2026")
        assert "Source mode-c reported the following development." in text
        assert "What happened." in text
        assert "What happens next." in text
        assert text.rstrip().endswith(
            "The full account remains with Source mode-c, the original "
            "publisher of the story.")
        # The quoted line is never paraphrased into the article.
        assert "great day for our town" not in text.lower()
        # Key facts from the source survive: the vote, the
        # consultation result, the tree planting. (Two sentences
        # with £-prefixed figures are dropped: no insertion point
        # can break their 9-word runs — a known recall limit, not
        # an invention; the article still clears 200 words.)
        assert "34" in text and "11" in text
        assert "78%" in text
        assert "300" in text
        # No sentence is a copy of a source sentence, and no
        # sentence ends on a dangling conjunction.
        for sentence in re.split(r"(?<=[.!?])\s+", text):
            sentence = sentence.strip()
            if not sentence:
                continue
            assert not sentence.lower().rstrip(".").endswith(
                (" and", " but", " or"))
            assert not has_verbatim_overlap(sentence, SOURCE_TEXT), \
                f"verbatim sentence: {sentence}"
    engine.dispose()


# ---------------------------------------------------------------------------
# T10.17 — refusal on thin source text (never padded, never invented)
# ---------------------------------------------------------------------------

def test_t10_17_refusal_on_thin_source_text(tmp_path):
    db_path = _migrated_db(tmp_path)
    engine = get_engine(SETTINGS, db_path=db_path)
    with get_session(engine) as session:
        source = _make_mode_c_source(session, slug="thin-text")
        # Long but content-free: a headline repeated with filler
        # sentences that carry no facts cannot reach 200 words.
        filler = ("The council met on Tuesday. " * 30).strip()
        article = _make_article(
            session, source, title="Council meets on Tuesday",
            summary="The council met on Tuesday.",
            url="https://example.com/thin-filler",
            published_at=datetime(2026, 11, 29, 10, 0, 0))
        result = write_independent_summary(article, session,
                                           source_text=filler)
        assert result["status"] == "insufficient_facts"
        assert "200" in result["reason"]
        metadata = session.query(ArticleMetadata).filter(
            ArticleMetadata.article_id == article.id).first()
        assert "independent_summary" not in (metadata.extra or {})
        assert article.processing_status == "extracted"
    engine.dispose()


# ---------------------------------------------------------------------------
# T10.18 — n-gram guard against the FULL source text (unit) + the
# summary_rejected safety net
# ---------------------------------------------------------------------------

def test_t10_18_ngram_guard_against_full_source_text(tmp_path, monkeypatch):
    # The guard is punctuation- and case-insensitive and spans
    # sentence boundaries: a 9-word run is verbatim even across a
    # full stop.
    assert has_verbatim_overlap(
        "one two three four five six seven eight nine",
        "One, TWO; three: four five six seven eight nine!")
    assert not has_verbatim_overlap(
        "one two three four five six seven eight",
        "one two three four five six seven eight nine ten")
    assert not has_verbatim_overlap("short", SOURCE_TEXT)
    assert not has_verbatim_overlap("anything at all", None)
    # The safety net: if the builder ever returns text that shares
    # a 9-word run with the source, write_independent_summary
    # refuses with summary_rejected and stores nothing (this path
    # is unreachable through the public API — the builder checks
    # first — so it is exercised by stubbing the builder).
    import backend.app.services.content_processor as cp_mod
    db_path = _migrated_db(tmp_path)
    article_id, _ = _rich_article(db_path, tmp_path)
    engine = get_engine(SETTINGS, db_path=db_path)
    with get_session(engine) as session:
        article = session.get(Article, article_id)
        verbatim = ("The council voted on Tuesday to approve the "
                    "riverside park plan, ending months of argument "
                    "about how the project would be paid for and when "
                    "building work could begin. " * 8).strip()
        assert len(verbatim.split()) >= 200
        monkeypatch.setattr(cp_mod, "_build_article",
                            lambda *a, **k: verbatim)
        result = write_independent_summary(article, session,
                                           source_text=SOURCE_TEXT)
        assert result["status"] == "summary_rejected"
        assert "verbatim" in result["reason"]
        metadata = session.query(ArticleMetadata).filter(
            ArticleMetadata.article_id == article_id).first()
        assert "independent_summary" not in (metadata.extra or {})
        assert metadata.extra["summary_status"] == "rejected"
        assert session.query(ArticleVersion).filter(
            ArticleVersion.article_id == article_id).count() == 0
    engine.dispose()
