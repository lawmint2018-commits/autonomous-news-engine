"""Phase 15 tests — React frontend data bridge (newsroom.json).

Test IDs (T15.x) match the Phase 15 report table. All tests are
local: no network calls; every database is a tmp file (migrated
with 0001–0008); image files are Pillow-generated fixtures.

The bridge is the honesty boundary between the engine and the
React app: every story in ``data/newsroom.json`` must be a real
published article, with real absolute times, real text, a real
stored photo and the real original publisher as author — and
nothing fictional or invented may ever appear in it.
"""

import json
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime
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
from backend.app.services import publishing_engine as pub
from backend.app.services.article_discovery import make_slug
from backend.app.services.fingerprints import exact_fingerprint
from backend.app.services.source_manager import add_source
from backend.app.sitegen.build import SiteGateError, build_site
from backend.app.sitegen.newsroom import (
    _SAMPLE_STRINGS,
    build_newsroom,
    map_section,
    verify_newsroom,
)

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
    """Exactly n words of plain text."""
    return ("word " * n).strip()


def _make_article(session, source, title, url, *, content_mode="B",
                  status="extracted", body=None, summary=None,
                  published_at=None):
    article = Article(
        source_id=source.id, canonical_url=url, normalized_url=url,
        original_url=url, slug=make_slug(title, url), title=title,
        fingerprint=exact_fingerprint(url, title),
        public_id=uuid.uuid4().hex,
        processing_status=status, content_mode=content_mode,
        summary=summary, body_text=body,
        word_count=len((body or "").split()),
        published_at=published_at,
        permission_full_text=bool(source.permission_full_text),
        permission_images=bool(source.permission_images))
    session.add(article)
    session.flush()
    session.add(ArticleMetadata(article_id=article.id))
    session.flush()
    return article


def _set_mode_c(session, article, status, summary_text=None):
    article.extraction_evidence = {"summary_status": status}
    metadata = session.query(ArticleMetadata).filter(
        ArticleMetadata.article_id == article.id).first()
    extra = dict(metadata.extra or {})
    extra["summary_status"] = status
    if summary_text is not None:
        extra["independent_summary"] = summary_text
    metadata.extra = extra
    session.flush()


def _make_image(session, article, url, width, height,
                local_path=None, credits=None):
    image = Image(url=url, width=width, height=height,
                  permission_status="public_domain",
                  local_path=local_path, credits=credits,
                  source_id=article.source_id)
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


def _publish_committed(db_path, article_id):
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            article = session.get(Article, article_id)
            source = session.get(Source, article.source_id)
            return pub.publish_article(article, source, session,
                                       site_root=SITE_URL,
                                       settings=SETTINGS)
    finally:
        engine.dispose()


def _mode_a_dict(slug="story-one", **overrides):
    """A fabricated loaded-dict for one Mode A article (as
    :func:`_load_published` returns)."""
    article = {
        "id": 1,
        "title": "Story one",
        "slug": slug,
        "mode": "A",
        "summary": "A short dek.",
        "body_text": ("First paragraph of the story. It sets the scene.\n"
                      "Second paragraph with detail. It adds context.\n"
                      "Third paragraph continues. It wraps up the background. "
                      + _words(250)),
        "independent_summary": None,
        "published_at": datetime(2026, 11, 28, 9, 0, 0),
        "original_published_at": None,
        "discovered_at": datetime(2026, 11, 28, 9, 0, 0),
        "original_url": "https://example.com/story-one",
        "category": "world",
        "source_name": "BBC News",
        "source_site_url": "https://www.bbc.com",
        "image": {"local_path": "storage/images/aaa.jpg",
                  "width": 1200, "height": 675,
                  "credits": "Photo: Staff photographer"},
    }
    article.update(overrides)
    return article


def _copied():
    return {"storage/images/aaa.jpg": "images/aaa.jpg"}


def _clean_newsroom(article=None):
    """A newsroom dict for one compliant Mode A article."""
    article = article or _mode_a_dict()
    return build_newsroom([article], _copied())


# ---------------------------------------------------------------------------
# T15.1 — shape: the exact keys api.js expects, nothing invented
# ---------------------------------------------------------------------------

