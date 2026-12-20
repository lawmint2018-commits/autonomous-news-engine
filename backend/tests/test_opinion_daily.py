"""Opinion Daily tests — the daily opinion automation (owner order
2026-12-05). All tests are local: no network calls; every database
is a tmp file (migrated); images are Pillow-generated fixtures.

Covers: topic selection (diverse, significant), the Nadeem byline
(newsroom author key, static article byline, card bylines, JSON-LD
Person), opinion insertion (Mode R fields, section_override,
idempotency), and opinion validation (writing standard: 700-900
words, hook -> context -> argument -> counterpoint -> conclusion).
"""

import json
import math
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from PIL import Image as PILImage

from backend.app import migrate as migrate_mod
from backend.app.config import load_settings
from backend.app.database import get_engine, get_session_factory
from backend.app.models import Article, ArticleMetadata, Source
from backend.app.sitegen.build import build_site
from backend.app.sitegen.newsroom import (
    NADEEM_AUTHOR,
    NADEEM_AUTHOR_KEY,
    NEWSROOM_AUTHOR_KEY,
    author_key_for,
    author_name_for,
    build_newsroom,
)
from backend.app.services.fingerprints import exact_fingerprint

SETTINGS = load_settings(env={})
SITE_URL = "https://usnews7.com"
PROJECT_ROOT = Path(__file__).resolve().parents[2]

import sys
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
import opinion_daily as od


def _migrated_db(tmp_path, name="test.db"):
    db_path = tmp_path / name
    migrate_mod.migrate(db_path)
    return db_path


def _session(db_path):
    return get_session_factory(get_engine(SETTINGS, db_path=db_path))()


def _make_source(session, slug, name="Test Source"):
    source = Source(name=name, slug=slug,
                    feed_url="https://example.com/feed.xml",
                    site_url="https://example.com", language="en")
    session.add(source)
    session.flush()
    return source


def _make_image_file(tmp_path, name, width=1280, height=960):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    PILImage.new("RGB", (width, height), "white").save(path, "JPEG")
    return path


def _make_news(session, source, aid, title, body, image_path,
               pub_at, section_override=None, topics_override=None):
    """A published Mode R news story (rewrite done + stored image)."""
    slug = title.lower().replace(" ", "-")[:60]
    url = f"{SITE_URL}/article/{slug}/"
    article = Article(
        source_id=source.id, canonical_url=url, normalized_url=url,
        original_url=url, slug=slug, title=title,
        fingerprint=exact_fingerprint(url, title),
        content_hash=None, discovered_at=pub_at, published_at=pub_at,
        original_published_at=pub_at, processing_status="published",
        content_mode="B", word_count=0, raw_word_count=0,
        summary="A summary of the story.",
        body_text=None, public_id=uuid.uuid4().hex, published_url=url,
        rewrite_status="done", rewrite_text=body, rewrite_attempts=1,
        rewrite_model="opinion-test",
        rewrite_image_kind="feed",
        rewrite_image_local_path=str(image_path),
        rewrite_image_url=None, rewrite_image_credit=None,
        rewrite_updated_at=pub_at)
    session.add(article)
    session.flush()
    extra = {}
    if section_override:
        extra["section_override"] = section_override
    if topics_override is not None:
        extra["topics_override"] = topics_override
    session.add(ArticleMetadata(article_id=article.id, author=None,
                                language="en", seo_title=title,
                                seo_description="A summary.",
                                reading_time_minutes=3,
                                extra=extra or None))
    session.flush()
    return article


def _opinion_body(words=350):
    return " ".join(f"word{i}" for i in range(words))


# ------------------------------------------------------------------
# Topic selection
# ------------------------------------------------------------------

