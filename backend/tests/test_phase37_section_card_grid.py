"""Phase 37 tests — section/topic pages are a proper card grid.

Owner order 2026-12-02 ~14:10 PKT (screenshot of the AI category
page on his monitor): the category pages look scattered — a lead
story on top, then a vertical river list with small thumbnails on
the right — and he wants them to fit properly: proper image cards,
horizontally side by side, aligned with their titles.

Current layout (before this phase): the static section/topic pages
(``_render_section_page``) rendered the lead story as a feature
card and the rest as river rows (``.story-row``: text left, a
160px thumbnail right); the SPA Section.jsx / Topic.jsx rendered
a feature + one card in a 2-column ``.section-grid`` and the rest
as ``RiverItem`` rows. Menu links are plain URLs (``/ai/``,
``/world/``, ``/topic/<slug>/``) pointing at the real static
pages, so the static page is what the owner sees — but both
renderers are redesigned so the pages look the same whichever
route he takes.

Fix (this phase, static ``_CHROME_CSS`` + ``_render_section_page``
and SPA ``app.css`` + Section.jsx / Topic.jsx):

* T37.1 — Static section page: lead feature card on top, the
  rest in a ``.section-grid`` of ``.section-card`` articles —
  image on top, tag, title, date, dek. No river rows anywhere.
* T37.2 — Static CSS: the grid is 3 columns on desktop, 2 at
  <=1100px, 1 at <=860px (same breakpoints as the SPA); card
  images are 16/9; titles are clamped to 5 lines over a 3-line
  min-height and deks to 6 lines (Phase 41: the old 3-line
  clamps cut 8/462 titles and 115/462 deks on desktop), so every
  card in a row lines up. No ``.story-row`` rules remain.
* T37.3 — Topic pages render the same grid as section pages.
* T37.4 — SPA Section.jsx / Topic.jsx: full-width feature card
  on top, the rest as ``StoryCard`` cards in a
  ``.section-card-grid``; no ``RiverItem`` on category pages
  (RiverItem stays for the homepage Latest river and Saved).
* T37.5 — SPA CSS: the card grid is 3/2/1 columns at the same
  breakpoints; grid card art is 16/9; grid titles are clamped
  to 3 lines over a 3-line min-height; the feature art is 16/9
  with a 34px title (matching the static feature); a no-photo
  card keeps a neutral 16/9 tile instead of collapsing.

All tests are local: no network calls; every database is a tmp
file; image files are Pillow-generated fixtures. Tests go through
the GENERATED FILES (``out_dir/...``) via :func:`build_site`,
except T37.3 which calls the renderer directly.
"""

from backend.app.sitegen.build import _CHROME_CSS, _render_section_page
from backend.tests.test_phase30_audit_batch import (
    FRONTEND_DIR,
    SITE_URL,
    _read,
)
from backend.tests.test_phase33_section_chrome import _world_fixture


def _spa_css() -> str:
    return (FRONTEND_DIR / "src" / "styles" / "app.css").read_text(
        encoding="utf-8")


def _jsx(name: str) -> str:
    return (FRONTEND_DIR / "src" / "pages" / name).read_text(
        encoding="utf-8")


# ---------------------------------------------------------------------------
# T37.1 — static section page: feature + card grid, no river rows.
# ---------------------------------------------------------------------------

def test_t37_1_static_section_page_is_feature_plus_card_grid(tmp_path):
    _, out_dir, _ = _world_fixture(tmp_path)
    world = _read(out_dir, "world", "index.html")
    # Lead story is a full-width feature card with its photo.
    assert '<article class="story-feature">' in world
    # The rest are uniform cards in a grid, not river rows.
    assert '<div class="section-grid">' in world
    assert world.count('<article class="section-card">') == 2
    assert world.count("<article") == 3  # 1 feature + 2 grid cards
    assert 'class="story-row' not in world
    assert 'class="thumb"' not in world
    # Every card carries a photo on top, title, date and dek.
    assert world.count("<img ") == 3
    for title in ("World story one", "World story two",
                  "World story three"):
        assert title in world
    assert world.count("Dek for World story") == 3
    # The grid comes after the feature, before the footer.
    assert (world.index('class="section-grid"')
            > world.index('class="story-feature"'))
    assert (world.index('class="section-grid"')
            < world.index('<footer class="site-footer">'))
    # Section head, two-line menu and footer are untouched.
    assert "<h1>World</h1>" in world
    assert '<nav class="masthead-nav" aria-label="Sections">' in world
    assert '<footer class="site-footer">' in world


# ---------------------------------------------------------------------------
# T37.2 — static CSS: 3/2/1 columns, 16/9 images, aligned titles.
# ---------------------------------------------------------------------------