def test_t15_1_newsroom_shape():
    newsroom = _clean_newsroom()
    assert set(newsroom) == {"authors", "stories", "live", "liveQueued",
                             "ticker"}
    assert "markets" not in newsroom
    assert "mostRead" not in newsroom
    assert len(newsroom["stories"]) == 1
    story = newsroom["stories"][0]
    assert set(story) == {"id", "section", "topics", "major", "title", "dek",
                          "author", "mode", "published", "readMins", "summary",
                          "body", "image", "imageThumb", "imageWidth",
                          "imageHeight", "thumbWidth", "imageAlt", "imageCredit",
                          "live"}
    assert "reads" not in story
    assert "minsAgo" not in story
    assert "minsAgo" not in json.dumps(newsroom)
    assert story["live"] is False  # no live-blog concept in the engine
    assert newsroom["liveQueued"] == []
    assert newsroom["authors"] == {
        "usnews7-newsroom": {"name": "USNews7 Newsroom", "role": "Newsroom",
                             "bio": "Written by the USNews7 newsroom."}}


# ---------------------------------------------------------------------------
# T15.2 — section mapping
# ---------------------------------------------------------------------------

def test_t15_2_section_mapping():
    # The legacy category -> section map (newsroom.map_section): the
    # classifier's sections are the sections now, so politics, health
    # and sports map to themselves — the old politics->us and
    # health->science exceptions (and the European Parliament
    # politics->world exception) are gone.
    assert map_section("world", "BBC News") == "world"
    assert map_section("business", "X") == "business"
    assert map_section("science", "X") == "science"
    assert map_section("technology", "X") == "tech"
    assert map_section("health", "WHO") == "health"
    assert map_section("politics", "White House") == "politics"
    assert map_section("politics", "Politico") == "politics"
    assert map_section("politics", "European Parliament News") == "politics"
    assert map_section("sports", "X") == "sports"
    assert map_section("general", "X") == "world"  # unknown -> world
    assert map_section(None, "X") == "world"
    assert map_section("", "X") == "world"


# ---------------------------------------------------------------------------
# T15.3 — Mode A: paragraphs, key points, readMins, absolute time
# ---------------------------------------------------------------------------

def test_t15_3_mode_a_body_key_points_read_mins():
    newsroom = _clean_newsroom()
    story = newsroom["stories"][0]
    assert story["body"] == [
        "First paragraph of the story. It sets the scene.",
        "Second paragraph with detail. It adds context.",
        "Third paragraph continues. It wraps up the background. "
        + _words(250)]
    assert story["summary"] == [
        "First paragraph of the story.",
        "Second paragraph with detail.",
        "Third paragraph continues."]
    # 274 words -> round(274 / 200) = 1.
    assert story["readMins"] == 1
    assert story["published"] == "2026-11-28T09:00:00Z"
    assert story["dek"] == "A short dek."
    assert story["section"] == "world"
    assert story["image"] == "/images/aaa.jpg"
    assert story["imageWidth"] == 1200
    assert story["imageThumb"] is None  # no thumbnail in the copied map
    assert story["thumbWidth"] is None
    assert story["imageAlt"] == "Story one"
    assert story["imageCredit"] == "Photo: Staff photographer"
    assert story["mode"] == "A"
    assert "origin" not in story
    assert story["author"] == "usnews7-newsroom"


def test_t15_3b_read_mins_scales_with_real_word_count():
    long_body = ("Lead paragraph here. It opens the story.\n"
                 + _words(450))
    newsroom = build_newsroom(
        [_mode_a_dict(body_text=long_body)], _copied())
    # 457 words -> round(457 / 200) = 2.
    assert newsroom["stories"][0]["readMins"] == 2
    short = build_newsroom(
        [_mode_a_dict(body_text="Short body. " + _words(30))], _copied())
    assert short["stories"][0]["readMins"] == 1  # never 0


# ---------------------------------------------------------------------------
# T15.4 — Mode C: headings become subheads, key points from sections
# ---------------------------------------------------------------------------

_MODE_C_TEXT = (
    "On 27 November 2026, the council approved the plan.\n\n"
    "What happened.\n\n"
    "The council voted 9 to 2 in favour of the new transit plan after "
    "a three-hour debate. The mayor said the plan would cut congestion.\n\n"
    "Further detail.\n\n"
    "The plan funds 40 new buses and a tram extension. Construction "
    "starts in March. " + _words(200) + "\n\n"
    "Background.\n\n"
    "The city has debated transit funding for a decade. Previous "
    "proposals failed in 2019 and 2023.\n\n"
    "What happens next.\n\n"
    "The council publishes the full timetable in January.\n\n"
    "The full account remains with Source wire, the original publisher "
    "of the story.")


