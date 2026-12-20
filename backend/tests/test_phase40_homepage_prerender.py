"""Phase 40 tests — pre-rendered homepage (E3).

Owner order 2026-12-03 ~00:27 PKT (the P0 fixes): the live homepage
was a JS-only shell — ``curl`` returned HTTP 200, 2538 bytes, ZERO
``article/`` links, title just "USNews7". No stories, headlines or
links in the raw HTML, so crawlers and no-JS readers saw an empty
page. The fix: ``build_site`` generates a real static homepage
(``dist/index.html``) — the shared masthead (two-line menu), the
lead story as a feature card, the latest major stories as a card
grid, every title linked to its static article page, and the shared
footer — and the deploy workflow re-generates it AFTER the Vite
merge (which overwrites ``index.html`` with the shell), so the
shipped ``index.html`` is always the pre-rendered one.

* T40.1 — the full build writes ``dist/index.html`` whose RAW HTML
  contains the story titles (word-for-word) and ``/article/<slug>/``
  links; the empty-shell ``<div id="root"></div>`` is gone; the
  masthead (two-line menu), footer, slogan, canonical and title
  tag are present; no source name, no newsletter/signup, no RSS
  button anywhere on the page.
* T40.2 — major-only (owner law 2026-11-30): a commerce story is
  NOT on the homepage, while a news story is; the commerce story
  still appears on its section page (the rule is a homepage rule,
  not a build exclusion).
* T40.3 — titles are verbatim: a long headline appears in full in
  the homepage HTML (never shortened).
* T40.4 — SPA compatibility: with ``--vite-dist`` the homepage
  carries the Vite bundle tags (script + stylesheet) and the whole
  page sits inside ``<div id="root">`` (React's ``createRoot``
  clears it on first render and the app takes over from the same
  ``newsroom.json``); without a Vite build the page has no
  ``<script>`` tags and is still complete; ``_spa_tags`` lifts
  ONLY the build's own ``./assets/`` tags — an absolute or
  off-site tag is never injected.
* T40.5 — ``--homepage-only`` (the deploy step after the Vite
  merge): overwriting ``index.html`` with the Vite shell and then
  running the homepage-only rebuild restores the pre-rendered
  homepage with the SPA tags — while the article and section pages
  are byte-identical (other routes unchanged). With no built
  ``newsroom.json`` it exits 2 with a clear error.
* T40.6 — empty database: the homepage still builds (masthead +
  footer + honest empty state), no crash.

All tests are local: no network calls; every database is a tmp
file; image files are Pillow-generated fixtures. Tests go through
the GENERATED FILES (``out_dir/...``) via :func:`build_site`,
except T40.4b which calls :func:`_spa_tags` directly.
"""

from datetime import timedelta
from pathlib import Path

from backend.app.sitegen.build import (
    _render_homepage,
    _spa_tags,
    build_homepage_only,
    build_site,
    main,
)
from backend.tests.test_phase30_audit_batch import (
    SETTINGS,
    SITE_URL,
    _migrated_db,
    _now_naive,
    _publish_set,
    _read,
    _title_tag,
)

# The Vite shell text the deploy merge overwrites dist/index.html
# with (the bug, E3): an empty #root and no stories at all.
VITE_SHELL = """<!DOCTYPE html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <title>USNews7</title>
    <script type="module" crossorigin src="./assets/index-OLD.js"></script>
    <link rel="stylesheet" crossorigin href="./assets/style-OLD.css">
  </head>
  <body>
    <div id="root"></div>
  </body>
</html>
"""


def _home_fixture(tmp_path):
    """Three fresh World stories (with photos), newest first."""
    fresh_at = _now_naive() - timedelta(hours=1)
    return _publish_set(tmp_path, [
        {"title": "World story one breaks overnight",
         "url": "https://example.com/world/1",
         "published_at": fresh_at, "category": "world"},
        {"title": "World story two follows the first",
         "url": "https://example.com/world/2",
         "published_at": fresh_at - timedelta(minutes=5),
         "category": "world"},
        {"title": "World story three closes the set",
         "url": "https://example.com/world/3",
         "published_at": fresh_at - timedelta(minutes=10),
         "category": "world"},
    ])


