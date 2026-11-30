"""Phase 16 tests (2026-11-30): the classifier, the publish pipeline
fixes, and the summaries retirement.

* T16.1–T16.3 — the classifier: metadata first, then deterministic
  content signals, World fallback, war/conflict topics only when both
  sides are named.
* T16.4 — publish_ready candidate selection skips what can never
  publish (Mode B, Mode C, short Mode A) instead of spending the
  run's limit on refusals.
* T16.5 — the per-source discovery cap spreads one run's budget
  across sources.
* T16.6 — the publish gate refuses Mode C outright (owner decision
  2026-11-30: summaries dropped).
* T16.7 — retire_summaries: gated until the verbatim pool is
  verified publishing, then retires every published summary with
  its record intact.
* T16.8 — dedup at publish: a second article with the same
  normalised URL as a published one is refused.
"""

from __future__ import annotations

import uuid
from pathlib import Path

from PIL import Image as PILImage

from backend.app import migrate as migrate_mod
from backend.app.config import load_settings
from backend.app.database import get_engine, get_session
from backend.app.models import (
    Article, ArticleImage, ArticleMetadata, Image, PublicationLog, Source)
from backend.app.services.article_discovery import discover, make_slug
from backend.app.services.classifier import classify
from backend.app.services.fingerprints import exact_fingerprint
from backend.app.services.publishing_engine import (
    publish_article, publish_gate, retire_summaries)
from backend.app.services.source_manager import add_source
from backend.app.workers import publish_ready as pr_mod

SETTINGS = load_settings(env={})
SITE_URL = "https://usnews7.com"
PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _migrated_db(tmp_path, name="test.db"):
    db_path = tmp_path / name
    migrate_mod.migrate(db_path)
    return db_path


def _session(db_path):
    return get_session(get_engine(SETTINGS, db_path=db_path))


def _make_source(session, slug, full_text=False, images=False,
                 category="world"):
    return add_source(
        session, name=f"Source {slug}", slug=slug,
        feed_url=f"https://example.com/{slug}.xml",
        permission_full_text=full_text, permission_images=images,
        permission_basis="public_domain", category=category)


def _words(n):
    return ("word " * n).strip()


def _make_article(session, source, title, url, *, content_mode="B",
                  status="extracted", body=None, summary=None):
    article = Article(
        source_id=source.id, canonical_url=url, normalized_url=url,
        original_url=url, slug=make_slug(title, url), title=title,
        fingerprint=exact_fingerprint(url, title),
        public_id=uuid.uuid4().hex,
        processing_status=status, content_mode=content_mode,
        summary=summary, body_text=body,
        word_count=len((body or "").split()),
        permission_full_text=bool(source.permission_full_text),
        permission_images=bool(source.permission_images))
    session.add(article)
    session.flush()
    session.add(ArticleMetadata(article_id=article.id))
    session.flush()
    return article


def _make_image(session, article, url, width, height, local_path=None):
    image = Image(url=url, width=width, height=height,
                  permission_status="public_domain",
                  local_path=local_path, source_id=article.source_id)
    session.add(image)
    session.flush()
    session.add(ArticleImage(article_id=article.id, image_id=image.id,
                             role="hero", position=0))
    session.flush()
    return image


def _make_jpeg(path, width, height):
    img = PILImage.new("RGB", (width, height), color=(200, 30, 30))
    img.save(path, format="JPEG")
    return path


def _publishable_mode_a(session, source, title, url, images_dir):
    """A Mode A article with a 300-word body and a stored HD image."""
    article = _make_article(session, source, title, url,
                            content_mode="A", body=_words(300))
    image_file = _make_jpeg(images_dir / f"{article.slug}.jpg", 1200, 675)
    _make_image(session, article, f"{url}.jpg", 1200, 675,
                local_path=str(image_file))
    return article


