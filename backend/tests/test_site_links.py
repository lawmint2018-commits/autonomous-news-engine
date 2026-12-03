"""Site-links tests — hub pagination, rotating related links and
in-body links (strategies #5 GRAPE, #10 LINK-EQUITY, #11 BODY-LINK,
#21 ANCHOR-MIX, #26 FAST-INDEX-5-10 count half, #39 INTERNAL-LINK,
#55 URL-SHALLOW, #62 FLAT-3).

All tests are local: no network calls; every database is a tmp file;
image files are Pillow-generated fixtures. Tests go through the
GENERATED FILES (``out_dir/...``) via :func:`build_site`, and count
links the way a crawler sees them — by parsing the built HTML.
"""
import json
import re
import uuid
from collections import Counter, defaultdict, deque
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
from backend.app.services.article_discovery import make_slug
from backend.app.services.fingerprints import exact_fingerprint
from backend.app.services.source_manager import add_source
from backend.app.sitegen.build import build_site

SETTINGS = load_settings(env={})
SITE_URL = "https://usnews7.com"

A_RE = re.compile(r'<a\s[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.S | re.I)
TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")
GENERIC_ANCHORS = {"click here", "read more", "here", "click", "more"}


def _clean(text):
    import html as html_lib
    return WS_RE.sub(" ", TAG_RE.sub(
        " ", html_lib.unescape(text or ""))).strip()


def _now_naive():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _migrated_db(tmp_path, name="test.db"):
    db_path = tmp_path / name
    migrate_mod.migrate(db_path)
    return db_path


def _session(db_path):
    return get_session(get_engine(SETTINGS, db_path=db_path))


def _make_source(session, slug, category="world"):
    return add_source(
        session, name=f"Source {slug}", slug=slug,
        feed_url=f"https://example.com/{slug}.xml",
        permission_full_text=True, permission_images=True,
        permission_basis="public_domain", category=category)


def _words(n):
    return ("word " * n).strip()


def _make_jpeg(path, width, height):
    img = PILImage.new("RGB", (width, height), color=(200, 30, 30))
    img.save(path, format="JPEG")
    return path


def _build_set(tmp_path, specs):
    """Build a DB with the given directly-published articles and run
    build_site. ``specs`` is a list of dicts with keys: title, url,
    published_at, category. Returns (stats, out_dir, slugs)."""
    db_path = _migrated_db(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    sources = {}
    slugs = []
    fresh_at = _now_naive() - timedelta(hours=1)
    with _session(db_path) as session:
        for i, spec in enumerate(specs):
            category = spec.get("category", "world")
            if category not in sources:
                sources[category] = _make_source(
                    session, f"src-{category}", category=category)
            source = sources[category]
            hero = _make_jpeg(images_dir / f"hero-{i}.jpg", 1200, 675)
            _make_jpeg(images_dir / f"hero-{i}-thumb.jpg", 400, 225)
            paras = "\n\n".join(
                f"Paragraph {p} of the story reports the latest "
                f"developments in full. {_words(40)}"
                for p in range(6))
            article = Article(
                source_id=source.id, canonical_url=spec["url"],
                normalized_url=spec["url"], original_url=spec["url"],
                slug=make_slug(spec["title"], spec["url"]),
                title=spec["title"],
                fingerprint=exact_fingerprint(spec["url"],
                                              spec["title"]),
                public_id=uuid.uuid4().hex,
                processing_status="published", content_mode="A",
                summary=f"Dek for {spec['title']}.",
                body_text=paras,
                word_count=len(paras.split()),
                published_at=spec.get("published_at",
                                      fresh_at - timedelta(minutes=i)),
                permission_full_text=True, permission_images=True)
            session.add(article)
            session.flush()
            session.add(ArticleMetadata(article_id=article.id))
            session.flush()
            image = Image(url=f"{spec['url']}/img.jpg", width=1200,
                          height=675, permission_status="public_domain",
                          local_path=str(hero),
                          source_id=article.source_id)
            session.add(image)
            session.flush()
            session.add(ArticleImage(article_id=article.id,
                                     image_id=image.id, role="hero",
                                     position=0))
            session.flush()
            slugs.append(article.slug)
    out_dir = tmp_path / "dist"
    stats = build_site(db_path, out_dir, site_url=SITE_URL,
                       brand="USNews7", settings=SETTINGS)
    return stats, out_dir, slugs


def _read(out_dir, *parts):
    path = Path(out_dir).joinpath(*parts)
    assert path.is_file(), f"{path} was not generated"
    return path.read_text(encoding="utf-8")


def _article_slugs_on_page(html):
    return set(re.findall(
        r'href="https://usnews7\.com/article/([^"/]+)/"', html))


def _inbody_anchors(html):
    """(href, anchor text) pairs inside the .story-body div."""
    # Phase 41 (T-09): the div carries has-dropcap when the opener
    # qualifies, so the class is optional here.
    m = re.search(r'<div class="story-body(?: has-dropcap)?">(.*?)</div>\s*</div>',
                  html, re.S)
    if not m:
        return []
    start, end = m.span(1)
    return [(am.group(1), _clean(am.group(2)))
            for am in A_RE.finditer(html)
            if start <= am.start() < end]


def _link_graph(out_dir):
    """Internal link graph of the built site: path -> set(paths)."""
    pages = {}
    for f in Path(out_dir).rglob("index.html"):
        rel = "/" + str(f.relative_to(out_dir).parent) + "/"
        if rel == "/./":
            rel = "/"
        pages[rel] = f.read_text(encoding="utf-8", errors="replace")
    graph = defaultdict(set)
    for path, html in pages.items():
        for am in A_RE.finditer(html):
            url = am.group(1)
            if not url.startswith("/") and not url.startswith(SITE_URL):
                continue
            url_path = url[len(SITE_URL):] if url.startswith(SITE_URL) \
                else url
            url_path = url_path.split("#")[0].split("?")[0]
            if not url_path.endswith("/"):
                url_path += "/"
            if url_path in pages:
                graph[path].add(url_path)
    return pages, graph


def _specs(section, count, start_minute=0):
    fresh_at = _now_naive() - timedelta(hours=1)
    return [{"title": f"{section.title()} story number {i}",
             "url": f"https://example.com/{section}/{i}",
             "published_at": fresh_at - timedelta(
                 minutes=start_minute + i),
             "category": section}
            for i in range(count)]


# ---------------------------------------------------------------------------
# #5 GRAPE — hub pagination.
# ---------------------------------------------------------------------------

def test_hub_pagination_links_every_spoke(tmp_path):
    """55 world stories: page 1 lists 50, page 2 lists 5; every
    story is linked from its hub page, and page 2 is a real page
    with its own canonical, a distinct title and a sitemap entry."""
    stats, out_dir, slugs = _build_set(
        tmp_path, _specs("world", 55))
    assert stats["section_pages"] == 19  # base hubs only, not pages
    assert stats["hub_pagination_pages"] == 1
    page1 = _read(out_dir, "world", "index.html")
    page2 = _read(out_dir, "world", "page", "2", "index.html")
    assert "Page 2" in page2
    title1 = re.search(r"<title>(.*?)</title>", page1).group(1)
    title2 = re.search(r"<title>(.*?)</title>", page2).group(1)
    assert title1 != title2
    assert ('<link rel="canonical" '
            'href="https://usnews7.com/world/page/2/">') in page2
    # Page 1 links page 2 (and page 2 links back to page 1).
    assert 'href="/world/page/2/"' in page1
    assert 'href="/world/"' in page2
    # Every spoke is hub-linked from page 1 or page 2.
    linked = (_article_slugs_on_page(page1)
              | _article_slugs_on_page(page2))
    assert set(slugs) <= linked
    # Page 2 is in the sitemap.
    sitemap = _read(out_dir, "sitemap.xml")
    assert "<loc>https://usnews7.com/world/page/2/</loc>" in sitemap


# ---------------------------------------------------------------------------
# #10 / #26 / #39 — rotating related links.
# ---------------------------------------------------------------------------

def test_related_rotation_every_article_three_inlinks(tmp_path):
    """World 12 + politics 6 + science 1: every article has >= 3
    incoming internal links (linking pages), the newest has 5–10,
    and the one-story science section is not left behind."""
    _, out_dir, slugs = _build_set(
        tmp_path,
        _specs("world", 12) + _specs("politics", 6, start_minute=30)
        + _specs("science", 1, start_minute=60))
    newsroom = json.loads(_read(out_dir, "data", "newsroom.json"))
    by_slug = {s["id"]: s for s in newsroom["stories"]}
    assert len(by_slug) == 19
    sections = Counter(s["section"] for s in newsroom["stories"])
    assert sections["science"] == 1
    newest = newsroom["stories"][0]["id"]
    linkers = defaultdict(set)
    pages, _ = _link_graph(out_dir)
    for path, html in pages.items():
        for slug in _article_slugs_on_page(html):
            if slug in by_slug:
                linkers[slug].add(path)
    for slug in slugs:
        assert len(linkers[slug]) >= 3, (
            f"{slug} has only {len(linkers[slug])} linking pages: "
            f"{sorted(linkers[slug])}")
    assert 5 <= len(linkers[newest]) <= 10, (
        f"newest article has {len(linkers[newest])} linking pages")
    science_slug = [s for s in slugs
                    if by_slug[s]["section"] == "science"][0]
    assert len(linkers[science_slug]) >= 3


# ---------------------------------------------------------------------------
# #11 / #21 — in-body links.
# ---------------------------------------------------------------------------

def test_in_body_links_descriptive(tmp_path):
    """Every article body carries 3–5 in-body links with
    descriptive anchors: no generic anchor, at least one brand
    anchor (the hub link), never a link to itself."""
    _, out_dir, slugs = _build_set(tmp_path, _specs("world", 4))
    for slug in slugs:
        page = _read(out_dir, "article", slug, "index.html")
        links = _inbody_anchors(page)
        assert 3 <= len(links) <= 5, (
            f"{slug} has {len(links)} in-body links")
        assert any("USNews7" in anchor for _, anchor in links), (
            f"{slug} has no brand (hub) in-body anchor")
        for href, anchor in links:
            assert anchor.strip(), f"{slug} has an empty anchor"
            assert anchor.strip().lower() not in GENERIC_ANCHORS, (
                f"{slug} has generic anchor {anchor!r}")
            assert slug not in href, f"{slug} links to itself"
        hrefs = [href for href, _ in links]
        assert len(set(hrefs)) == len(hrefs)


def test_no_generic_anchor_text_sitewide(tmp_path):
    """No anchor anywhere on an article page says "click here" or
    "read more" (case-insensitive)."""
    _, out_dir, slugs = _build_set(tmp_path, _specs("world", 4))
    for slug in slugs:
        page = _read(out_dir, "article", slug, "index.html")
        for am in A_RE.finditer(page):
            anchor = _clean(am.group(2)).lower()
            assert anchor not in GENERIC_ANCHORS, (
                f"{slug}: generic anchor {anchor!r}")


# ---------------------------------------------------------------------------
# #55 / #62 — click depth from home.
# ---------------------------------------------------------------------------

def test_click_depth_at_most_three(tmp_path):
    """Every article is reachable within 3 clicks of the homepage
    on the built link graph."""
    _, out_dir, slugs = _build_set(
        tmp_path,
        _specs("world", 12) + _specs("politics", 6, start_minute=30)
        + _specs("science", 1, start_minute=60))
    pages, graph = _link_graph(out_dir)
    depth = {"/": 0}
    queue = deque(["/"])
    while queue:
        cur = queue.popleft()
        for nxt in graph[cur]:
            if nxt not in depth:
                depth[nxt] = depth[cur] + 1
                queue.append(nxt)
    for slug in slugs:
        assert depth.get(f"/article/{slug}/", 99) <= 3, (
            f"{slug} is at click depth "
            f"{depth.get(f'/article/{slug}/', 99)}")