def _fake_vite_dist(tmp_path):
    """A minimal Vite build dir: index.html with the bundle tags."""
    vite = tmp_path / "vite-dist"
    vite.mkdir()
    (vite / "index.html").write_text(
        "<!DOCTYPE html><html><head>"
        "<script type=\"module\" crossorigin "
        "src=\"./assets/index-ABC123.js\"></script>"
        "<link rel=\"stylesheet\" crossorigin "
        "href=\"./assets/style-DEF456.css\">"
        "</head><body><div id=\"root\"></div></body></html>",
        encoding="utf-8")
    return vite


# ---------------------------------------------------------------------------
# T40.1 — the raw homepage HTML carries the stories and links.
# ---------------------------------------------------------------------------

def test_t40_1_homepage_raw_html_has_titles_links_chrome(tmp_path):
    stats, out_dir, slugs = _home_fixture(tmp_path)
    assert stats["homepage_stories"] == 3
    home = _read(out_dir, "index.html")
    # The bug, E3: the raw HTML was a 2538-byte shell with zero
    # article links. Now every story title and link is in the HTML.
    for slug, title in zip(slugs, [
            "World story one breaks overnight",
            "World story two follows the first",
            "World story three closes the set"]):
        assert title in home, title
        assert f'/article/{slug}/' in home, slug
    assert home.count("/article/") >= 3
    # No empty-shell root: the #root div holds the page, not nothing.
    assert '<div id="root"></div>' not in home
    assert '<div id="root">' in home
    # Title tag + canonical + meta description (the shell's title
    # was just "USNews7").
    assert _title_tag(home) == (
        "USNews7 — News from around the world, as it happens")
    assert ('<link rel="canonical" href="https://usnews7.com/">'
            in home)
    assert "News from around the world, as it happens" in home
    # Shared masthead: big wordmark + red 7 tile + two-line menu.
    assert '<span class="logo-us">US</span>' in home
    assert '<span class="logo-news">News</span>' in home
    assert 'fill="#E0182D"' in home
    assert '<nav class="masthead-nav" aria-label="Sections">' in home
    assert ('<nav class="masthead-nav-war" '
            'aria-label="War and conflicts">') in home
    assert '<a href="/world/">World</a>' in home
    assert '<a href="/ai/">AI</a>' in home
    assert '<a href="/opinion/">Opinion</a>' in home
    assert ('<span class="nav-row-label">War &amp; Conflicts</span>'
            in home)
    assert '<a href="/topic/iran-vs-america/">Iran vs America</a>' in home
    assert '<a href="/topic/syria-vs-rebels/">Syria vs Rebels</a>' in home
    # The current page is the homepage: Home is marked.
    assert '<a href="/" aria-current="page">Home</a>' in home
    # Shared footer: four columns + © line.
    assert '<footer class="site-footer">' in home
    assert "© 2026 USNews7.com" in home
    assert "<h2>Sections</h2>" in home
    assert "<h2>War &amp; Conflicts</h2>" in home
    # No source name anywhere (fixture sources are "Source
    # src-world"); no newsletter/signup. The RSS alternate link
    # in <head> is intentional (feed.xml discovery).
    assert "Source src-world" not in home
    assert "newsletter" not in home.lower()
    assert "Subscribe" not in home
    assert 'title="USNews7 RSS" href="/feed.xml"' in home
    # Light theme only, red accent.
    assert 'content="light only"' in home
    assert "#e0182d" in home.lower()


# ---------------------------------------------------------------------------
# T40.2 — major-only: commerce stays off the homepage.
# ---------------------------------------------------------------------------