def test_select_topics_picks_three_diverse(tmp_path):
    db_path = _migrated_db(tmp_path)
    session = _session(db_path)
    src = _make_source(session, "test-source")
    now = datetime.now(timezone.utc)
    img = _make_image_file(tmp_path, "img.jpg")
    body = _opinion_body(400)
    # Three stories in three different sections.
    _make_news(session, src, 1, "War in the north escalates",
               body, img, now, section_override="world")
    _make_news(session, src, 2, "Markets fall as rates rise",
               body, img, now, section_override="business")
    _make_news(session, src, 3, "New vaccine trial results",
               body, img, now, section_override="health")
    session.commit()
    picks = od.select_topics(session, now)
    assert len(picks) == 3
    keys = set()
    for p in picks:
        meta = (session.query(ArticleMetadata)
                .filter(ArticleMetadata.article_id == p.id).first())
        keys.add(od._diversity_key(p, meta.extra if meta else None))
    assert keys == {"section:world", "section:business", "section:health"}
    session.close()


def test_select_topics_skips_stories_without_image(tmp_path):
    db_path = _migrated_db(tmp_path)
    session = _session(db_path)
    src = _make_source(session, "test-source")
    now = datetime.now(timezone.utc)
    img = _make_image_file(tmp_path, "img.jpg")
    body = _opinion_body(400)
    with_image = _make_news(session, src, 1, "Story with a photo",
                            body, img, now, section_override="world")
    no_image = _make_news(session, src, 2, "Story without a photo",
                          body, img, now, section_override="business")
    no_image.rewrite_image_local_path = None
    session.commit()
    picks = od.select_topics(session, now)
    assert [p.id for p in picks] == [with_image.id]
    session.close()


# ------------------------------------------------------------------
# Nadeem byline
# ------------------------------------------------------------------

def test_author_key_for_nadeem():
    assert author_key_for({"author": "Nadeem"}) == NADEEM_AUTHOR_KEY
    assert author_key_for({"author": None}) == NEWSROOM_AUTHOR_KEY
    assert author_key_for({}) == NEWSROOM_AUTHOR_KEY
    assert author_name_for({"author": "Nadeem"}) == "Nadeem"
    assert author_name_for({"author": None}) == "USNews7 Newsroom"
    assert NADEEM_AUTHOR["name"] == "Nadeem"


def test_newsroom_carries_nadeem_author(tmp_path):
    db_path = _migrated_db(tmp_path)
    session = _session(db_path)
    src = _make_source(session, "test-source")
    now = datetime.now(timezone.utc)
    img = _make_image_file(tmp_path, "img.jpg")
    body = _opinion_body(400)
    news = _make_news(session, src, 1, "A news story", body, img, now)
    opinion = od.insert_opinion(session, news, "An opinion title",
                                "An opinion dek.", _opinion_body(350))
    session.commit()
    # _load_published-style dicts for build_newsroom.
    from backend.app.sitegen.build import _load_published
    loaded = _load_published(session, SETTINGS)
    assert any(a["author"] == "Nadeem" for a in loaded)
    copied = {str(img): "images/test.jpg"}
    newsroom = build_newsroom(loaded, copied)
    assert NADEEM_AUTHOR_KEY in newsroom["authors"]
    assert newsroom["authors"][NADEEM_AUTHOR_KEY]["name"] == "Nadeem"
    op_story = next(s for s in newsroom["stories"]
                    if s["id"] == opinion.slug)
    assert op_story["author"] == NADEEM_AUTHOR_KEY
    assert op_story["author_name"] == "Nadeem"
    news_story = next(s for s in newsroom["stories"]
                      if s["id"] == news.slug)
    assert news_story["author"] == NEWSROOM_AUTHOR_KEY
    assert news_story["author_name"] == "USNews7 Newsroom"
    session.close()


# ------------------------------------------------------------------
# Opinion insertion + idempotency
# ------------------------------------------------------------------

