"""Phase 30 tests — site-audit code batch (E4/E5/E6/W1/W2/W3).

Owner order 2026-12-02 10:03 PKT ("Start the code batch"): fix the
audit errors that are repo fixes, from the full audit report
(``~/workspace/usnews7-site-audit.md``):

* E4 — article ``<title>`` no longer cut to 60 chars (308 of 332
  live titles were cut, e.g. the Fort Hood title lost "Nidal
  Hasan"). The full headline ships, plus the brand suffix.
* E5 — article pages link 3–5 related stories (same section
  first), plus a section link and a breadcrumb (Home › Section).
* E6 — real static section pages (``/world``, ``/us``, ...) and
  war-topic pages (``/topic/iran-vs-america``, ...) — the plain
  URLs were 404s (SPA hash anchors) and Google refused to index
  them (2026-12-02). Each page lists its stories with links to
  the static article pages, self-canonical, title + meta
  description, and is listed in ``sitemap.xml``.
* W1 — sitemap ``<lastmod>`` is a full ISO datetime, never
  date-only.
* W2/W3 — Twitter Card tags on article pages; OG title /
  description / image + Twitter tags on the homepage shell
  (``frontend/index.html``) with the brand image
  ``frontend/public/og-image.png``.

NOT in this batch (separate decisions, unapproved): E1
(SemrushBot — a Cloudflare setting, not a repo fix), E3
(pre-render the homepage), the editorial synthesis plan, W9
(removing commerce stories).

All tests are local: no network calls; every database is a tmp
file; image files are Pillow-generated fixtures. Tests go through
the GENERATED FILES (``out_dir/...``) via :func:`build_site`.
"""

import re
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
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
FRONTEND_DIR = PROJECT_ROOT / "frontend"

NS = "http://www.sitemaps.org/schemas/sitemap/0.9"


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