def test_t40_2_homepage_major_only_commerce_excluded(tmp_path):
    fresh_at = _now_naive() - timedelta(hours=1)
    _, out_dir, slugs = _publish_set(tmp_path, [
        {"title": "These Cyber Monday deals on kitchen appliances "
                  "are a recipe for success",
         "url": "https://example.com/deals/1",
         "published_at": fresh_at, "category": "world"},
        {"title": "World news story after the deals piece",
         "url": "https://example.com/world/9",
         "published_at": fresh_at - timedelta(minutes=5),
         "category": "world"},
    ])
    home = _read(out_dir, "index.html")
    # The commerce story is NOT on the homepage (owner law).
    assert "Cyber Monday deals on kitchen appliances" not in home
    assert f'/article/{slugs[0]}/' not in home
    # The news story IS on the homepage.
    assert "World news story after the deals piece" in home
    assert f'/article/{slugs[1]}/' in home
    # ... but the commerce story still has its section page listing
    # (the rule is a homepage rule, not a build exclusion).
    world = _read(out_dir, "world", "index.html")
    assert "Cyber Monday deals on kitchen appliances" in world
    assert f'/article/{slugs[0]}/' in world


# ---------------------------------------------------------------------------
# T40.3 — titles verbatim, never shortened.
# ---------------------------------------------------------------------------

def test_t40_3_homepage_title_verbatim_long_headline(tmp_path):
    long_title = (
        "Ministers reach a late-night agreement on the new climate "
        "fund after three days of talks that ran past midnight in "
        "the capital and into the early hours of the morning")
    _, out_dir, _ = _publish_set(tmp_path, [
        {"title": long_title,
         "url": "https://example.com/world/long",
         "published_at": _now_naive() - timedelta(hours=1),
         "category": "world"},
    ])
    home = _read(out_dir, "index.html")
    assert long_title in home
    # No truncation marker on the title.
    assert (long_title[:60] + "…") not in home


# ---------------------------------------------------------------------------
# T40.4 — SPA compatibility: bundle tags in, off-site tags out.
# ---------------------------------------------------------------------------

def test_t40_4a_homepage_with_vite_dist_carries_spa_tags(tmp_path):
    vite = _fake_vite_dist(tmp_path)
    _, out_dir, _ = _home_fixture(tmp_path)
    # Rebuild the same DB with the Vite build present.
    db_path = tmp_path / "test.db"
    # _publish_set built test.db in tmp_path; rebuild from it.
    stats = build_site(db_path, out_dir, site_url=SITE_URL,
                       brand="USNews7", settings=SETTINGS,
                       vite_dist=vite)
    assert stats["homepage_stories"] == 3
    home = _read(out_dir, "index.html")
    assert ('<script type="module" crossorigin '
            'src="./assets/index-ABC123.js"></script>') in home
    assert ('<link rel="stylesheet" crossorigin '
            'href="./assets/style-DEF456.css">') in home
    # The stories are still in the raw HTML alongside the tags.
    assert "World story one breaks overnight" in home
    assert '<div id="root">' in home
    # The whole page sits inside #root (footer closes before the
    # root div does), so createRoot takes the page over with JS.
    assert home.index('<footer class="site-footer">') < home.index(
        "</div>\n</body>")


def test_t40_4b_homepage_without_vite_dist_has_no_scripts(tmp_path):
    _, out_dir, _ = _home_fixture(tmp_path)
    home = _read(out_dir, "index.html")
    # No executable JS without the Vite bundle: the only <script>s
    # are the WebSite JSON-LD data block (Fix #64) and the GA4 pair
    # (2026-12-03, async analytics — the page renders without JS).
    assert home.count("<script") == 3
    assert '<script type="application/ld+json">' in home
    assert "googletagmanager.com/gtag/js?id=G-L5SN3RPDP7" in home
    assert "gtag('config', 'G-L5SN3RPDP7')" in home
    assert "World story one breaks overnight" in home