def test_insert_opinion_mode_r_fields(tmp_path):
    db_path = _migrated_db(tmp_path)
    session = _session(db_path)
    src = _make_source(session, "test-source")
    now = datetime.now(timezone.utc)
    img = _make_image_file(tmp_path, "img.jpg")
    body = _opinion_body(400)
    news = _make_news(session, src, 1, "A news story", body, img, now)
    opinion = od.insert_opinion(session, news, "Justice demands better",
                                "A short dek.", _opinion_body(350))
    session.commit()
    assert opinion.content_mode == "B"
    assert opinion.rewrite_status == "done"
    assert opinion.processing_status == "published"
    assert opinion.rewrite_text is not None
    assert len(opinion.rewrite_text.split()) == 350
    assert opinion.rewrite_image_local_path == str(img)
    assert opinion.rewrite_image_kind == "feed"
    assert opinion.published_url.startswith(f"{SITE_URL}/article/")
    meta = (session.query(ArticleMetadata)
            .filter(ArticleMetadata.article_id == opinion.id).first())
    assert meta.author == "Nadeem"
    assert meta.extra["section_override"] == "opinion"
    assert meta.extra["opinion_source_id"] == news.id
    assert meta.extra["opinion_source_slug"] == news.slug
    op_src = (session.query(Source)
              .filter(Source.slug == od.OPINION_SOURCE_SLUG).first())
    assert op_src is not None
    assert op_src.is_active is False
    assert opinion.source_id == op_src.id
    session.close()


def test_insert_opinion_idempotent(tmp_path):
    db_path = _migrated_db(tmp_path)
    session = _session(db_path)
    src = _make_source(session, "test-source")
    now = datetime.now(timezone.utc)
    img = _make_image_file(tmp_path, "img.jpg")
    body = _opinion_body(400)
    news = _make_news(session, src, 1, "A news story", body, img, now)
    prepared = [{"source_id": news.id, "title": "Justice demands better",
                 "dek": "A short dek.", "body": _opinion_body(700)}]
    log_path = tmp_path / "opinion-log.json"
    first = od.insert_opinions(session, now, prepared, log_path=log_path)
    assert len(first) == 1
    assert log_path.is_file()
    second = od.insert_opinions(session, now, prepared, log_path=log_path)
    assert second == []
    count = (session.query(Article)
             .filter(Article.source_id ==
                     (session.query(Source)
                      .filter(Source.slug == od.OPINION_SOURCE_SLUG)
                      .first().id))
             .count())
    assert count == 1
    session.close()


def test_validate_opinion_word_gate():
    # Writing standard (owner order 2026-12-06): 700-900 words,
    # hard floor 650.
    assert od.validate_opinion("T", "D", _opinion_body(700)) == []
    assert od.validate_opinion("T", "D", _opinion_body(900)) == []
    problems = od.validate_opinion("T", "D", _opinion_body(649))
    assert any("too short" in p for p in problems)
    problems = od.validate_opinion("T", "D", _opinion_body(300))
    assert any("too short" in p for p in problems)
    assert od.validate_opinion("", "D", _opinion_body(700)) != []
    assert od.validate_opinion("T", "", _opinion_body(700)) != []


def test_opinion_prompt_writing_standard():
    """The prompt encodes the owner-ordered standard: 700-900
    words, a hook, the five-part structure, and a strong ending."""
    prompt = od.OPINION_PROMPT
    assert "700-900" in prompt
    assert od.OPINION_MIN_WORDS == 650
    for part in ("HOOK", "CONTEXT", "ARGUMENT", "COUNTERPOINT",
                 "CONCLUSION"):
        assert part in prompt
    # Flat news-lead openings are banned.
    assert "This week..." in prompt
    assert "never merely repeat the opening" in prompt


class _FakeProvider:
    """A stub Pollinations provider returning a fixed reply."""

    def __init__(self, text):
        self._text = text

    def rewrite(self, _prompt):
        class Result:
            ok = True
            error = None
            text = self._text
        return Result()


def _fake_opinion_reply(words=800):
    body = _opinion_body(words)
    return f"TITLE: A crafted opinion title\nBODY:\n{body}"