def test_t15_4_mode_c_headings_key_points():
    article = _mode_a_dict(
        slug="wire-story", mode="C", title="Wire story",
        summary="Feed description.", body_text=None,
        independent_summary=_MODE_C_TEXT,
        source_name="Source wire",
        published_at=datetime(2026, 11, 29, 8, 0, 0),
        original_published_at=None,
        discovered_at=datetime(2026, 11, 29, 8, 0, 0))
    newsroom = build_newsroom([article], _copied())
    story = newsroom["stories"][0]
    # Headings are subhead blocks (trailing period dropped); the
    # lead paragraph and the closing attribution stay plain text;
    # no pull-quote blocks are ever emitted.
    assert {"type": "h", "text": "What happened"} in story["body"]
    assert {"type": "h", "text": "Further detail"} in story["body"]
    assert {"type": "h", "text": "Background"} in story["body"]
    assert {"type": "h", "text": "What happens next"} in story["body"]
    assert not any(isinstance(b, dict) and b.get("type") == "quote"
                   for b in story["body"])
    assert story["body"][0] == (
        "On 27 November 2026, the council approved the plan.")
    assert story["body"][-1] == (
        "The full account remains with Source wire, the original "
        "publisher of the story.")
    # Key points: first sentences of the headed sections, verbatim.
    assert story["summary"] == [
        "The council voted 9 to 2 in favour of the new transit plan "
        "after a three-hour debate.",
        "The plan funds 40 new buses and a tram extension.",
        "The city has debated transit funding for a decade."]
    assert story["mode"] == "C"
    assert "origin" not in story
    assert story["dek"] == "Feed description."


# ---------------------------------------------------------------------------
# T15.5 — verify_newsroom catches every failure class
# ---------------------------------------------------------------------------

def test_t15_5_verify_newsroom_clean():
    article = _mode_a_dict()
    assert verify_newsroom(_clean_newsroom(article), [article],
                           SETTINGS, _copied()) == []


def test_t15_5b_verify_newsroom_missing_story():
    article = _mode_a_dict()
    offenders = verify_newsroom(
        {"authors": {}, "stories": [], "live": [], "liveQueued": [],
         "ticker": []}, [article], SETTINGS, _copied())
    assert len(offenders) == 1
    assert offenders[0]["slug"] == "story-one"
    assert any("not in newsroom.json" in m
               for m in offenders[0]["missing"])


def test_t15_5c_verify_newsroom_short_body_and_bad_image():
    article = _mode_a_dict()
    newsroom = _clean_newsroom(article)
    # Truncate the shipped body below the 200-word floor.
    newsroom["stories"][0]["body"] = ["Too short."]
    offenders = verify_newsroom(newsroom, [article], SETTINGS, _copied())
    assert any("body" in m for o in offenders for m in o["missing"])
    # Point the image at a file that was never copied.
    newsroom = _clean_newsroom(article)
    newsroom["stories"][0]["image"] = "/images/never-copied.jpg"
    offenders = verify_newsroom(newsroom, [article], SETTINGS, _copied())
    assert any("image" in m for o in offenders for m in o["missing"])
    # Sub-HD image width.
    newsroom = _clean_newsroom(article)
    newsroom["stories"][0]["imageWidth"] = 800
    offenders = verify_newsroom(newsroom, [article], SETTINGS, _copied())
    assert any("image" in m for o in offenders for m in o["missing"])


def test_t15_5d_verify_newsroom_extra_story_and_sample_strings():
    article = _mode_a_dict()
    newsroom = _clean_newsroom(article)
    newsroom["stories"].append(
        {"id": "ghost-story", "title": "Ghost", "dek": "Ghost dek.",
         "published": "2026-11-28T09:00:00Z",
         "body": [_words(250)], "image": "/images/aaa.jpg",
         "imageWidth": 1200})
    offenders = verify_newsroom(newsroom, [article], SETTINGS, _copied())
    assert any(o["slug"] == "ghost-story"
               and any("not a published article" in m
                       for m in o["missing"]) for o in offenders)
    # A sample-content string anywhere in the JSON fails the gate.
    for sample in _SAMPLE_STRINGS:
        newsroom = _clean_newsroom(article)
        newsroom["stories"][0]["dek"] = f"About {sample} today."
        offenders = verify_newsroom(newsroom, [article], SETTINGS,
                                    _copied())
        assert any(sample in m for o in offenders for m in o["missing"]), sample
    # Invented-data keys fail the gate.
    newsroom = _clean_newsroom(article)
    newsroom["markets"] = []
    offenders = verify_newsroom(newsroom, [article], SETTINGS, _copied())
    assert any("markets" in m for o in offenders for m in o["missing"])
    newsroom = _clean_newsroom(article)
    newsroom["stories"][0]["reads"] = 12345
    offenders = verify_newsroom(newsroom, [article], SETTINGS, _copied())
    assert any("reads" in m for o in offenders for m in o["missing"])