def _publish_committed(db_path, article_id):
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            article = session.get(Article, article_id)
            source = session.get(Source, article.source_id)
            return publish_article(article, source, session,
                                   site_root=SITE_URL, settings=SETTINGS)
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T16.1–T16.3 — classifier
# ---------------------------------------------------------------------------

def test_t16_1_classifier_metadata_first():
    # The RSS item's own categories win over the content.
    assert classify({
        "feed_categories": ["sports"],
        "title": "Parliament votes on a new election law",
        "body_text": ""})["section"] == "sports"
    # Then the source's category.
    assert classify({
        "category": "technology",
        "title": "A quiet day in the countryside",
        "body_text": ""})["section"] == "tech"
    # Metadata that says nothing usable falls through to content.
    assert classify({
        "feed_categories": ["general"],
        "category": "world",
        "title": "Rugby final decided by a last-minute try",
        "body_text": ""})["section"] == "sports"


def test_t16_2_classifier_content_signals():
    cases = [
        ("France beat the Springboks in a rugby classic", "sports"),
        ("Parliament votes as the election campaign begins", "politics"),
        ("Central bank raises interest rates as inflation climbs", "business"),
        ("Artificial intelligence helps doctors read scans faster", "tech"),
        ("NASA researchers find a new species in the deep ocean", "science"),
        ("Hospitals trial a new vaccine for patients with cancer", "health"),
        ("California wildfires force thousands to leave their homes", "us"),
        ("Museum opens a new exhibition of paintings and sculpture", "culture"),
        ("Opinion: the case for a slower, kinder internet", "opinion"),
    ]
    for title, section in cases:
        assert classify({"title": title, "body_text": ""})["section"] == section, title
    # No signal at all: World, never a forced guess.
    assert classify({
        "title": "Something happened somewhere",
        "body_text": "Details are still coming in."})["section"] == "world"
    # The headline alone decides; the body only adds weight.
    assert classify({
        "title": "A quiet day",
        "body_text": "The football championship final went to a penalty shootout."}
    )["section"] == "sports"


def test_t16_3_classifier_topics_need_both_sides():
    assert classify({
        "title": "Ukraine says Russia launched overnight strikes on Kyiv",
        "body_text": ""})["topics"] == ["ukraine-russia"]
    assert classify({
        "title": "Iran and Israel exchange threats after strikes",
        "body_text": ""})["topics"] == ["iran-israel"]
    assert classify({
        "title": "Iran says the United States must lift sanctions",
        "body_text": ""})["topics"] == ["iran-us"]
    # One side only: no topic.
    assert classify({
        "title": "Ukraine rebuilds after a year of war",
        "body_text": ""})["topics"] == []
    assert classify({
        "title": "Iran holds talks on its nuclear programme",
        "body_text": ""})["topics"] == []
    # The pronoun "us" (lowercase) never matches the United States.
    assert classify({
        "title": "Iran tells us it will not back down",
        "body_text": ""})["topics"] == []
    # A topic never changes the section: the story keeps its section.
    result = classify({
        "title": "Ukraine says Russia launched overnight strikes on Kyiv",
        "body_text": ""})
    assert result["section"] == "world"


# ---------------------------------------------------------------------------
# T16.4 — publish_ready skips what can never publish
# ---------------------------------------------------------------------------