def test_write_opinion_enforces_word_floor(tmp_path):
    db_path = _migrated_db(tmp_path)
    session = _session(db_path)
    src = _make_source(session, "test-source")
    now = datetime.now(timezone.utc)
    img = _make_image_file(tmp_path, "img.jpg")
    news = _make_news(session, src, 1, "A news story",
                      _opinion_body(400), img, now)
    title, _dek, body = od.write_opinion(
        _FakeProvider(_fake_opinion_reply(800)), news)
    assert title == "A crafted opinion title"
    assert len(body.split()) == 800
    with pytest.raises(RuntimeError, match="too short"):
        od.write_opinion(_FakeProvider(_fake_opinion_reply(500)), news)
    session.close()


class _SequenceProvider:
    """Provider stub returning/raising a scripted sequence."""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def rewrite(self, _prompt):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome

        class Result:
            ok = outcome[0]
            text = outcome[1]
            error = outcome[2] if len(outcome) > 2 else None
        return Result()


def test_write_opinion_retries_malformed_and_short_replies(tmp_path):
    db_path = _migrated_db(tmp_path)
    session = _session(db_path)
    src = _make_source(session, "test-source")
    now = datetime.now(timezone.utc)
    img = _make_image_file(tmp_path, "img.jpg")
    news = _make_news(session, src, 1, "A news story",
                      _opinion_body(400), img, now)
    provider = _SequenceProvider([
        (False, "", "temporary provider failure"),
        (True, "not in TITLE/BODY format"),
        (True, _fake_opinion_reply(800)),
    ])
    title, _dek, body = od.write_opinion(provider, news)
    assert title == "A crafted opinion title"
    assert len(body.split()) == 800
    assert provider.calls == 3
    session.close()


def test_prepare_opinions_replaces_exhausted_source(tmp_path):
    db_path = _migrated_db(tmp_path)
    session = _session(db_path)
    src = _make_source(session, "test-source")
    now = datetime.now(timezone.utc)
    img = _make_image_file(tmp_path, "img.jpg")
    body = _opinion_body(400)
    failed = _make_news(session, src, 1, "World story fails",
                        body, img, now, section_override="world")
    business = _make_news(session, src, 2, "Business story works",
                          body, img, now, section_override="business")
    health = _make_news(session, src, 3, "Health story works",
                        body, img, now, section_override="health")
    tech = _make_news(session, src, 4, "Tech story replaces",
                      body, img, now, section_override="tech")
    session.commit()
    provider = _SequenceProvider([
        (False, "", "provider down"),
        (True, "malformed"),
        (True, _fake_opinion_reply(500)),
        (True, _fake_opinion_reply(800)),
        (True, _fake_opinion_reply(800)),
        (True, _fake_opinion_reply(800)),
    ])
    prepared = od.prepare_opinions(session, now, None,
                                   provider=provider)
    assert [p["source_id"] for p in prepared] == [
        health.id, business.id, tech.id]
    assert failed.id not in [p["source_id"] for p in prepared]
    assert provider.calls == 6
    session.close()


def test_prepare_and_insert_partial_manual_set(tmp_path):
    db_path = _migrated_db(tmp_path)
    session = _session(db_path)
    src = _make_source(session, "test-source")
    now = datetime.now(timezone.utc)
    img = _make_image_file(tmp_path, "img.jpg")
    body = _opinion_body(400)
    first = _make_news(session, src, 1, "First valid source",
                       body, img, now, section_override="world")
    invalid = _make_news(session, src, 2, "Invalid manual source",
                         body, img, now, section_override="business")
    second = _make_news(session, src, 3, "Second valid source",
                        body, img, now, section_override="health")
    session.commit()
    manual_path = tmp_path / "opinions.json"
    manual_path.write_text(json.dumps([
        {"source_id": first.id, "title": "First opinion",
         "dek": "First dek.", "body": _opinion_body(700)},
        {"source_id": invalid.id, "title": "Too short",
         "dek": "Short dek.", "body": _opinion_body(300)},
        {"source_id": second.id, "title": "Second opinion",
         "dek": "Second dek.", "body": _opinion_body(700)},
    ]), encoding="utf-8")
    prepared = od.prepare_opinions(session, now, str(manual_path))
    assert [p["source_id"] for p in prepared] == [first.id, second.id]
    log_path = tmp_path / "opinion-log.json"
    entries = od.insert_opinions(session, now, prepared,
                                 log_path=log_path)
    assert [e["source_story_id"] for e in entries] == [
        first.id, second.id]
    assert len(json.loads(log_path.read_text(encoding="utf-8"))) == 2
    session.close()