# ---------------------------------------------------------------------------
# T15.6 — build_site end-to-end: newsroom + redirects + thumbnails
# ---------------------------------------------------------------------------

def _publish_two_with_thumb(db_path, tmp_path):
    """Two Mode A articles, both published, the first hero WITH a
    400px thumbnail sibling on disk, the second hero WITHOUT one.
    Returns (stats, out_dir). (Mode C has no place here since the
    owner decision of 2026-11-30: summaries are dropped and can
    never publish.)"""
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    hero_a = _make_jpeg(images_dir / "hero-a.jpg", 1200, 675)
    _make_jpeg(images_dir / "hero-a-thumb.jpg", 400, 225)
    hero_c = _make_jpeg(images_dir / "hero-c.jpg", 1200, 675)
    with _session(db_path) as session:
        gov = _make_source(session, "gov", full_text=True, images=True)
        mode_a = _make_article(
            session, gov, "Government announces new climate plan",
            "https://example.com/gov/climate", content_mode="A",
            body="First paragraph of the climate story. It sets the scene.\n"
                 "Second paragraph with more detail. " + _words(250),
            summary="A short dek for the story.",
            published_at=datetime(2026, 12, 1, 8, 0, 0))
        _make_image(session, mode_a, "https://example.com/img.jpg",
                    1200, 675, local_path=str(hero_a),
                    credits="Government Photo Service")
        wire = _make_source(session, "wire",
                            category="world")
        second = _make_article(
            session, wire, "Wire story with summary ready",
            "https://example.com/wire/ready", content_mode="A",
            body="First paragraph of the wire story. It sets the scene.\n"
                 "Second paragraph with more detail. " + _words(250),
            summary="Feed description.",
            published_at=datetime(2026, 12, 1, 9, 0, 0))
        _make_image(session, second, "https://example.com/wire/ready.jpg",
                    1200, 675, local_path=str(hero_c))
    assert _publish_committed(db_path, mode_a.id)["status"] == "published"
    assert _publish_committed(db_path, second.id)["status"] == "published"
    out_dir = tmp_path / "dist"
    stats = build_site(db_path, out_dir, site_url=SITE_URL, brand="USNews7",
                       settings=SETTINGS)
    return stats, out_dir


