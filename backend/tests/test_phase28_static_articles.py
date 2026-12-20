"""Phase 28 tests — P0 indexing fix: real static article pages.

Test IDs (T28.x) match the Phase 28 report table. Owner order
2026-12-01 16:57 PKT: serve real static article HTML at
``/article/<slug>/`` — the old meta-refresh stub (which sent
crawlers to ``/#story-<slug>``) made every article URL a 615-byte
redirect and blocked indexing (Search Console "Redirect error").

All tests are local: no network calls; every database is a tmp
file (migrated with 0001–0008); image files are Pillow-generated
fixtures. Tests go through the GENERATED FILES
(``out_dir/article/<slug>/index.html``) via :func:`build_site` —
they do not depend on any internal renderer name.

These tests were written TDD: they FAIL against the pre-fix
build (redirect stubs) and PASS once the static article pages
land.
"""

import json
import re
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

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
from backend.app.sitegen.build import build_site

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


# ---------------------------------------------------------------------------
# Fixture: three published Mode A articles, three different sections,
# each with a hero image and distinctive body paragraphs. The third
# names both sides of the Ukraine vs Russia war topic, so a topic
# redirect is exercised too.
# ---------------------------------------------------------------------------

_CLIMATE_BODY = (
    "Climate marker alpha: the government unveiled its new climate "
    "plan on Monday, promising steep emissions cuts.\n"
    "Climate marker beta: the plan funds forty new wind farms and a "
    "national grid upgrade over the next decade. " + _words(250) + "\n"
    "Climate marker gamma: ministers said the first projects would "
    "break ground within a year.")

_SENATE_BODY = (
    "Senate marker alpha: the chamber passed the infrastructure "
    "bill by a wide margin after weeks of negotiation.\n"
    "Senate marker beta: the bill sets aside funds for bridges, "
    "roads and rural broadband across fifty states. " + _words(250))

_CEASEFIRE_BODY = (
    "Ceasefire marker alpha: Ukraine and Russia agreed to open "
    "ceasefire talks, officials from both sides confirmed.\n"
    "Ceasefire marker beta: mediators said the first round would "
    "cover prisoner exchanges and a halt to strikes on energy "
    "infrastructure. " + _words(250))


