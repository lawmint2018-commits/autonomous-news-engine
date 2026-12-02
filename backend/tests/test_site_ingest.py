"""Site-ingest tests (#51/#52/#25/#56/#36/#17/#59/#57/#54, 2026-12-03).

All tests are local: no network calls; every database is a tmp
file. Times are computed relative to the real clock so the tests
do not go stale.
"""

import importlib.util
import io
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image as PILImage

from backend.app import migrate as migrate_mod
from backend.app.config import load_settings
from backend.app.database import get_engine, get_session
from backend.app.models import (
    Article,
    ArticleMetadata,
    Source,
    SourcePermission,
)
from backend.app.services import article_discovery
from backend.app.services.article_discovery import discover
from backend.app.services.classifier import (
    assign_event_sections,
    classify_section,
    dominant_section_for_event,
)
from backend.app.services.duplicate_detector import find_same_event
from backend.app.services.fingerprints import (
    event_core,
    event_fingerprint,
    event_group_key,
    same_event,
    same_event_core,
)
from backend.app.services.publishing_engine import (
    _find_published_same_title,
    publish_article,
    run_prepublish_gate,
)
from backend.app.services.rewrite import (
    build_prompt,
    rewrite_size_tier,
    tier_spec,
    validate_rewrite,
)
from backend.app.services.rewrite_images import (
    keyword_filename_slug,
    photo_alt_text,
    store_feed_image,
)
from backend.app.services.source_scrub import (
    find_dek_leaks,
    scrub_dek_leaks,
)
from backend.app.services.url_normalizer import (
    normalize_url as canonical_normalize,
)
from backend.app.services.fingerprints import exact_fingerprint
from backend.app.services.feed_parser import FeedItem

SETTINGS = load_settings(env={})
REPO_ROOT = Path(__file__).resolve().parents[2]


def _now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _migrated_db(tmp_path):
    db_path = tmp_path / "test.db"
    migrate_mod.migrate(db_path)
    return db_path


def _make_source(session, slug="src-a",
                 feed_url="https://example.com/a.xml"):
    source = Source(name=f"Source {slug}", slug=slug, feed_url=feed_url,
                    country="US", language="en", category="world",
                    permission_full_text=False)
    session.add(source)
    session.flush()
    session.add(SourcePermission(
        source_id=source.id, permission_kind="full_text",
        allowed=False, basis="terms"))
    session.add(SourcePermission(
        source_id=source.id, permission_kind="images",
        allowed=False, basis="terms"))
    session.flush()
    return source


def _insert_article(session, source, title, url, published_at,
                    discovered_at=None, status="discovered",
                    content_mode="B", slug=None, summary=None,
                    rewrite_status="none", rewrite_text=None,
                    article_id=None):
    normalized, _ = canonical_normalize(url)
    article = Article(
        id=article_id,
        source_id=source.id,
        canonical_url=normalized,
        normalized_url=normalized,
        original_url=url,
        slug=slug or article_discovery.make_slug(title, normalized),
        title=title,
        fingerprint=exact_fingerprint(normalized, title),
        public_id=uuid.uuid4().hex,
        discovered_at=discovered_at or _now_naive(),
        published_at=published_at,
        processing_status=status,
        content_mode=content_mode,
        summary=summary,
        rewrite_status=rewrite_status,
        rewrite_text=rewrite_text,
    )
    session.add(article)
    session.flush()
    return article


def _jpeg_bytes(width=1024, height=576):
    buffer = io.BytesIO()
    PILImage.new("RGB", (width, height), (10, 20, 30)).save(
        buffer, format="JPEG")
    return buffer.getvalue()