def test_t15_6_build_writes_newsroom_redirects_and_thumbs(tmp_path):
    db_path = _migrated_db(tmp_path)
    stats, out_dir = _publish_two_with_thumb(db_path, tmp_path)
    assert stats["articles"] == 2
    assert stats["newsroom_stories"] == 2
    newsroom = json.loads(
        (out_dir / "data" / "newsroom.json").read_text(encoding="utf-8"))
    assert [s["id"] for s in newsroom["stories"]] == [
        "wire-story-with-summary-ready",  # 29 Nov: newest first
        "government-announces-new-climate-plan"]
    # First hero HAS a measured thumbnail; the second hero does not
    # (no -thumb sibling on disk).
    mode_a = newsroom["stories"][1]
    assert mode_a["image"] == "/images/hero-a.jpg"
    assert mode_a["imageThumb"] == "/images/hero-a-thumb.jpg"
    assert mode_a["thumbWidth"] == 400  # measured, never guessed
    assert (out_dir / "images" / "hero-a-thumb.jpg").is_file()
    second = newsroom["stories"][0]
    assert second["image"] == "/images/hero-c.jpg"
    assert second["imageThumb"] is None
    assert second["thumbWidth"] is None
    # Full static article pages for every published article (P0
    # indexing fix, 2026-12-01) + a 301 for the legacy category URL
    # (Fix #63, CANON-301: real HTTP 301 in _redirects, not a
    # meta-refresh page pointing at a SPA hash fragment).
    for slug in ("government-announces-new-climate-plan",
                 "wire-story-with-summary-ready"):
        page = (out_dir / "article" / slug / "index.html").read_text(
            encoding="utf-8")
        assert "http-equiv=\"refresh\"" not in page
        assert (f'<link rel="canonical" href="{SITE_URL}/article/{slug}/">'
                in page)
        # Design/layout L-12: the reader dock is real
        # client-side tools now, not a link to the SPA anchor.
        assert 'data-dock-action="share"' in page
        assert 'href="/#story-' not in page
        assert "<script type=\"application/ld+json\">" in page
        assert '"@type": "NewsArticle"' in page
    assert "First paragraph of the climate story." in (
        out_dir / "article" / "government-announces-new-climate-plan"
        / "index.html").read_text(encoding="utf-8")
    assert "First paragraph of the wire story." in (
        out_dir / "article" / "wire-story-with-summary-ready"
        / "index.html").read_text(encoding="utf-8")
    redirects = (out_dir / "_redirects").read_text(encoding="utf-8")
    assert "/category/world /world/ 301" in redirects
    assert "/category/world/ /world/ 301" in redirects
    assert not (out_dir / "category").exists()
    # Live updates + ticker: freshest headlines, absolute times.
    assert len(newsroom["live"]) == 2
    assert newsroom["live"][0]["key"] is True
    assert newsroom["live"][1]["key"] is False
    assert newsroom["live"][0]["at"] == "2026-12-01T09:00:00Z"
    assert newsroom["ticker"][0]["story"] == "wire-story-with-summary-ready"
    # Phase 40 (E3): sitegen DOES write the pre-rendered homepage
    # now (both stories, titles + links in the raw HTML); the
    # stylesheet still comes from the SPA build. Sitemap has no
    # categories.
    home = (out_dir / "index.html").read_text(encoding="utf-8")
    assert "Government announces new climate plan" in home
    # Design/layout L-13: the homepage carries major Politics /
    # US / war news only. The wire story is major but none of
    # those, so it leaves the homepage — it still lives on its
    # section page.
    assert "Wire story with summary ready" not in home
    wire_section = next(
        s["section"] for s in newsroom["stories"]
        if s["id"] == "wire-story-with-summary-ready")
    assert "Wire story with summary ready" in (
        out_dir / wire_section / "index.html").read_text(
            encoding="utf-8")
    assert "/article/government-announces-new-climate-plan/" in home
    assert "/article/wire-story-with-summary-ready/" not in home
    assert not (out_dir / "styles.css").is_file()
    sitemap = ET.parse(str(out_dir / "sitemap.xml"))
    locs = [el.text for el in sitemap.getroot().iter(
        "{http://www.sitemaps.org/schemas/sitemap/0.9}loc")]
    # Phase 30 (E6): the non-empty section pages are in the sitemap
    # too (world for the wire story, politics for the climate story,
    # in SECTION_ORDER). The 5 trust pages (Fix #60) come last.
    assert locs == [f"{SITE_URL}/",
                    f"{SITE_URL}/article/wire-story-with-summary-ready/",
                    f"{SITE_URL}/article/government-announces-new-climate-plan/",
                    f"{SITE_URL}/world/",
                    f"{SITE_URL}/politics/",
                    f"{SITE_URL}/about/",
                    f"{SITE_URL}/newsroom/",
                    f"{SITE_URL}/contact/",
                    f"{SITE_URL}/corrections/",
                    f"{SITE_URL}/privacy/"]


def test_t15_6b_build_excludes_story_with_missing_image_file(tmp_path):
    # An article whose image file is missing on disk: since
    # 2026-11-30 the deploy gate excludes it (logged, listed under
    # gate_excluded) and builds the rest, instead of failing the
    # whole build — one bad article used to freeze the live site.
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "gov", full_text=True, images=True)
        article = _make_article(
            session, source, "Story with missing image file",
            "https://example.com/gov/missing", content_mode="A",
            status="published", body=_words(300))
        _make_image(session, article, "https://example.com/gov/missing.jpg",
                    1200, 675,
                    local_path=str(tmp_path / "images" / "gone.jpg"))
    out_dir = tmp_path / "dist"
    stats = build_site(db_path, out_dir, site_url=SITE_URL, brand="USNews7",
                       settings=SETTINGS)
    assert stats["gate_excluded"] == ["story-with-missing-image-file"]
    newsroom = json.loads(
        (out_dir / "data" / "newsroom.json").read_text(encoding="utf-8"))
    assert newsroom["stories"] == []


# ---------------------------------------------------------------------------
# T15.7 — 404.html is self-contained (no stylesheet dependency)
# ---------------------------------------------------------------------------

