"""Phase 29 tests — Google News sitemap (news-sitemap.xml).

Test IDs (T29.x) match the Phase 29 report table. Owner order
2026-12-02 08:21 PKT: build the news sitemap fresh — the old
``/news-sitemap.xml`` was listed in Search Console but the file was
never generated (404, "Couldn't fetch").

Rules under test (Google News sitemap spec):
* only articles published in the last 2 days, newest first;
* at most 1000 URLs;
* each entry: <loc> = the static article page, <news:news> with
  publication name USNews7 / language en, a full ISO-datetime
  publication_date (never date-only), and the article's real title
  kept verbatim;
* commerce / shopping stories are excluded (Google News is news,
  not deals);
* sitemap.xml is unchanged and robots.txt lists the news sitemap.

All tests are local: no network calls; every database is a tmp
file; image files are Pillow-generated fixtures. Tests go through
the GENERATED FILE (``out_dir/news-sitemap.xml``) via
:func:`build_site`.
"""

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

NS = "http://www.sitemaps.org/schemas/sitemap/0.9"
NEWS_NS = "http://www.google.com/schemas/sitemap-news/0.9"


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
    build_site. ``specs`` is a list of (title, url, published_at,
    direct): when ``direct`` is True the article is inserted
    already-published (it bypasses :func:`publish_article` — the
    publish gate refuses articles older than the newest-only
    cutoff, so an aged-past-2-days article can only exist as one
    that was published fresh and has since aged). Returns (stats,
    out_dir, slugs)."""
    db_path = _migrated_db(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    source = None
    article_ids = []
    slugs = []
    with _session(db_path) as session:
        source = _make_source(session, "gov", full_text=True, images=True)
        for i, (title, url, published_at, direct) in enumerate(specs):
            hero = _make_jpeg(images_dir / f"hero-{i}.jpg", 1200, 675)
            _make_jpeg(images_dir / f"hero-{i}-thumb.jpg", 400, 225)
            body = (f"Marker {i} alpha: the story reports the latest "
                    f"developments in full. " + _words(250))
            article = _make_article(
                session, source, title, url, content_mode="A",
                status="published" if direct else "extracted",
                body=body, summary=f"Dek for {title}.",
                published_at=published_at)
            _make_image(session, article, f"{url}/img.jpg",
                        1200, 675, local_path=str(hero))
            if not direct:
                article_ids.append(article.id)
            slugs.append(article.slug)
    for article_id in article_ids:
        assert _publish_committed(db_path, article_id)["status"] == \
            "published"
    out_dir = tmp_path / "dist"
    stats = build_site(db_path, out_dir, site_url=SITE_URL, brand="USNews7",
                       settings=SETTINGS)
    return stats, out_dir, slugs


def _parse_news_sitemap(out_dir):
    path = out_dir / "news-sitemap.xml"
    assert path.is_file(), "news-sitemap.xml was not generated"
    text = path.read_text(encoding="utf-8")
    root = ET.fromstring(text)
    assert root.tag == f"{{{NS}}}urlset", f"unexpected root: {root.tag}"
    return text, root


def _entries(root):
    return list(root.iter(f"{{{NS}}}url"))


def _news(entry):
    news = entry.find(f"{{{NEWS_NS}}}news")
    assert news is not None, "entry has no news:news block"
    return news


# ---------------------------------------------------------------------------
# T29.1 — a fresh article appears with the full News structure.
# ---------------------------------------------------------------------------

def test_t29_1_fresh_article_entry(tmp_path):
    fresh_at = _now_naive() - timedelta(hours=1)
    title = "Government announces new climate plan"
    _, out_dir, (slug,) = _publish_set(tmp_path, [(
        title, "https://example.com/gov/climate", fresh_at, False)])
    text, root = _parse_news_sitemap(out_dir)
    entries = _entries(root)
    assert len(entries) == 1
    entry = entries[0]
    loc = entry.find(f"{{{NS}}}loc").text
    assert loc == f"{SITE_URL}/article/{slug}/"
    news = _news(entry)
    pub = news.find(f"{{{NEWS_NS}}}publication")
    assert pub.find(f"{{{NEWS_NS}}}name").text == "USNews7"
    assert pub.find(f"{{{NEWS_NS}}}language").text == "en"
    pub_date = news.find(f"{{{NEWS_NS}}}publication_date").text
    # Full ISO datetime (never date-only) matching the article's
    # own publication date.
    assert pub_date == fresh_at.strftime("%Y-%m-%dT%H:%M:%SZ")
    assert pub_date[10] == "T" and pub_date.endswith("Z")
    # Title kept verbatim.
    assert news.find(f"{{{NEWS_NS}}}title").text == title
    assert NEWS_NS in text


# ---------------------------------------------------------------------------
# T29.2 — an article older than 2 days is excluded from the news
# sitemap but still present in the regular sitemap.
# ---------------------------------------------------------------------------

def test_t29_2_stale_article_excluded(tmp_path):
    fresh_at = _now_naive() - timedelta(hours=1)
    stale_at = _now_naive() - timedelta(days=3)
    _, out_dir, (fresh_slug, stale_slug) = _publish_set(tmp_path, [
        ("Government announces new climate plan",
         "https://example.com/gov/climate", fresh_at, False),
        ("Senate passes infrastructure bill",
         "https://example.com/senate/bill", stale_at, True),
    ])
    _, root = _parse_news_sitemap(out_dir)
    locs = [e.find(f"{{{NS}}}loc").text for e in _entries(root)]
    assert locs == [f"{SITE_URL}/article/{fresh_slug}/"]
    assert f"{SITE_URL}/article/{stale_slug}/" not in locs
    sitemap = (out_dir / "sitemap.xml").read_text(encoding="utf-8")
    assert f"{SITE_URL}/article/{fresh_slug}/" in sitemap
    assert f"{SITE_URL}/article/{stale_slug}/" in sitemap


# ---------------------------------------------------------------------------
# T29.3 — a commerce / shopping story is excluded from the news
# sitemap but still present in the regular sitemap.
# ---------------------------------------------------------------------------

def test_t29_3_commerce_excluded(tmp_path):
    fresh_at = _now_naive() - timedelta(hours=1)
    _, out_dir, (news_slug, deals_slug) = _publish_set(tmp_path, [
        ("Government announces new climate plan",
         "https://example.com/gov/climate", fresh_at, False),
        ("Save 50% on electric toothbrushes with these Cyber Monday sales",
         "https://example.com/deals/toothbrush", fresh_at, False),
    ])
    _, root = _parse_news_sitemap(out_dir)
    locs = [e.find(f"{{{NS}}}loc").text for e in _entries(root)]
    assert locs == [f"{SITE_URL}/article/{news_slug}/"]
    assert f"{SITE_URL}/article/{deals_slug}/" not in locs
    sitemap = (out_dir / "sitemap.xml").read_text(encoding="utf-8")
    assert f"{SITE_URL}/article/{deals_slug}/" in sitemap


# ---------------------------------------------------------------------------
# T29.4 — the news sitemap is well-formed, namespaced, capped at
# 1000 URLs, and listed in robots.txt; the stats count matches.
# ---------------------------------------------------------------------------

def test_t29_4_wellformed_and_listed(tmp_path):
    fresh_at = _now_naive() - timedelta(hours=2)
    stats, out_dir, slugs = _publish_set(tmp_path, [
        ("Government announces new climate plan",
         "https://example.com/gov/climate", fresh_at, False),
        ("Senate passes infrastructure bill",
         "https://example.com/senate/bill", fresh_at, False),
    ])
    text, root = _parse_news_sitemap(out_dir)
    entries = _entries(root)
    assert len(entries) == 2
    assert len(entries) <= 1000
    assert stats["news_sitemap_entries"] == 2
    # Homepage + 2 articles + the politics section page (both
    # fixture stories file under Politics; Phase 30, E6) + the 6
    # trust pages (Fix #60 + editorial policy) + author page.
    assert stats["sitemap_entries"] == 11
    robots = (out_dir / "robots.txt").read_text(encoding="utf-8")
    assert f"Sitemap: {SITE_URL}/news-sitemap.xml" in robots
    assert f"Sitemap: {SITE_URL}/sitemap.xml" in robots
    # Every <loc> is a static article URL (no SPA fragments).
    for entry in entries:
        loc = entry.find(f"{{{NS}}}loc").text
        assert loc.startswith(f"{SITE_URL}/article/") and "#" not in loc