def _publish_three(tmp_path):
    """Build a DB with three published articles and run build_site.
    Returns (stats, out_dir, slugs)."""
    db_path = _migrated_db(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    hero_a = _make_jpeg(images_dir / "hero-a.jpg", 1200, 675)
    _make_jpeg(images_dir / "hero-a-thumb.jpg", 400, 225)
    hero_b = _make_jpeg(images_dir / "hero-b.jpg", 1200, 675)
    hero_c = _make_jpeg(images_dir / "hero-c.jpg", 1200, 675)
    with _session(db_path) as session:
        gov = _make_source(session, "gov", full_text=True, images=True)
        climate = _make_article(
            session, gov, "Government announces new climate plan",
            "https://example.com/gov/climate", content_mode="A",
            body=_CLIMATE_BODY, summary="A short dek for the story.",
            published_at=datetime(2026, 12, 1, 8, 0, 0))
        _make_image(session, climate, "https://example.com/img.jpg",
                    1200, 675, local_path=str(hero_a),
                    credits="Government Photo Service")
        senate_src = _make_source(session, "senate", full_text=True,
                                  images=True, category="politics")
        senate = _make_article(
            session, senate_src, "Senate passes infrastructure bill",
            "https://example.com/senate/bill", content_mode="A",
            body=_SENATE_BODY, summary="Senate dek.",
            published_at=datetime(2026, 12, 1, 9, 0, 0))
        _make_image(session, senate, "https://example.com/senate.jpg",
                    1200, 675, local_path=str(hero_b))
        wire = _make_source(session, "wire", full_text=True, images=True,
                            category="world")
        ceasefire = _make_article(
            session, wire, "Ukraine and Russia agree ceasefire talks",
            "https://example.com/wire/ceasefire", content_mode="A",
            body=_CEASEFIRE_BODY, summary="Ceasefire dek.",
            published_at=datetime(2026, 12, 1, 10, 0, 0))
        _make_image(session, ceasefire,
                    "https://example.com/wire/ceasefire.jpg",
                    1200, 675, local_path=str(hero_c))
    for article_id in (climate.id, senate.id, ceasefire.id):
        assert _publish_committed(db_path, article_id)["status"] == \
            "published"
    out_dir = tmp_path / "dist"
    stats = build_site(db_path, out_dir, site_url=SITE_URL, brand="USNews7",
                       settings=SETTINGS)
    slugs = ("government-announces-new-climate-plan",
             "senate-passes-infrastructure-bill",
             "ukraine-and-russia-agree-ceasefire-talks")
    return stats, out_dir, slugs


def _article_page(out_dir, slug):
    return (out_dir / "article" / slug / "index.html").read_text(
        encoding="utf-8")


def _json_ld(page):
    """Parse the page's application/ld+json block as JSON."""
    match = re.search(
        r'<script type="application/ld\+json">\s*(.*?)\s*</script>',
        page, re.DOTALL)
    assert match is not None, "no JSON-LD script block on the page"
    return json.loads(match.group(1))


def _ld_url(value):
    """URL carried by a JSON-LD value: a plain string, or an object
    with ``@id`` (WebPage) / ``url`` (ImageObject)."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return value.get("@id") or value.get("url")
    return None


def _og(page, prop):
    match = re.search(
        r'<meta property="%s" content="([^"]*)">' % re.escape(prop), page)
    assert match is not None, f"missing og tag: {prop}"
    return match.group(1)


# ---------------------------------------------------------------------------
# T28.1 — the article page carries the FULL body, not an excerpt
# ---------------------------------------------------------------------------

def test_t28_1_article_page_has_full_body(tmp_path):
    stats, out_dir, slugs = _publish_three(tmp_path)
    assert stats["articles"] == 3
    bodies = {
        slugs[0]: ["Climate marker alpha", "Climate marker beta",
                   "Climate marker gamma"],
        slugs[1]: ["Senate marker alpha", "Senate marker beta"],
        slugs[2]: ["Ceasefire marker alpha", "Ceasefire marker beta"],
    }
    for slug, markers in bodies.items():
        page = _article_page(out_dir, slug)
        for marker in markers:
            assert marker in page, f"{marker!r} missing from {slug}"
        # Every paragraph of the shipped body is on the page: the
        # page must not be an excerpt or a summary.
        assert "word word word" in page


def test_t28_1b_article_body_matches_newsroom_body(tmp_path):
    """The static page renders the same full body the SPA ships —
    no truncation, no second source of truth."""
    _, out_dir, slugs = _publish_three(tmp_path)
    newsroom = json.loads(
        (out_dir / "data" / "newsroom.json").read_text(encoding="utf-8"))
    stories = {s["id"]: s for s in newsroom["stories"]}
    assert len(stories) == 3
    for slug in slugs:
        story = stories[slug]
        page = _article_page(out_dir, slug)
        paragraphs = [b for b in story["body"] if isinstance(b, str)]
        assert len(paragraphs) >= 2
        for paragraph in paragraphs:
            # First 60 chars of each shipped paragraph must appear
            # verbatim on the static page.
            assert paragraph[:60] in page, (
                f"paragraph {paragraph[:40]!r} missing from {slug}")


# ---------------------------------------------------------------------------
# T28.2 — self-canonical, no meta-refresh, no fragment canonical
# ---------------------------------------------------------------------------

def test_t28_2_self_canonical_no_refresh_no_fragment(tmp_path):
    _, out_dir, slugs = _publish_three(tmp_path)
    for slug in slugs:
        page = _article_page(out_dir, slug)
        canonical = f"{SITE_URL}/article/{slug}/"
        assert (f'<link rel="canonical" href="{canonical}">'
                in page), f"self-canonical missing for {slug}"
        assert "http-equiv=\"refresh\"" not in page
        assert "url=/#story-" not in page
        # No canonical may point at a fragment route.
        match = re.search(r'<link rel="canonical" href="([^"]*)">', page)
        assert match is not None
        assert "#" not in match.group(1), (
            f"fragment canonical for {slug}: {match.group(1)}")
        assert match.group(1) == canonical


# ---------------------------------------------------------------------------
# T28.3 — valid NewsArticle JSON-LD
# ---------------------------------------------------------------------------

def test_t28_3_news_article_json_ld(tmp_path):
    _, out_dir, slugs = _publish_three(tmp_path)
    expected_dates = {
        slugs[0]: "2026-12-01T08:00:00Z",
        slugs[1]: "2026-12-01T09:00:00Z",
        slugs[2]: "2026-12-01T10:00:00Z",
    }
    expected_titles = {
        slugs[0]: "Government announces new climate plan",
        slugs[1]: "Senate passes infrastructure bill",
        slugs[2]: "Ukraine and Russia agree ceasefire talks",
    }
    heroes = {
        slugs[0]: "hero-a.jpg",
        slugs[1]: "hero-b.jpg",
        slugs[2]: "hero-c.jpg",
    }
    for slug in slugs:
        data = _json_ld(_article_page(out_dir, slug))
        assert data["@context"] == "https://schema.org"
        assert data["@type"] == "NewsArticle"
        assert data["headline"] == expected_titles[slug]
        assert data["datePublished"] == expected_dates[slug]
        assert _ld_url(data["mainEntityOfPage"]) == (
            f"{SITE_URL}/article/{slug}/")
        assert data["author"]["name"] == "USNews7 Newsroom"
        assert data["publisher"]["name"] == "USNews7"
        assert data["publisher"]["url"] == SITE_URL
        assert _ld_url(data["image"]) == (
            f"{SITE_URL}/images/{heroes[slug]}")
        # When the image is an ImageObject, its measured size must
        # match the stored hero (1200x675), never a guess.
        if isinstance(data["image"], dict):
            assert data["image"]["@type"] == "ImageObject"
            assert data["image"]["width"] == 1200
            assert data["image"]["height"] == 675
        # The JSON-LD must be real JSON (parsed above), not a
        # hand-built string with a broken structure.
        assert isinstance(data, dict)


def test_t28_3b_json_ld_date_matches_visible_time(tmp_path):
    _, out_dir, slugs = _publish_three(tmp_path)
    page = _article_page(out_dir, slugs[0])
    data = _json_ld(page)
    assert (f'<time datetime="{data["datePublished"]}">' in page)


# ---------------------------------------------------------------------------
# T28.4 — Open Graph tags (article)
# ---------------------------------------------------------------------------

def test_t28_4_open_graph_tags(tmp_path):
    _, out_dir, slugs = _publish_three(tmp_path)
    for slug in slugs:
        page = _article_page(out_dir, slug)
        assert _og(page, "og:type") == "article"
        assert _og(page, "og:title")  # non-empty
        assert _og(page, "og:description")  # non-empty
        assert _og(page, "og:url") == f"{SITE_URL}/article/{slug}/"
        assert _og(page, "og:image").startswith(SITE_URL + "/images/")
        assert _og(page, "article:published_time").endswith("Z")
        assert _og(page, "article:published_time") == (
            _json_ld(page)["datePublished"])


# ---------------------------------------------------------------------------
# T28.5 — hero image present on the page and on disk
# ---------------------------------------------------------------------------

def test_t28_5_hero_image_present(tmp_path):
    _, out_dir, slugs = _publish_three(tmp_path)
    heroes = {
        slugs[0]: "hero-a.jpg",
        slugs[1]: "hero-b.jpg",
        slugs[2]: "hero-c.jpg",
    }
    for slug, filename in heroes.items():
        page = _article_page(out_dir, slug)
        assert f'<img src="/images/{filename}"' in page, (
            f"hero img tag missing for {slug}")
        assert (out_dir / "images" / filename).is_file()
        # The og:image and JSON-LD image must be the same photo.
        assert _og(page, "og:image") == (
            f"{SITE_URL}/images/{filename}")
        assert _ld_url(_json_ld(page)["image"]) == (
            f"{SITE_URL}/images/{filename}")


# ---------------------------------------------------------------------------
# T28.5b — photo credit is shortened like the SPA (Phase 27 shortCredit):
# the licence dump must not appear in the figcaption.
# ---------------------------------------------------------------------------

def test_t28_5b_photo_credit_shortened_like_spa(tmp_path):
    db_path = _migrated_db(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    hero = _make_jpeg(images_dir / "hero.jpg", 1200, 675)
    with _session(db_path) as session:
        src = _make_source(session, "gov", full_text=True, images=True)
        article = _make_article(
            session, src, "Government announces new climate plan",
            "https://example.com/gov/climate", content_mode="A",
            body=_CLIMATE_BODY, summary="A short dek for the story.",
            published_at=datetime(2026, 12, 1, 8, 0, 0))
        _make_image(session, article, "https://example.com/img.jpg",
                    1200, 675, local_path=str(hero),
                    credits=('"Test photo" by Jane Doe is licensed under '
                             'CC BY 2.0. To view a copy of this license, '
                             'visit https://creativecommons.org/licenses/by/2.0/.'))
    assert _publish_committed(db_path, article.id)["status"] == "published"
    out_dir = tmp_path / "dist"
    build_site(db_path, out_dir, site_url=SITE_URL, brand="USNews7",
               settings=SETTINGS)
    page = _article_page(out_dir, "government-announces-new-climate-plan")
    assert "&quot;Test photo&quot; by Jane Doe" in page
    assert "is licensed under" not in page
    assert "creativecommons.org" not in page


# ---------------------------------------------------------------------------
# T28.6 — sitemap still lists the same /article/<slug>/ URLs
# ---------------------------------------------------------------------------

def test_t28_6_sitemap_lists_article_urls(tmp_path):
    _, out_dir, slugs = _publish_three(tmp_path)
    sitemap = ET.parse(str(out_dir / "sitemap.xml"))
    locs = [el.text for el in sitemap.getroot().iter(
        "{http://www.sitemaps.org/schemas/sitemap/0.9}loc")]
    assert locs[:4] == [f"{SITE_URL}/"] + [
        f"{SITE_URL}/article/{slug}/" for slug in reversed(slugs)]
    # Phase 30 (E6): the non-empty section + topic pages are in
    # the sitemap too — world + politics sections (SECTION_ORDER),
    # and the ukraine-vs-russia topic (the ceasefire story matches
    # it). No fragment routes in the sitemap. The trust pages
    # (Fix #60 + editorial policy) and the author page come last.
    assert locs[4:7] == [f"{SITE_URL}/world/", f"{SITE_URL}/politics/",
                        f"{SITE_URL}/topic/ukraine-vs-russia/"]
    assert locs[7:] == [f"{SITE_URL}/{slug}/" for slug in
                        ("about", "newsroom", "contact", "corrections",
                         "editorial-policy", "privacy",
                         "author/nadeem")]
    assert not any("#" in loc for loc in locs)


# ---------------------------------------------------------------------------
# T28.7 — the SPA is untouched: no stylesheet/assets from sitegen,
# and newsroom.json still ships full bodies. (Phase 40, E3: the
# homepage IS written by sitegen now — pre-rendered, with the three
# stories in the raw HTML — so this test asserts that, not its
# absence.)
# ---------------------------------------------------------------------------

def test_t28_7_spa_untouched(tmp_path):
    _, out_dir, slugs = _publish_three(tmp_path)
    home = (out_dir / "index.html").read_text(encoding="utf-8")
    for slug, title in zip(slugs, [
            "Government announces new climate plan",
            "Senate passes infrastructure bill",
            "Ukraine and Russia agree ceasefire talks"]):
        assert title in home, title
        assert f"/article/{slug}/" in home, slug
    assert '<div id="root"></div>' not in home
    assert not (out_dir / "styles.css").is_file()
    # Sitegen ships one shared chrome stylesheet under assets/.
    assert list((out_dir / "assets").glob("chrome-*.css"))
    newsroom = json.loads(
        (out_dir / "data" / "newsroom.json").read_text(encoding="utf-8"))
    assert len(newsroom["stories"]) == 3
    for story in newsroom["stories"]:
        body_text = " ".join(
            b for b in story["body"] if isinstance(b, str))
        assert len(body_text.split()) >= 200, (
            f"newsroom body truncated for {story['id']}")
    # The SPA's story routes are still the links the static pages
    # point readers at — the static page is an addition, not a
    # replacement for the app.
    page = _article_page(out_dir, slugs[0])
    # Design/layout L-12: the reader dock is real client-side
    # tools now, not a link to the SPA story anchor.
    assert 'data-dock-action="share"' in page
    assert 'href="/#story-' not in page
    assert 'href="/"' in page


def test_t28_7b_frontend_source_unchanged(tmp_path):
    """build_site must not touch the React frontend source: the
    frontend/ tree is byte-identical before and after a build."""
    before = {}
    for path in sorted((PROJECT_ROOT / "frontend").rglob("*")):
        if path.is_file():
            before[path] = path.read_bytes()
    _publish_three(tmp_path)
    for path, content in before.items():
        assert path.read_bytes() == content, (
            f"frontend file changed by build_site: {path}")


# ---------------------------------------------------------------------------
# T28.8 — category/topic pages are real 301s now (Fix #63, CANON-301):
# the old meta-refresh redirect pages are gone; the legacy URLs
# 301 to the real section/topic pages via _redirects.
# ---------------------------------------------------------------------------

def test_t28_8_category_pages_still_redirect(tmp_path):
    _, out_dir, _ = _publish_three(tmp_path)
    redirects = (out_dir / "_redirects").read_text(encoding="utf-8")
    assert "/category/world /world/ 301" in redirects
    assert "/category/world/ /world/ 301" in redirects
    assert "/category/politics /politics/ 301" in redirects
    assert "http-equiv" not in redirects
    assert not (out_dir / "category").exists()


def test_t28_8b_topic_page_still_redirects(tmp_path):
    _, out_dir, _ = _publish_three(tmp_path)
    redirects = (out_dir / "_redirects").read_text(encoding="utf-8")
    assert "/topic/ukraine-russia /topic/ukraine-vs-russia/ 301" in redirects
    assert not (out_dir / "topic" / "ukraine-russia").exists()


# ---------------------------------------------------------------------------
# T28.9 — the page is self-contained and crawlable without JS
# ---------------------------------------------------------------------------

def test_t28_9_page_self_contained_no_js_required(tmp_path):
    _, out_dir, slugs = _publish_three(tmp_path)
    for slug in slugs:
        page = _article_page(out_dir, slug)
        # No executable JS except data + analytics + the reader
        # dock: the <script> blocks are the JSON-LD data blocks
        # (Fix #64: NewsArticle + BreadcrumbList; #18/#70 Q&A adds
        # owner order 2026-12-07 removed FAQPage JSON-LD), the GA4 pair
        # (2026-12-03, async analytics — the page still needs no JS
        # to render), and the design/layout L-12 dock inline script
        # (Listen/Save/Share — no external dependency, no SPA
        # bundle).
        assert page.count("<script") == 5
        assert page.count("<script type=\"application/ld+json\">") == 2
        # Two bare <script> blocks: the GA4 config and the L-12
        # dock script.
        assert page.count("<script>") == 2
        # One shared same-origin chrome stylesheet; no external
        # script dependency: a crawler with JS disabled still
        # gets title, body and image. The only external script
        # is the GA4 loader (async).
        assert page.count('<link rel="stylesheet"') == 1
        assert 'href="/assets/chrome-' in page
        assert page.count("<script async src=") == 1
        assert "googletagmanager.com/gtag/js?id=G-L5SN3RPDP7" in page
        assert "<title>" in page and "</title>" in page
        # The <h1> carries the story-title class (Phase 34: the
        # SPA's giant centred Instrument Serif title).
        assert '<h1 class="story-title">' in page
        # The <article> carries the story class (Phase 34).
        assert '<article class="story">' in page