def _load_script(name):
    path = REPO_ROOT / "scripts" / name
    spec = importlib.util.spec_from_file_location(
        name.replace(".py", ""), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# #51 — same-event fingerprint
# ---------------------------------------------------------------------------

BUFFETT_DEATH_1 = "Warren Buffett dies at 96"
BUFFETT_DEATH_2 = "Warren Buffett, legendary investor, dies at 96"
BUFFETT_DEATH_3 = ("Warren Buffett, US investor who built Berkshire "
                   "Hathaway, dies at 96")
BUFFETT_PROFILE = ("Warren Buffett: \u2018The world\u2019s greatest "
                   "investor\u2019 who pledged to give his fortune away")
BUFFETT_TRIBUTE = ("Obama and Clinton lead tributes after billionaire "
                   "investor Warren Buffett dies aged 96")
KIM_TITLE = ("Weeks after ghosting Trump, North Korea\u2019s Kim gets "
             "the red carpet treatment in China. Here\u2019s why that "
             "matters")


def test_event_core_buffett_death():
    names, verbs = event_core(BUFFETT_DEATH_1)
    assert names == frozenset({"warren buffett"})
    assert verbs == frozenset({"die"})


def test_event_fingerprint_same_for_death_reports():
    day = datetime(2026, 12, 2, 12)
    assert (event_fingerprint(BUFFETT_DEATH_1, day)
            == event_fingerprint(BUFFETT_DEATH_2, day))


def test_same_event_death_reports_match():
    day = datetime(2026, 12, 2, 12)
    assert same_event(BUFFETT_DEATH_1, BUFFETT_DEATH_2, day, day)
    assert same_event(BUFFETT_DEATH_1, BUFFETT_DEATH_3, day, day)
    assert same_event_core(BUFFETT_DEATH_1, BUFFETT_DEATH_3)


def test_same_event_profile_and_tribute_do_not_match():
    day = datetime(2026, 12, 2, 12)
    assert not same_event(BUFFETT_DEATH_1, BUFFETT_PROFILE, day, day)
    assert not same_event(BUFFETT_DEATH_1, BUFFETT_TRIBUTE, day, day)
    assert not same_event_core(BUFFETT_DEATH_1, BUFFETT_TRIBUTE)


def test_same_event_question_headline_is_a_different_cluster():
    # "What happens to Warren Buffett's $160bn fortune after his
    # death?" is an explainer about the consequences of the
    # death, not the death report — it must stay its own article
    # (live id 2785). The question headline never matches on the
    # event-core leg, even though it names Buffett and the death.
    day = datetime(2026, 12, 2, 12)
    fortune = ("What happens to Warren Buffett’s $160bn fortune "
               "after his death?")
    assert not same_event(BUFFETT_DEATH_1, fortune, day, day)
    assert not same_event_core(BUFFETT_DEATH_1, fortune)
    assert event_group_key(fortune) is None
    # ... but an identical question title is still a duplicate.
    assert same_event(fortune, fortune, day, day)


def test_same_event_name_starting_with_will_is_not_a_question():
    # "Will Smith wins Oscar" leads with a person's name, not a
    # question — the interrogative check must not swallow it.
    day = datetime(2026, 12, 2, 12)
    assert same_event("Will Smith wins Oscar", "Will Smith wins Oscar",
                      day, day)
    assert event_group_key("Will Smith wins Oscar") is not None


def test_same_event_identical_title_and_window():
    day = datetime(2026, 12, 2, 12)
    assert same_event(KIM_TITLE, KIM_TITLE, day, day)
    assert not same_event(KIM_TITLE, KIM_TITLE, day,
                          day + timedelta(hours=72))
    assert not same_event("Spain votes in general election",
                          "France votes in presidential election",
                          day, day)


def test_find_same_event_reasons(tmp_path):
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            src = _make_source(session, "bbc")
            base = _now_naive()
            first = _insert_article(
                session, src, BUFFETT_DEATH_1,
                "https://bbc.example/buffett-dies",
                published_at=base - timedelta(hours=2),
                status="published")
            _insert_article(
                session, src, BUFFETT_TRIBUTE,
                "https://bbc.example/buffett-tribute",
                published_at=base - timedelta(hours=1),
                status="published")
            candidate = _insert_article(
                session, src, BUFFETT_DEATH_2,
                "https://guardian.example/buffett-dies",
                published_at=base)
            hits = find_same_event(candidate, session)
            assert [h["article"].id for h in hits] == [first.id]
            assert hits[0]["reason"] == "same_event"
            tribute = session.query(Article).filter(
                Article.title == BUFFETT_TRIBUTE).first()
            assert find_same_event(tribute, session) == []
    finally:
        engine.dispose()


def test_discover_stores_event_fingerprint(tmp_path):
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            src = _make_source(session, "bbc")
            base = _now_naive()
            item = FeedItem(
                guid="https://bbc.example/buffett-dies",
                title=BUFFETT_DEATH_1,
                link="https://bbc.example/buffett-dies",
                description="Warren Buffett has died.",
                published_at=base, updated_at=base, author="",
                categories=[], image_url="",
                raw_hash_input=f"{BUFFETT_DEATH_1}\n"
                               "https://bbc.example/buffett-dies\n")
            result = discover(item, src, session, now=base)
            assert result["outcome"] in ("new", "near_duplicate_linked")
            metadata = session.query(ArticleMetadata).filter(
                ArticleMetadata.article_id
                == result["article"].id).first()
            assert metadata is not None
            assert (metadata.extra or {}).get("event_fingerprint") == \
                event_fingerprint(BUFFETT_DEATH_1, base)
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# #51 — publish gate: same title / same event refused
# ---------------------------------------------------------------------------

def test_find_published_same_title(tmp_path):
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            src = _make_source(session, "bbc")
            base = _now_naive()
            _insert_article(session, src, KIM_TITLE,
                            "https://bbc.example/kim",
                            published_at=base - timedelta(hours=5),
                            status="published")
            candidate = _insert_article(
                session, src, KIM_TITLE.upper(),
                "https://guardian.example/kim",
                published_at=base)
            hit = _find_published_same_title(candidate, session)
            assert hit is not None
            assert hit.title == KIM_TITLE
    finally:
        engine.dispose()


def test_publish_refuses_same_event_second_page(tmp_path):
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            src = _make_source(session, "bbc")
            base = _now_naive()
            _insert_article(session, src, BUFFETT_DEATH_1,
                            "https://bbc.example/buffett-dies",
                            published_at=base - timedelta(hours=2),
                            status="published",
                            summary="Warren Buffett has died at 96.")
            candidate = _insert_article(
                session, src, BUFFETT_DEATH_2,
                "https://guardian.example/buffett-dies",
                published_at=base, status="extracted",
                summary="Warren Buffett, the legendary investor, "
                        "has died at 96.")
            result = publish_article(candidate, src, session=session,
                                     settings=SETTINGS)
            assert result["status"] == "refused"
            assert result["reason"] == "same_event_as_published"
            # The tribute angle still publishes (different event).
            tribute = _insert_article(
                session, src, BUFFETT_TRIBUTE,
                "https://guardian.example/buffett-tribute",
                published_at=base, status="extracted",
                summary="Obama and Clinton led tributes after the "
                        "death of Warren Buffett.")
            result = publish_article(tribute, src, session=session,
                                     settings=SETTINGS)
            assert result["status"] == "published"
    finally:
        engine.dispose()


def test_publish_refuses_identical_title(tmp_path):
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            src = _make_source(session, "bbc")
            base = _now_naive()
            _insert_article(session, src, KIM_TITLE,
                            "https://bbc.example/kim",
                            published_at=base - timedelta(hours=5),
                            status="published",
                            summary="Kim got the red carpet in China.")
            candidate = _insert_article(
                session, src, KIM_TITLE,
                "https://guardian.example/kim",
                published_at=base, status="extracted",
                summary="Kim got the red carpet in China.")
            result = publish_article(candidate, src, session=session,
                                     settings=SETTINGS)
            assert result["status"] == "refused"
            assert result["reason"] == "duplicate_title_of_published"
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# #36 — pre-publish gate
# ---------------------------------------------------------------------------

def test_prepublish_gate_refuses_preamble(tmp_path):
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            src = _make_source(session, "bbc")
            article = Article(
                id=1, source_id=src.id,
                canonical_url="https://example.com/x",
                normalized_url="https://example.com/x",
                original_url="https://example.com/x",
                slug="x", title="Some news story",
                fingerprint="f" * 64, public_id=uuid.uuid4().hex,
                discovered_at=_now_naive(),
                processing_status="extracted", content_mode="B",
                summary="A normal dek about the news.",
                rewrite_text="As an AI, I rewrote this story. "
                             "The event happened yesterday.")
            gate = run_prepublish_gate(article, session, SETTINGS)
            assert gate["passed"] is False
            assert gate["refusal"]["reason"] == "rewrite_preamble"
            assert gate["review_sampled"] is False
    finally:
        engine.dispose()


def test_prepublish_gate_refuses_dek_duplication(tmp_path):
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            src = _make_source(session, "bbc")
            article = Article(
                id=1, source_id=src.id,
                canonical_url="https://example.com/x",
                normalized_url="https://example.com/x",
                original_url="https://example.com/x",
                slug="x", title="Some news story",
                fingerprint="f" * 64, public_id=uuid.uuid4().hex,
                discovered_at=_now_naive(),
                processing_status="extracted", content_mode="B",
                summary="Warren Buffett has died at 96.",
                rewrite_text="Warren Buffett has died at 96. "
                             "He was a famous investor.")
            gate = run_prepublish_gate(article, session, SETTINGS)
            assert gate["passed"] is False
            assert gate["refusal"]["reason"] == "dek_duplicated_in_body"
    finally:
        engine.dispose()


def test_prepublish_gate_samples_every_20th(tmp_path):
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            src = _make_source(session, "bbc")
            article = _insert_article(
                session, src, "Some news story",
                "https://example.com/x", published_at=_now_naive(),
                status="extracted", summary="A normal dek.",
                article_id=20)
            gate = run_prepublish_gate(article, session, SETTINGS)
            assert gate["passed"] is True
            assert gate["review_sampled"] is True
            metadata = session.query(ArticleMetadata).filter(
                ArticleMetadata.article_id == article.id).first()
            assert (metadata.extra or {}).get(
                "human_review_sample", {}).get("reviewed") is False
    finally:
        engine.dispose()


def test_publish_article_refuses_preamble(tmp_path):
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            src = _make_source(session, "other")
            candidate = _insert_article(
                session, src, "Some news story",
                "https://example.com/x", published_at=_now_naive(),
                status="extracted",
                summary="A normal dek about the news.",
                rewrite_text="As an AI, I rewrote this story. "
                             "The event happened yesterday.")
            result = publish_article(candidate, src, session=session,
                                     settings=SETTINGS)
            assert result["status"] == "refused"
            assert result["reason"] == "rewrite_preamble"
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# #52 — one event, one section
# ---------------------------------------------------------------------------

def test_dominant_section_majority_and_tie():
    day = datetime(2026, 12, 2, 12)
    members = [
        {"title": BUFFETT_DEATH_1, "feed_categories": ["business"],
         "published_at": day},
        {"title": BUFFETT_DEATH_2, "feed_categories": ["business"],
         "published_at": day},
        {"title": "Warren Buffett dies at 96",
         "feed_categories": [], "published_at": day},
    ]
    assert dominant_section_for_event(members) == "business"
    assert dominant_section_for_event([]) == "world"


def test_assign_event_sections_unifies_buffett():
    day = datetime(2026, 12, 2, 12)
    articles = [
        {"title": BUFFETT_DEATH_1, "feed_categories": ["business"],
         "published_at": day},
        {"title": BUFFETT_DEATH_2, "feed_categories": ["business"],
         "published_at": day},
        {"title": BUFFETT_DEATH_3, "feed_categories": [],
         "published_at": day},
        {"title": "Spain votes in general election",
         "feed_categories": [], "published_at": day},
    ]
    sections = assign_event_sections(articles)
    assert sections[0] == sections[1] == sections[2]
    # The unrelated election keeps its own section.
    assert sections[3] == classify_section(articles[3])


# ---------------------------------------------------------------------------
# #54 — scrub: Continue reading tails + stub deks
# ---------------------------------------------------------------------------

def test_scrub_continue_reading_tail():
    dek = ("Picture editors select photographs, updated throughout "
           "the day, from around the world Continue reading\u2026")
    assert find_dek_leaks(dek) == ["continue_reading"]
    assert scrub_dek_leaks(dek) == (
        "Picture editors select photographs, updated throughout "
        "the day, from around the world")
    # Mid-text "Continue reading" is never touched.
    mid = "Readers should continue reading the report tomorrow."
    assert scrub_dek_leaks(mid) == mid


def test_scrub_stub_dek():
    assert find_dek_leaks("This is a breaking news story.") == [
        "stub_dek"]
    assert scrub_dek_leaks("This is a breaking news story.") == ""
    real = "This is a breaking news story. Markets fell sharply."
    assert scrub_dek_leaks(real) == real


def test_scrub_source_provides_preamble():
    text = ("The source provides only a brief description of the "
            "interview, so I\u2019ll keep the rewrite within those "
            "stated facts rather than fill in details that aren\u2019t "
            "there. Winnie Byanyima has warned infections are rising.")
    assert "rewrite_meta" in find_dek_leaks(text)
    assert scrub_dek_leaks(text).startswith(
        "Winnie Byanyima has warned")


# ---------------------------------------------------------------------------
# #36 — size tiers + preamble validation
# ---------------------------------------------------------------------------

def test_rewrite_size_tiers():
    assert rewrite_size_tier(60) == "short"
    assert rewrite_size_tier(249) == "short"
    assert rewrite_size_tier(250) == "standard"
    assert rewrite_size_tier(799) == "standard"
    assert rewrite_size_tier(800) == "long"
    assert tier_spec("short")["words"] == "200-250"
    assert tier_spec("long")["words"] == "400-600"


def test_build_prompt_tier_shapes_brief():
    short = build_prompt("T", "source text", ["news"], tier="short")
    assert "200-250 words" in short
    assert "never pad" in short
    long_prompt = build_prompt("T", "source text", ["news"],
                               tier="long")
    assert "400-600 words" in long_prompt
    standard = build_prompt("T", "source text", ["news"])
    assert "250-400 words" in standard


def test_validate_rewrite_rejects_preamble():
    filler = ("Winnie Byanyima, the outgoing UNAIDS chief, has warned "
              "that new HIV infections are beginning to rise. " * 12)
    draft = ("The source provides only a brief description of the "
             "interview, so I\u2019ll keep the rewrite within those "
             "stated facts rather than fill in details that aren\u2019t "
             "there. " + filler)
    problems = validate_rewrite(
        title=("\u2018We\u2019re beginning to see a rise in new "
               "infections,\u2019 warns outgoing UNAIDS chief"),
        source_text="Winnie Byanyima speaks about HIV infections.",
        rewrite=draft)
    assert any("preamble" in p for p in problems)


# ---------------------------------------------------------------------------
# #25 / #56 — image alt text + keyword filenames
# ---------------------------------------------------------------------------

def test_photo_alt_text_first_sentence_only():
    assert photo_alt_text(
        "Warren Buffett speaks at the Berkshire Hathaway meeting "
        "in Omaha. He was 96 years old.") == (
        "Warren Buffett speaks at the Berkshire Hathaway meeting "
        "in Omaha.")
    assert photo_alt_text("") is None
    assert photo_alt_text(None) is None
    long = "A very long description " + ("word " * 60)
    assert photo_alt_text(long) is not None
    assert len(photo_alt_text(long)) <= 161


def test_keyword_filename_slug():
    assert keyword_filename_slug(
        "Warren Buffett dies at 96") == "warren-buffett"


def test_store_feed_image_keyword_stem(tmp_path):
    stored = store_feed_image(
        "https://ichef.bbci.co.uk/ace/standard/240/cpsprodpb/x.jpg",
        tmp_path, download=lambda url: _jpeg_bytes(1024, 576),
        keyword_slug="warren-buffett")
    assert stored is not None
    assert stored.local_path.startswith(
        "storage/images/rewrite-feed-warren-buffett-")
    assert stored.local_path.endswith(".jpg")
    assert (tmp_path / Path(stored.local_path).name).is_file()


def test_fetch_rewrite_image_alt_and_stem(tmp_path, monkeypatch):
    import backend.app.services.commons_images as commons
    import backend.app.services.openverse_images as openverse
    from backend.app.services.rewrite_images import (
        fetch_rewrite_image,
    )
    photo = commons.CommonsPhoto(
        file_title="Warren Buffett 2024.jpg",
        page_url="https://commons.wikimedia.org/wiki/File:X.jpg",
        image_url="https://upload.wikimedia.org/x.jpg",
        thumb_url=None, licence="public domain",
        credit="Photo: Someone, public domain",
        description="Warren Buffett speaks at the Berkshire "
                    "Hathaway annual meeting in Omaha.")
    monkeypatch.setattr(
        commons, "download_photo", lambda p: _jpeg_bytes(1200, 800))
    result = fetch_rewrite_image(
        title="Warren Buffett dies at 96", source_text="",
        published_at=datetime(2026, 12, 2, 12, tzinfo=timezone.utc),
        feed_image_url=None, images_dir=tmp_path,
        min_width=700,
        search_commons=lambda names, kw, pub: photo,
        search_openverse=lambda kw, title, mw=0: None)
    assert result.kind == "commons"
    assert result.credit == "Photo: Someone, public domain"
    assert result.alt_text == (
        "Warren Buffett speaks at the Berkshire Hathaway annual "
        "meeting in Omaha.")
    assert "warren-buffett" in (result.local_path or "")
    ov = openverse.OpenversePhoto(
        image_url="https://live.staticflickr.com/x.jpg",
        credit="Photo by Someone, CC BY 2.0",
        title="Warren Buffett on stage in Omaha")
    monkeypatch.setattr(
        openverse, "download_photo", lambda p: _jpeg_bytes(1200, 800))
    result = fetch_rewrite_image(
        title="Warren Buffett dies at 96", source_text="",
        published_at=datetime(2026, 12, 2, 12, tzinfo=timezone.utc),
        feed_image_url=None, images_dir=tmp_path,
        min_width=700,
        search_commons=lambda names, kw, pub: None,
        search_openverse=lambda kw, title, mw=0: ov)
    assert result.kind == "openverse"
    assert result.alt_text == "Warren Buffett on stage in Omaha"


# ---------------------------------------------------------------------------
# Scripts: purge_duplicate / fix_article_2348 / backfill
# ---------------------------------------------------------------------------

def test_purge_duplicate_groups_kim_and_buffett(tmp_path):
    module = _load_script("purge_duplicate.py")
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            src = _make_source(session, "bbc")
            base = _now_naive()
            _insert_article(session, src, KIM_TITLE,
                            "https://bbc.example/kim",
                            published_at=base - timedelta(hours=5),
                            status="published")
            _insert_article(session, src, KIM_TITLE,
                            "https://guardian.example/kim",
                            published_at=base - timedelta(hours=4),
                            status="published")
            _insert_article(session, src, BUFFETT_DEATH_1,
                            "https://bbc.example/buffett-dies",
                            published_at=base - timedelta(hours=2),
                            status="published")
            _insert_article(session, src, BUFFETT_DEATH_2,
                            "https://guardian.example/buffett-dies",
                            published_at=base - timedelta(hours=1),
                            status="published")
            _insert_article(session, src, BUFFETT_TRIBUTE,
                            "https://guardian.example/buffett-tribute",
                            published_at=base - timedelta(minutes=30),
                            status="published")
            groups = module.find_duplicate_groups(session)
            assert len(groups) == 2
            assert all(len(g["remove"]) == 1 for g in groups)
            assert all(g["keep"].published_at
                       <= g["remove"][0].published_at for g in groups)
            titles = {g["keep"].title for g in groups}
            assert titles == {KIM_TITLE, BUFFETT_DEATH_1}
    finally:
        engine.dispose()


def test_fix_article_2348_dry_and_apply(tmp_path):
    module = _load_script("fix_article_2348.py")
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            src = _make_source(session, "cnn")
            preamble = (
                "The source provides only a brief description of the "
                "interview, so I\u2019ll keep the rewrite within "
                "those stated facts rather than fill in details "
                "that aren\u2019t there.")
            body = ("Winnie Byanyima, the outgoing UNAIDS chief, has "
                    "warned that new HIV infections are beginning to "
                    "rise. " * 12)
            _insert_article(
                session, src,
                "\u2018We\u2019re beginning to see a rise in new "
                "infections,\u2019 warns outgoing UNAIDS chief",
                "https://cnn.example/unaids",
                published_at=_now_naive(), status="published",
                slug="were-beginning-to-see-a-rise-in-new-infections-"
                     "warns-outgoing-unaids-chief",
                summary="Winnie Byanyima speaks about HIV infections.",
                rewrite_status="done",
                rewrite_text=preamble + body,
                article_id=2348)
            session.commit()
        db_path = tmp_path / "test.db"
        report = module.run(db_path, SETTINGS, dry_run=True,
                            skip_extract=True)
        assert report["ok"] is True
        assert report["preamble_removed"] is True
        assert report["cleaned_dek"].startswith("Winnie Byanyima")
        assert report["below_gate"] is True
        assert report["decision_needed"] is not None
        assert "article_2348_below_gate" in report["decision_needed"]
        report = module.run(db_path, SETTINGS, dry_run=False,
                            skip_extract=True)
        assert report["ok"] is True
        with get_session(engine) as session:
            article = session.get(Article, 2348)
            assert article.rewrite_text.startswith("Winnie Byanyima")
            metadata = session.query(ArticleMetadata).filter(
                ArticleMetadata.article_id == 2348).first()
            assert (metadata.extra or {}).get(
                "needs_owner_decision", "").startswith(
                "article_2348_below_gate")
            assert (metadata.extra or {}).get(
                "preamble_stripped") is True
    finally:
        engine.dispose()


def test_backfill_reports_no_invented_values(tmp_path):
    module = _load_script("backfill_image_credits_alts.py")
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            src = _make_source(session, "bbc")
            base = _now_naive()
            _insert_article(session, src, "Openverse story",
                            "https://bbc.example/ov",
                            published_at=base, status="published",
                            rewrite_status="done")
            article = session.query(Article).filter(
                Article.title == "Openverse story").first()
            article.rewrite_image_kind = "openverse"
            article.rewrite_image_credit = "Photo by Someone, CC BY"
            _insert_article(session, src, "Feed story",
                            "https://bbc.example/feed",
                            published_at=base, status="published",
                            rewrite_status="done")
            feed = session.query(Article).filter(
                Article.title == "Feed story").first()
            feed.rewrite_image_kind = "feed"
            session.commit()
        report = module.run(tmp_path / "test.db", SETTINGS,
                            dry_run=True)
        assert report["published_total"] == 2
        assert report["free_source_total"] == 1
        assert report["free_source_credited"] == 1
        assert report["credit_null_no_record"] == 1
        assert report["credit_filled_from_image_rows"] == 0
        assert report["credit_present_via_hero_image_row"] == 0
        assert report["alt_filled"] == 0
        assert report["alt_null_no_record"] == 2
    finally:
        engine.dispose()