def test_insert_opinions_skips_invalid_and_publishes_valid(tmp_path):
    db_path = _migrated_db(tmp_path)
    session = _session(db_path)
    src = _make_source(session, "test-source")
    now = datetime.now(timezone.utc)
    img = _make_image_file(tmp_path, "img.jpg")
    body = _opinion_body(400)
    invalid = _make_news(session, src, 1, "Invalid insert source",
                         body, img, now, section_override="world")
    valid = _make_news(session, src, 2, "Valid insert source",
                       body, img, now, section_override="business")
    session.commit()
    prepared = [
        {"source_id": invalid.id, "title": "Too short",
         "dek": "Short dek.", "body": _opinion_body(300)},
        {"source_id": valid.id, "title": "Valid opinion",
         "dek": "Valid dek.", "body": _opinion_body(700)},
    ]
    entries = od.insert_opinions(
        session, now, prepared,
        log_path=tmp_path / "opinion-log.json")
    assert [e["source_story_id"] for e in entries] == [valid.id]
    session.close()


# ------------------------------------------------------------------
# Static site: Nadeem byline + JSON-LD Person
# ------------------------------------------------------------------

def _rendered_pages(tmp_path):
    """(opinion_html, news_html, opinion_ld) for one news story and
    one opinion built on it, via the focused render functions."""
    from backend.app.sitegen.build import (
        _article_json_ld,
        _load_published,
        _render_article_page,
    )
    db_path = _migrated_db(tmp_path)
    session = _session(db_path)
    src = _make_source(session, "test-source")
    now = datetime.now(timezone.utc)
    img = _make_image_file(tmp_path, "storage/images/test.jpg")
    body = _opinion_body(400)
    news = _make_news(session, src, 1, "A news story", body, img, now)
    opinion = od.insert_opinion(session, news, "Justice demands better",
                                "A short dek.", _opinion_body(350))
    session.commit()
    loaded = _load_published(session, SETTINGS)
    copied = {str(img): "images/test.jpg"}
    newsroom = build_newsroom(loaded, copied)
    by_id = {s["id"]: s for s in newsroom["stories"]}
    op_article = next(a for a in loaded if a["id"] == opinion.id)
    news_article = next(a for a in loaded if a["id"] == news.id)
    op_html = _render_article_page(
        op_article, by_id[opinion.slug], site_url=SITE_URL, brand="USNews7")
    news_html = _render_article_page(
        news_article, by_id[news.slug], site_url=SITE_URL, brand="USNews7")
    op_ld = _article_json_ld(op_article, by_id[opinion.slug], SITE_URL,
                             "USNews7", f"{SITE_URL}/images/test.jpg")
    session.close()
    return op_html, news_html, op_ld


def test_static_article_byline_nadeem(tmp_path):
    op_html, news_html, _op_ld = _rendered_pages(tmp_path)
    assert 'By <a href="/author/nadeem/">Nadeem</a>' in op_html
    assert "By USNews7 Newsroom" not in op_html
    assert "By USNews7 Newsroom" in news_html


def test_static_json_ld_person_nadeem(tmp_path):
    _op_html, _news_html, op_ld = _rendered_pages(tmp_path)
    # _article_json_ld returns <script> blocks; pull the
    # NewsArticle JSON out of them.
    blocks = re.findall(
        r'<script type="application/ld\+json">\s*(.*?)\s*</script>',
        op_ld, re.DOTALL)
    assert blocks
    docs = [json.loads(b) for b in blocks]
    article_ld = next(d for d in docs if d.get("@type") == "NewsArticle")
    assert article_ld["author"]["@type"] == "Person"
    assert article_ld["author"]["name"] == "Nadeem"