def test_t16_4_publish_ready_skips_unpublishable(tmp_path):
    db_path = _migrated_db(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    image_file = _make_jpeg(images_dir / "hero.jpg", 1200, 675)
    with _session(db_path) as session:
        source = _make_source(session, "gov", full_text=True, images=True)
        mode_b = _make_article(session, source, "Excerpt story",
                               "https://example.com/b", content_mode="B")
        mode_c = _make_article(session, source, "Summary story",
                               "https://example.com/c", content_mode="C",
                               summary="Feed description.")
        short = _make_article(session, source, "Short story",
                              "https://example.com/short",
                              content_mode="A", body=_words(100))
        good = _make_article(session, source, "Good story",
                             "https://example.com/good",
                             content_mode="A", body=_words(300))
        _make_image(session, good, "https://example.com/good.jpg",
                    1200, 675, local_path=str(image_file))
    summary = pr_mod.publish_ready(db_path, tmp_path / "dist", limit=20,
                                   site_url=SITE_URL, settings=SETTINGS)
    assert summary["published"] == 1
    assert summary["refused"] == 0
    assert summary["failed"] == 0
    # The short Mode A article was skipped by candidate selection;
    # the Mode B and Mode C articles were never attempted at all.
    assert summary["skipped_short_body"] == 1
    assert [r["article_id"] for r in summary["results"]] == [good.id]
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            assert session.get(Article, good.id).processing_status == "published"
            for article_id in (mode_b.id, mode_c.id, short.id):
                assert session.get(Article, article_id).processing_status == "extracted"
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T16.5 — per-source discovery cap
# ---------------------------------------------------------------------------

def test_t16_5_per_source_discovery_cap(tmp_path):
    db_path = _migrated_db(tmp_path)
    budget = {"new": 0, "skipped_cap": 0, "per_source": {}}
    with _session(db_path) as session:
        first = _make_source(session, "first")
        second = _make_source(session, "second")
        session.flush()
        for source in (first, second):
            for i in range(5):
                result = discover(
                    {"link": f"https://example.com/{source.slug}/{i}",
                     "title": f"{source.slug} story {i}",
                     "guid": f"{source.slug}-{i}"},
                    source, session, budget=budget, cap=24,
                    per_source_cap=3)
                if i < 3:
                    assert result["outcome"] == "new", result
                else:
                    assert result["outcome"] == "skipped_cap", result
                    assert result["cap_reason"] == "per_source", result
    # Three each, not eight from the first source: the budget spread.
    assert budget["new"] == 6
    assert budget["skipped_cap"] == 4
    assert budget["per_source"] == {first.id: 3, second.id: 3}
    # The global cap still binds when no single source is at fault.
    budget2 = {"new": 0, "skipped_cap": 0, "per_source": {}}
    with _session(db_path) as session:
        third = _make_source(session, "third")
        session.flush()
        for i in range(5):
            result = discover(
                {"link": f"https://example.com/third/{i}",
                 "title": f"third story {i}", "guid": f"third-{i}"},
                third, session, budget=budget2, cap=2,
                per_source_cap=3)
            if i < 2:
                assert result["outcome"] == "new", result
            else:
                assert result["outcome"] == "skipped_cap", result
                assert result["cap_reason"] == "global", result
    assert budget2["new"] == 2


# ---------------------------------------------------------------------------
# T16.6 — gate refuses Mode C outright
# ---------------------------------------------------------------------------

def test_t16_6_gate_refuses_mode_c(tmp_path):
    db_path = _migrated_db(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    image_file = _make_jpeg(images_dir / "hero.jpg", 1200, 675)
    with _session(db_path) as session:
        source = _make_source(session, "wire")
        article = _make_article(
            session, source, "Wire story with summary ready",
            "https://example.com/wire/ready", content_mode="C",
            summary="Feed description.")
        article.extraction_evidence = {"summary_status": "ready"}
        metadata = session.query(ArticleMetadata).filter(
            ArticleMetadata.article_id == article.id).first()
        metadata.extra = {"summary_status": "ready",
                          "independent_summary":
                              "Independent summary. " + _words(250)}
        _make_image(session, article, "https://example.com/wire/ready.jpg",
                    1200, 675, local_path=str(image_file))
        gate = publish_gate(article, session, SETTINGS)
        assert gate is not None
        assert gate["reason"] == "mode_c_summary_not_publishable"
        result = publish_article(article, source, session)
        assert result["status"] == "refused"
        assert result["reason"] == "mode_c_summary_not_publishable"
        assert article.processing_status == "extracted"


# ---------------------------------------------------------------------------
# T16.7 — retire_summaries: gated, then retires
# ---------------------------------------------------------------------------

def _published_mode_c_direct(session, source, title, url):
    """A published Mode C row as it exists in the live DB (published
    before the gate change): inserted directly, never through
    publish_article, which would refuse it now."""
    article = _make_article(session, source, title, url,
                            content_mode="C", status="published",
                            summary="Feed description.")
    article.published_url = f"{SITE_URL}/article/{article.slug}/"
    session.flush()
    return article


def test_t16_7_retire_summaries_gated_then_retires(tmp_path):
    db_path = _migrated_db(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    with _session(db_path) as session:
        wire = _make_source(session, "wire")
        retired_one = _published_mode_c_direct(
            session, wire, "Old wire summary one",
            "https://example.com/wire/one")
        retired_two = _published_mode_c_direct(
            session, wire, "Old wire summary two",
            "https://example.com/wire/two")
        # Gated: no non-Conversation Mode A article is published
        # yet, so the summaries stay live.
        gated = retire_summaries(session, SETTINGS)
        assert gated["gated"] is True
        assert gated["retired"] == 0
        assert session.get(Article, retired_one.id).processing_status == "published"
        assert session.get(Article, retired_two.id).processing_status == "published"
        # Publish three Mode A articles from other sources: the
        # verbatim pool is now verified publishing.
        for slug, title in (("gov-a", "Government story A"),
                            ("gov-b", "Government story B"),
                            ("gov-c", "Government story C")):
            source = _make_source(session, slug, full_text=True, images=True)
            _publishable_mode_a(session, source, title,
                                f"https://example.com/{slug}", images_dir)
        session.commit()
    # Publish the three (one committed session each, as the worker does).
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            ids = [a.id for a in session.query(Article).filter(
                Article.content_mode == "A").all()]
        for article_id in ids:
            assert _publish_committed(db_path, article_id)["status"] == "published"
        with get_session(engine) as session:
            result = retire_summaries(session, SETTINGS)
            assert result["gated"] is False
            assert result["retired"] == 2
            for article_id in (retired_one.id, retired_two.id):
                article = session.get(Article, article_id)
                # Back in review, URL cleared, record intact.
                assert article.processing_status == "extracted"
                assert article.published_url is None
                assert article.summary == "Feed description."
                assert article.body_text is None
            logs = session.query(PublicationLog).filter(
                PublicationLog.action == "unpublished").all()
            assert len(logs) == 2
            # And the gate now refuses them if publish_ready tries.
            for article_id in (retired_one.id, retired_two.id):
                article = session.get(Article, article_id)
                gate = publish_gate(article, session, SETTINGS)
                assert gate["reason"] == "mode_c_summary_not_publishable"
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T16.8 — dedup at publish
# ---------------------------------------------------------------------------

def test_t16_8_publish_refuses_duplicate_of_published(tmp_path):
    db_path = _migrated_db(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    image_file = _make_jpeg(images_dir / "hero.jpg", 1200, 675)
    with _session(db_path) as session:
        source = _make_source(session, "gov", full_text=True, images=True)
        first = _make_article(session, source, "Government story",
                              "https://example.com/gov/story",
                              content_mode="A", body=_words(300))
        _make_image(session, first, "https://example.com/gov/story.jpg",
                    1200, 675, local_path=str(image_file))
        # Same normalised URL under a DIFFERENT source, different
        # headline: the fingerprint differs, but the URL is the same
        # article. (Same source + same URL cannot exist: the schema
        # has a UNIQUE constraint on (source_id, canonical_url).)
        other = _make_source(session, "gov2", full_text=True, images=True)
        second = _make_article(session, other, "Government story updated",
                               "https://example.com/gov/story",
                               content_mode="A", body=_words(300))
        _make_image(session, second, "https://example.com/gov/story2.jpg",
                    1200, 675, local_path=str(image_file))
    assert _publish_committed(db_path, first.id)["status"] == "published"
    result = _publish_committed(db_path, second.id)
    assert result["status"] == "refused"
    assert result["reason"] == "duplicate_of_published"
    assert result["existing_article_id"] == first.id