def test_t15_7_404_self_contained(tmp_path):
    db_path = _migrated_db(tmp_path)
    out_dir = tmp_path / "dist"
    build_site(db_path, out_dir, site_url=SITE_URL, brand="USNews7",
               settings=SETTINGS)
    text = (out_dir / "404.html").read_text(encoding="utf-8")
    assert "Page not found" in text
    assert "does not exist or has been removed" in text
    assert "Read the latest news" in text
    assert 'href="/"' in text
    assert "styles.css" not in text  # no stylesheet dependency
    assert "<link" not in text  # no external resources at all
    assert "<svg" in text and "E0182D" in text  # the red 7 mark, inlined
    # The only scripts are the GA4 pair (2026-12-03): async
    # analytics — the page renders identically with JS disabled,
    # so the self-contained intent stands.
    assert text.count("<script") == 2
    assert "googletagmanager.com/gtag/js?id=G-L5SN3RPDP7" in text
    assert "gtag('config', 'G-L5SN3RPDP7')" in text


# ---------------------------------------------------------------------------
# T15.8 — no sample/fictional strings anywhere in a built site
# ---------------------------------------------------------------------------

def test_t15_8_no_sample_strings_in_built_site(tmp_path):
    db_path = _migrated_db(tmp_path)
    _, out_dir = _publish_two_with_thumb(db_path, tmp_path)
    forbidden = [s.lower() for s in _SAMPLE_STRINGS] + [
        "most read", "fictional", "sample story"]
    for path in sorted(out_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() in {
                ".jpg", ".jpeg", ".png",
                # Phase 41 (T-08): the shipped webfonts are binary
                # woff2, like the images — not text to scan.
                ".woff", ".woff2"}:
            continue
        text = path.read_text(encoding="utf-8", errors="strict").lower()
        for needle in forbidden:
            assert needle not in text, f"{needle!r} in {path.relative_to(out_dir)}"


# ---------------------------------------------------------------------------
# T15.9 — live/ticker derivation from the freshest real articles
# ---------------------------------------------------------------------------

def test_t15_9_live_and_ticker_from_freshest(tmp_path):
    articles = []
    for i in range(10):
        articles.append(_mode_a_dict(
            slug=f"story-{i}", title=f"Story {i}",
            published_at=datetime(2026, 11, 20 + (i % 9), 8 + i, 0, 0),
            original_published_at=None,
            discovered_at=datetime(2026, 11, 20, 8, 0, 0)))
    # Newest first, as _load_published returns.
    articles.sort(key=lambda a: a["published_at"], reverse=True)
    newsroom = build_newsroom(articles, _copied())
    assert len(newsroom["live"]) == 7
    assert len(newsroom["ticker"]) == 5
    assert newsroom["live"][0]["key"] is True
    assert all(item["key"] is False for item in newsroom["live"][1:])
    assert newsroom["live"][0]["text"] == newsroom["stories"][0]["title"]
    assert newsroom["live"][0]["at"] == newsroom["stories"][0]["published"]
    assert newsroom["ticker"][0]["story"] == newsroom["stories"][0]["id"]
    # Every live update links to its article page (owner order
    # 2026-11-30: Latest updates items must be clickable).
    assert all(item["story"] == story["id"]
               for item, story in zip(newsroom["live"],
                                      newsroom["stories"]))
    # Absolute times only — nothing derived from a stale offset.
    dumped = json.dumps(newsroom)
    assert "minsAgo" not in dumped
    for item in newsroom["live"]:
        assert item["at"].endswith("Z")


# ---------------------------------------------------------------------------
# T15.10 — dek fallback + dateless article is skipped (gate catches it)
# ---------------------------------------------------------------------------

def test_t15_10_dek_falls_back_to_first_sentence():
    article = _mode_a_dict(summary="", body_text=(
        "Opening sentence of the story. Second sentence here.\n"
        "Another paragraph. " + _words(250)))
    newsroom = build_newsroom([article], _copied())
    assert newsroom["stories"][0]["dek"] == "Opening sentence of the story."


def test_t15_10b_dateless_article_skipped_and_flagged():
    article = _mode_a_dict(published_at=None, original_published_at=None,
                           discovered_at=None)
    newsroom = build_newsroom([article], _copied())
    assert newsroom["stories"] == []
    offenders = verify_newsroom(newsroom, [article], SETTINGS, _copied())
    assert len(offenders) == 1
    assert any("not in newsroom.json" in m
               for m in offenders[0]["missing"])