def _now_naive():
    """Naive UTC now (the DB stores naive datetimes)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _publish_set(tmp_path, specs):
    """Build a DB with the given published articles and run
    build_site. ``specs`` is a list of dicts with keys: title, url,
    published_at, category (source category — drives the computed
    section), direct (True: insert already-published, bypassing
    :func:`publish_article`), body (extra body text, appended after
    the marker paragraph). Returns (stats, out_dir, slugs)."""
    db_path = _migrated_db(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    sources: dict[str, object] = {}
    article_ids = []
    slugs = []
    with _session(db_path) as session:
        for i, spec in enumerate(specs):
            category = spec.get("category", "world")
            if category not in sources:
                sources[category] = _make_source(
                    session, f"src-{category}", full_text=True,
                    images=True, category=category)
            source = sources[category]
            hero = _make_jpeg(images_dir / f"hero-{i}.jpg", 1200, 675)
            _make_jpeg(images_dir / f"hero-{i}-thumb.jpg", 400, 225)
            body = (f"Marker {i} alpha: the story reports the latest "
                    f"developments in full. "
                    + (spec.get("body") or "") + " " + _words(250))
            article = _make_article(
                session, source, spec["title"], spec["url"],
                content_mode="A",
                status="published" if spec.get("direct") else "extracted",
                body=body, summary=f"Dek for {spec['title']}.",
                published_at=spec["published_at"])
            _make_image(session, article, f"{spec['url']}/img.jpg",
                        1200, 675, local_path=str(hero))
            if not spec.get("direct"):
                article_ids.append(article.id)
            slugs.append(article.slug)
    for article_id in article_ids:
        assert _publish_committed(db_path, article_id)["status"] == \
            "published"
    out_dir = tmp_path / "dist"
    stats = build_site(db_path, out_dir, site_url=SITE_URL, brand="USNews7",
                       settings=SETTINGS)
    return stats, out_dir, slugs


def _read(out_dir, *parts):
    path = Path(out_dir).joinpath(*parts)
    assert path.is_file(), f"{path} was not generated"
    return path.read_text(encoding="utf-8")


def _title_tag(page):
    match = re.search(r"<title>(.*?)</title>", page, re.DOTALL)
    assert match, "page has no <title>"
    return match.group(1)


# ---------------------------------------------------------------------------
# T30.1 — E4: the full headline ships in <title> (no 60-char cut).
# ---------------------------------------------------------------------------

LONG_TITLE = ("US judge temporarily halts execution of Fort Hood "
              "shooter Nidal Hasan")


def test_t30_1_full_title_in_head_and_stored_seo(tmp_path):
    fresh_at = _now_naive() - timedelta(hours=1)
    db_path = _migrated_db(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    hero = _make_jpeg(images_dir / "hero.jpg", 1200, 675)
    with _session(db_path) as session:
        source = _make_source(session, "gov", full_text=True, images=True)
        article = _make_article(
            session, source, LONG_TITLE,
            "https://example.com/gov/fort-hood", content_mode="A",
            body="First paragraph. " + _words(250),
            summary="A short dek for the story.",
            published_at=fresh_at)
        _make_image(session, article,
                    "https://example.com/gov/fort-hood.jpg",
                    1200, 675, local_path=str(hero))
        article_id = article.id
    assert _publish_committed(db_path, article_id)["status"] == "published"
    # The stored seo_title is the FULL headline + brand (Phase 30:
    # build_seo no longer truncates to 60 chars).
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            metadata = session.query(ArticleMetadata).filter(
                ArticleMetadata.article_id == article_id).first()
            assert metadata.seo_title == LONG_TITLE + " | USNews7"
            assert len(metadata.seo_title) > 60
    finally:
        engine.dispose()
    out_dir = tmp_path / "dist"
    stats = build_site(db_path, out_dir, site_url=SITE_URL, brand="USNews7",
                       settings=SETTINGS)
    assert stats["articles"] == 1
    page = _read(out_dir, "article", make_slug(LONG_TITLE,
                  "https://example.com/gov/fort-hood"), "index.html")
    # The <title> carries the full headline: the key name survives
    # and there is no truncation ellipsis.
    assert _title_tag(page) == LONG_TITLE + " | USNews7"
    assert "Nidal Hasan" in _title_tag(page)
    assert "…" not in _title_tag(page)
    # The <h1> and og:title agree with the full headline.
    # (Phase 34: the <h1> carries the story-title class — the
    # SPA's giant centred Instrument Serif title.)
    assert f"<h1 class=\"story-title\">{LONG_TITLE}</h1>" in page


# ---------------------------------------------------------------------------
# T30.2 — E5: related links, section link and breadcrumb.
# ---------------------------------------------------------------------------

def test_t30_2_related_links_section_link_breadcrumb(tmp_path):
    fresh_at = _now_naive() - timedelta(hours=1)
    specs = [
        {"title": f"World story number {i}",
         "url": f"https://example.com/world/{i}",
         "published_at": fresh_at - timedelta(minutes=i),
         "category": "world"}
        for i in range(4)
    ]
    _, out_dir, slugs = _publish_set(tmp_path, specs)
    page = _read(out_dir, "article", slugs[0], "index.html")
    # Breadcrumb: Home / World.
    assert '<nav class="crumbs"' in page
    assert '<a href="/">Home</a>' in page
    assert '<a href="/world/">World</a>' in page
    # Section link in the story-tags tag and in the More band.
    # (Phase 34: the kicker is gone — the SPA's article page uses
    # a SectionTag link, and the "More World news" tools nav is
    # replaced by the "More in World" photo cards + "See all".)
    assert '<a class="tag" href="/world/">World</a>' in page
    assert '<a href="/world/">See all</a>' in page
    # More in World: the other three same-section stories, as
    # photo cards linking to their static article pages.
    assert "More in World" in page
    for slug in slugs[1:]:
        assert f'href="{SITE_URL}/article/{slug}/"' in page
    # No link to itself.
    assert page.count(f'href="{SITE_URL}/article/{slugs[0]}/"') == 1


def test_t30_2b_small_section_fills_to_three_links(tmp_path):
    """A section with one other story still gets links: the
    same-section story first, then the newest stories overall."""
    fresh_at = _now_naive() - timedelta(hours=1)
    specs = [
        {"title": "World story one",
         "url": "https://example.com/world/1",
         "published_at": fresh_at, "category": "world"},
        {"title": "World story two",
         "url": "https://example.com/world/2",
         "published_at": fresh_at - timedelta(minutes=5),
         "category": "world"},
        {"title": "Politics story one",
         "url": "https://example.com/politics/1",
         "published_at": fresh_at - timedelta(minutes=10),
         "category": "politics"},
        {"title": "Politics story two",
         "url": "https://example.com/politics/2",
         "published_at": fresh_at - timedelta(minutes=15),
         "category": "politics"},
    ]
    _, out_dir, slugs = _publish_set(tmp_path, specs)
    page = _read(out_dir, "article", slugs[0], "index.html")
    # Same-section story first, then the two newest overall.
    related = re.findall(
        r'href="(https://usnews7\.com/article/[^"]+/)"', page)
    # The canonical self-link appears once; the rest are related.
    assert len(set(related)) >= 3
    assert f"{SITE_URL}/article/{slugs[1]}/" in related


# ---------------------------------------------------------------------------
# T30.3 — E6: real section and topic pages.
# ---------------------------------------------------------------------------

def test_t30_3_section_and_topic_pages(tmp_path):
    fresh_at = _now_naive() - timedelta(hours=1)
    specs = [
        {"title": "World story one",
         "url": "https://example.com/world/1",
         "published_at": fresh_at, "category": "world"},
        {"title": "World story two",
         "url": "https://example.com/world/2",
         "published_at": fresh_at - timedelta(minutes=5),
         "category": "world"},
        {"title": "Iran warns the United States as Tehran weighs "
                  "its response",
         "url": "https://example.com/world/iran-us",
         "published_at": fresh_at - timedelta(minutes=10),
         "category": "world",
         "body": "Iran and the United States are in a standoff. "
                 "Tehran says Washington must step back."},
    ]
    stats, out_dir, slugs = _publish_set(tmp_path, specs)
    assert stats["section_pages"] == 19  # 11 sections + 8 topics

    # /world/ — real page, lists its stories, self-canonical.
    world = _read(out_dir, "world", "index.html")
    assert _title_tag(world) == ("World News Today — Breaking Global Stories | USNews7")
    assert ('<link rel="canonical" '
            f'href="{SITE_URL}/world/">') in world
    assert 'name="description"' in world
    assert f'href="{SITE_URL}/article/{slugs[0]}/"' in world
    assert f'href="{SITE_URL}/article/{slugs[1]}/"' in world
    assert "World story one" in world
    # Phase 8 (story counts, Dec 5, owner order): no story count
    # is shown anywhere — the stories are listed, the number is not.
    assert "2 stories" not in world
    # Section nav links to the other sections.
    assert '<a href="/us/">U.S.</a>' in world
    assert '<a href="/politics/">Politics</a>' in world

    # /topic/iran-vs-america/ — the war story is listed; the page
    # is a real page, not a redirect.
    topic = _read(out_dir, "topic", "iran-vs-america", "index.html")
    assert _title_tag(topic) == ("Iran vs America — Tensions, Talks, Sanctions News | USNews7")
    assert ('<link rel="canonical" '
            f'href="{SITE_URL}/topic/iran-vs-america/">') in topic
    assert f'href="{SITE_URL}/article/{slugs[2]}/"' in topic
    assert "Iran warns the United States" in topic
    # Phase 8 (story counts, Dec 5, owner order): no count.
    assert "1 story" not in topic
    assert "http-equiv=\"refresh\"" not in topic

    # /us/ — the war story files under U.S. (the classifier scores
    # "United States"), so it is listed here as well as on the
    # topic page.
    us = _read(out_dir, "us", "index.html")
    assert _title_tag(us) == ("U.S. News Today — Breaking American Stories | USNews7")
    assert f'href="{SITE_URL}/article/{slugs[2]}/"' in us
    # Phase 8 (story counts, Dec 5, owner order): no count.
    assert "1 story" not in us

    # /opinion/ — no Opinion stories in this fixture: honest empty
    # state, still a real page (same as the SPA's Section.jsx).
    opinion = _read(out_dir, "opinion", "index.html")
    assert _title_tag(opinion) == ("Opinion News Today — Arguments Worth Having Daily | USNews7")
    assert "No Opinion stories yet" in opinion
    # Phase 8 (story counts, Dec 5, owner order): no count.
    assert "0 stories" not in opinion

    # The old /topic/iran-us/ page is gone (Fix #63, CANON-301):
    # legacy links 301 to the real page via _redirects instead of
    # a meta-refresh page; the real page lives at the label slug.
    redirects = _read(out_dir, "_redirects")
    assert "/topic/iran-us /topic/iran-vs-america/ 301" in redirects
    assert not (out_dir / "topic" / "iran-us").exists()


# ---------------------------------------------------------------------------
# T30.4 — W1 + E6: full-datetime lastmod, section pages in sitemap.
# ---------------------------------------------------------------------------

def test_t30_4_sitemap_full_datetime_lastmod_and_sections(tmp_path):
    fresh_at = _now_naive() - timedelta(hours=1)
    _, out_dir, slugs = _publish_set(tmp_path, [
        {"title": "World story one",
         "url": "https://example.com/world/1",
         "published_at": fresh_at, "category": "world"},
        {"title": "Politics story one",
         "url": "https://example.com/politics/1",
         "published_at": fresh_at - timedelta(minutes=5),
         "category": "politics"},
    ])
    text = _read(out_dir, "sitemap.xml")
    root = ET.fromstring(text)
    urls = list(root.iter(f"{{{NS}}}url"))
    # Homepage + 2 articles + the 2 non-empty sections (world,
    # politics). Empty sections (us) and story-less topics are
    # real pages but are NOT submitted — nothing to index yet.
    # The 5 trust pages (Fix #60) are submitted too.
    assert len(urls) == 10
    by_loc = {}
    for entry in urls:
        loc = entry.find(f"{{{NS}}}loc").text
        lastmod = entry.find(f"{{{NS}}}lastmod")
        by_loc[loc] = lastmod.text if lastmod is not None else None
    # Every lastmod that exists is a full ISO datetime (T + Z),
    # never date-only. The 5 trust pages carry no lastmod (they
    # are static pages, not dated content) — they are the only
    # entries without one.
    trust_urls = {f"{SITE_URL}/{slug}/" for slug in
                  ("about", "newsroom", "contact", "corrections",
                   "privacy")}
    for loc, lastmod in by_loc.items():
        if loc in trust_urls:
            assert lastmod is None, f"{loc} should have no lastmod"
            continue
        assert lastmod is not None, f"{loc} has no lastmod"
        assert "T" in lastmod and lastmod.endswith("Z"), lastmod
    # The article lastmod is its go-live time (published_at): a
    # full datetime, at or after the source date, within the last
    # few minutes (the article was published just now by the test).
    article_lastmod = by_loc[f"{SITE_URL}/article/{slugs[0]}/"]
    parsed = datetime.fromisoformat(article_lastmod.replace("Z", "+00:00"))
    assert parsed >= fresh_at.replace(tzinfo=timezone.utc)
    assert parsed <= datetime.now(timezone.utc) + timedelta(minutes=1)
    # The non-empty section pages are in the sitemap; the empty
    # ones are not.
    assert f"{SITE_URL}/world/" in by_loc
    assert f"{SITE_URL}/politics/" in by_loc
    assert f"{SITE_URL}/us/" not in by_loc
    assert f"{SITE_URL}/topic/iran-vs-america/" not in by_loc
    # The homepage carries a lastmod too.
    assert by_loc[f"{SITE_URL}/"] is not None
    # The news sitemap is untouched (still full-datetime
    # publication_date, still article-only).
    news = _read(out_dir, "news-sitemap.xml")
    assert "news:publication_date" in news
    assert f"{SITE_URL}/world/" not in news


# ---------------------------------------------------------------------------
# T30.5 — W2/W3: Twitter Card tags + homepage shell OG tags.
# ---------------------------------------------------------------------------

def test_t30_5_twitter_cards_and_homepage_shell(tmp_path):
    fresh_at = _now_naive() - timedelta(hours=1)
    _, out_dir, slugs = _publish_set(tmp_path, [
        {"title": "World story one",
         "url": "https://example.com/world/1",
         "published_at": fresh_at, "category": "world"},
    ])
    page = _read(out_dir, "article", slugs[0], "index.html")
    # Twitter Card mirrors the OG values on article pages.
    assert ('<meta name="twitter:card" '
            'content="summary_large_image">') in page
    assert ('<meta name="twitter:title" '
            'content="World story one">') in page
    assert 'name="twitter:description"' in page
    assert 'name="twitter:image"' in page
    # The brand image exists at the site root size for social
    # previews (1200x630) and is referenced by the homepage shell.
    og_image = FRONTEND_DIR / "public" / "og-image.png"
    assert og_image.is_file(), "og-image.png missing from frontend/public"
    with PILImage.open(og_image) as im:
        assert im.size == (1200, 630)
    shell = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
    assert ('<meta property="og:title" content="USNews7 — News from '
            'around the world, as it happens" />') in shell
    assert ('<meta property="og:description" content="USNews7 — News '
            'from around the world, as it happens. Full stories, '
            'updated as they publish." />') in shell
    assert ('<meta property="og:image" content="https://usnews7.com/'
            'og-image.png" />') in shell
    assert ('<meta name="twitter:card" '
            'content="summary_large_image" />') in shell
    assert ('<meta name="twitter:title" content="USNews7 — News from '
            'around the world, as it happens" />') in shell
    assert ('<meta name="twitter:image" content="https://usnews7.com/'
            'og-image.png" />') in shell