def test_t37_2_static_grid_css_columns_aspect_and_alignment():
    css = _CHROME_CSS
    # 3 columns on desktop.
    assert (".section-grid{display:grid;grid-template-columns:"
            "repeat(3,minmax(0,1fr));") in css
    # 2 columns at <=1100px, 1 column at <=860px (SPA parity).
    assert ("@media (max-width:1100px){" in css
            and ".section-grid{grid-template-columns:"
            "repeat(2,minmax(0,1fr));}" in css)
    # 1 column at <=860px (SPA parity). Phase 41 (T-10) adds the
    # min-height:0 + dek-unclamp rules to the same block, so the
    # grid rule is pinned on its own, not as the block's end.
    assert "@media (max-width:860px){" in css
    assert (".section-grid{grid-template-columns:minmax(0,1fr);}"
            in css)
    # Card images are 16/9, same height on every card.
    assert (".section-card .card-photo img{width:100%;"
            "aspect-ratio:16/9;object-fit:cover;") in css
    # Titles: clamped to 5 lines over a 3-line min-height, so the
    # date and dek start at the same height in every card of a row.
    # Phase 41 (T-03): 3 lines cut 8/462 titles on desktop and
    # 34/462 on mobile (measured); 5 lines covers the longest live
    # title (204 ch) at both widths.
    assert ".section-card h3{" in css
    assert "min-height:calc(1.35em * 3);" in css
    assert "-webkit-line-clamp:5" in css
    # Deks are clamped to 6 lines (Phase 41, T-04): 3 lines cut
    # 115/462 on desktop and 206/462 on mobile; 6 covers the
    # longest live dek (340 ch) on desktop, and below 860px the
    # dek is unclamped entirely (stacked list, no row to align).
    assert (".section-card .dek{font-family:'Libre Caslon Text'") in css
    assert "-webkit-line-clamp:6" in css
    # No river-row rules remain anywhere in the static stylesheet.
    assert ".story-row" not in css
    assert "class=\"thumb\"" not in css


# ---------------------------------------------------------------------------
# T37.3 — topic pages render the same grid as section pages.
# ---------------------------------------------------------------------------

def test_t37_3_topic_page_uses_the_same_card_grid():
    page = _render_section_page(
        kind="topic", page_slug="israel-vs-gaza",
        label="Israel vs Gaza",
        blurb="The war in Gaza and the wider conflict.",
        stories=[
            {"title": f"Gaza story {i}",
             "url": f"{SITE_URL}/article/g{i}/",
             "published": "02 December 2026",
             "dek": f"Dek for Gaza story {i}.",
             "image": f"https://example.com/g{i}/img.jpg",
             "image_alt": f"Gaza story {i}", "section": "world",
             "section_label": "World", "section_url": "/world/"}
            for i in range(4)
        ],
        site_url=SITE_URL, brand="USNews7")
    assert '<article class="story-feature">' in page
    assert '<div class="section-grid">' in page
    assert page.count('<article class="section-card">') == 3
    assert 'class="story-row' not in page
    assert "<h1>Israel vs Gaza</h1>" in page
    assert '<footer class="site-footer">' in page


# ---------------------------------------------------------------------------
# T37.4 — SPA Section/Topic pages: feature + card grid, no river.
# ---------------------------------------------------------------------------

def test_t37_4_spa_section_and_topic_pages_use_card_grid():
    for name in ("Section.jsx", "Topic.jsx"):
        page = _jsx(name)
        # Full-width feature card on top, the rest as cards in a grid.
        assert '<div className="wrap section-feature">' in page
        assert '<div className="wrap section-card-grid">' in page
        assert ('<StoryCard key={s.id} story={s} variant="card" />'
                in page)
        # The river list is gone from category pages (RiverItem
        # stays for the homepage Latest river and Saved).
        assert "RiverItem" not in page
        assert "section-river" not in page
        assert "section-grid" not in page
        # The old feature + one-card side-by-side split is gone.
        assert 'variant="card" />}' not in page
        assert "second" not in page


# ---------------------------------------------------------------------------
# T37.5 — SPA CSS: 3/2/1 columns, 16/9 art, aligned titles.
# ---------------------------------------------------------------------------

def test_t37_5_spa_grid_css_columns_aspect_and_alignment():
    css = _spa_css()
    # 3 columns on desktop.
    assert (".section-card-grid { display: grid; "
            "grid-template-columns: repeat(3, minmax(0, 1fr));") in css
    # 2 columns at <=1100px, 1 column at <=860px (static parity).
    assert (".section-card-grid { grid-template-columns: "
            "repeat(2, minmax(0, 1fr)); }") in css
    assert (".section-card-grid, .more-grid { "
            "grid-template-columns: minmax(0, 1fr); }") in css
    # Grid card art is 16/9, same height on every card.
    assert ".section-card-grid .card-art { aspect-ratio: 16 / 9; }" in css
    # Grid titles: clamped to 3 lines over a 3-line min-height.
    assert (".section-card-grid .card-title { "
            "-webkit-line-clamp: 3; min-height: calc(1.1em * 3); }") in css
    # The feature matches the static feature: 16/9 art, 34px title.
    assert ".section-feature .card-art { aspect-ratio: 16 / 9; }" in css
    assert (".section-feature .story-card.is-feature .card-title { "
            "font-size: clamp(26px, 3vw, 34px); line-height: 1.2; }") in css
    # A no-photo card keeps a neutral 16/9 tile, never collapses.
    assert (".section-card-grid .story-card.is-no-media .card-media { "
            "display: block; aspect-ratio: 16 / 9;") in css
    # The old 2-column section grid is gone.
    assert ".section-grid" not in css