def test_t40_4c_spa_tags_rejects_offsite_and_non_asset_tags(tmp_path):
    vite = tmp_path / "vite-dist"
    vite.mkdir()
    (vite / "index.html").write_text(
        "<!DOCTYPE html><html><head>"
        "<script type=\"module\" crossorigin "
        "src=\"https://evil.example/x.js\"></script>"
        "<script type=\"module\" crossorigin "
        "src=\"./assets/index-OK.js\"></script>"
        "<link rel=\"stylesheet\" crossorigin "
        "href=\"/other/style.css\">"
        "<link rel=\"stylesheet\" crossorigin "
        "href=\"./assets/style-OK.css\">"
        "</head><body></body></html>",
        encoding="utf-8")
    tags = _spa_tags(vite)
    assert "evil.example" not in tags
    assert "/other/style.css" not in tags
    assert "./assets/index-OK.js" in tags
    assert "./assets/style-OK.css" in tags
    # Missing dir / missing shell -> no tags, never a crash.
    assert _spa_tags(None) == ""
    assert _spa_tags(tmp_path / "no-such-dir") == ""


def test_t40_4d_render_homepage_direct_empty_state(tmp_path):
    page = _render_homepage(stories=[], site_url=SITE_URL,
                            brand="USNews7")
    assert "No stories yet." in page
    assert '<footer class="site-footer">' in page
    assert '<nav class="masthead-nav" aria-label="Sections">' in page


# ---------------------------------------------------------------------------
# T40.5 — --homepage-only: the deploy step after the Vite merge.
# ---------------------------------------------------------------------------

def test_t40_5_homepage_only_restores_after_vite_merge(tmp_path):
    vite = _fake_vite_dist(tmp_path)
    _, out_dir, slugs = _home_fixture(tmp_path)
    article_before = _read(out_dir, "article", slugs[0], "index.html")
    world_before = _read(out_dir, "world", "index.html")
    # The Vite merge overwrites dist/index.html with the shell.
    (out_dir / "index.html").write_text(VITE_SHELL, encoding="utf-8")
    assert '<div id="root"></div>' in _read(out_dir, "index.html")
    # The homepage-only step runs last and writes it back.
    rc = main(["--out", str(out_dir), "--homepage-only",
               "--vite-dist", str(vite)])
    assert rc == 0
    home = _read(out_dir, "index.html")
    assert "World story one breaks overnight" in home
    assert f'/article/{slugs[0]}/' in home
    assert '<div id="root"></div>' not in home
    assert "./assets/index-ABC123.js" in home
    assert "./assets/style-DEF456.css" in home
    # Other routes are byte-identical: the step touches only
    # index.html.
    assert _read(out_dir, "article", slugs[0], "index.html") \
        == article_before
    assert _read(out_dir, "world", "index.html") == world_before


def test_t40_5b_homepage_only_without_newsroom_exits_2(tmp_path):
    empty_out = tmp_path / "empty-dist"
    empty_out.mkdir()
    rc = main(["--out", str(empty_out), "--homepage-only"])
    assert rc == 2
    assert not (empty_out / "index.html").exists()


def test_t40_5c_build_homepage_only_direct(tmp_path):
    _, out_dir, _ = _home_fixture(tmp_path)
    (out_dir / "index.html").write_text(VITE_SHELL, encoding="utf-8")
    stats = build_homepage_only(out_dir, site_url=SITE_URL,
                                brand="USNews7")
    assert stats["homepage_stories"] == 3
    assert "World story one breaks overnight" in _read(
        out_dir, "index.html")


# ---------------------------------------------------------------------------
# T40.6 — empty database still builds a homepage.
# ---------------------------------------------------------------------------

def test_t40_6_homepage_empty_db(tmp_path):
    db_path = _migrated_db(tmp_path)
    out_dir = tmp_path / "dist"
    stats = build_site(db_path, out_dir, site_url=SITE_URL,
                       brand="USNews7", settings=SETTINGS)
    assert stats["homepage_stories"] == 0
    home = _read(out_dir, "index.html")
    assert "No stories yet." in home
    assert '<nav class="masthead-nav" aria-label="Sections">' in home
    assert '<footer class="site-footer">' in home
    assert _title_tag(home) == (
        "USNews7 — News from around the world, as it happens")
