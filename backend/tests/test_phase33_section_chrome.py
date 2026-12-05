"""Phase 33 tests — section/topic pages get the site's own chrome.

Owner order 2026-12-02 ~11:33 PKT ("hire expert, diagnose and fix
issues"): the static section/topic pages shipped in Phase 30 as bare
documents — a text brand link, a plain-text story list, one footer
link — and the owner rightly called them messed up (screenshots:
``/topic/israel-vs-gaza/`` and ``/topic/iran-vs-america/`` render
with no menu, no images, no footer). Diagnosis (see
``~/workspace/usnews7-messed-pages-diagnosis.md``): the sitegen
never had shared chrome — each renderer inlined its own minimal
header/footer, and the story entries never carried the photo. The
SPA TopBar had the same problem in miniature: Phase 32 fixed the
homepage Masthead to two rows but left the TopBar (shown on every
inner page) as one crammed combined row.

* T33.1 — section page carries the shared masthead: big wordmark +
  red 7 tile, the TWO-LINE menu (line 1: Home + 11 sections incl.
  AI; line 2: "War & Conflicts" + 8 war topics, all real static
  URLs), current page marked.
* T33.2 — section page story cards carry photos: lead story as a
  feature card with its photo, the rest as a uniform card grid
  (image on top at 16/9); title, date and dek on every card.
* T33.3 — section page carries the full footer: four columns,
  normal-sized wordmark, © line.
* T33.4 — article page carries the compact top bar (Phase 34: the
  SPA TopBar, not the big masthead) + full footer and its BODY is
  the SPA article structure (centred head, giant title, italic
  dek, monogram byline, hero image, body, More cards, Up next,
  reader dock).
* T33.5 — SPA TopBar is two rows (sections, then war) with matching
  CSS; the one combined row is gone.
* T33.6 — empty section page: masthead + footer + honest empty
  state, no story cards.

All tests are local: no network calls; every database is a tmp
file; image files are Pillow-generated fixtures. Tests go through
the GENERATED FILES (``out_dir/...``) via :func:`build_site`,
except T33.2b which calls the renderer directly for the no-photo
case.
"""

import re
from datetime import timedelta
from pathlib import Path

from backend.app.sitegen.build import _render_section_page
from backend.tests.test_phase30_audit_batch import (
    FRONTEND_DIR,
    SITE_URL,
    _now_naive,
    _publish_set,
    _read,
    _title_tag,
)


def _world_fixture(tmp_path):
    """Two fresh World stories (with photos) + one older one."""
    fresh_at = _now_naive() - timedelta(hours=1)
    return _publish_set(tmp_path, [
        {"title": "World story one",
         "url": "https://example.com/world/1",
         "published_at": fresh_at, "category": "world"},
        {"title": "World story two",
         "url": "https://example.com/world/2",
         "published_at": fresh_at - timedelta(minutes=5),
         "category": "world"},
        {"title": "World story three",
         "url": "https://example.com/world/3",
         "published_at": fresh_at - timedelta(minutes=10),
         "category": "world"},
    ])


# ---------------------------------------------------------------------------
# T33.1 — the section page carries the shared masthead (two-line menu).
# ---------------------------------------------------------------------------

def test_t33_1_section_page_shared_masthead_two_line_menu(tmp_path):
    _, out_dir, _ = _world_fixture(tmp_path)
    world = _read(out_dir, "world", "index.html")
    # Big wordmark: "US" + italic "News" + the red 7 tile (inlined SVG).
    assert '<span class="logo-us">US</span>' in world
    assert '<span class="logo-news">News</span>' in world
    assert 'viewBox="0 0 40 40"' in world
    assert 'fill="#E0182D"' in world
    # Two nav rows, in order: sections on line 1, war on line 2.
    assert '<nav class="masthead-nav" aria-label="Sections">' in world
    assert ('<nav class="masthead-nav-war" '
            'aria-label="War and conflicts">') in world
    assert (world.index('aria-label="War and conflicts"')
            > world.index('aria-label="Sections"'))
    # Line 1: Home + all 11 sections (AI included), real static URLs.
    assert '<a href="/">Home</a>' in world
    for sid, label in [("world", "World"), ("us", "U.S."),
                       ("politics", "Politics"), ("business", "Business"),
                       ("tech", "Tech"), ("ai", "AI"),
                       ("science", "Science"), ("health", "Health"),
                       ("sports", "Sports"), ("culture", "Culture"),
                       ("opinion", "Opinion")]:
        assert f'<a href="/{sid}/">{label}</a>' in world, sid
    # Line 2: the label + all 8 war topics, real static URLs.
    assert '<span class="nav-row-label">War &amp; Conflicts</span>' in world
    for slug, label in [("iran-vs-america", "Iran vs America"),
                        ("iran-israel", "Iran vs Israel"),
                        ("ukraine-vs-russia", "Ukraine vs Russia"),
                        ("israel-vs-gaza", "Israel vs Gaza"),
                        ("sudan-vs-rsf", "Sudan vs RSF"),
                        ("myanmar-vs-rebels", "Myanmar vs Rebels"),
                        ("yemen-vs-houthis", "Yemen vs Houthis"),
                        ("syria-vs-rebels", "Syria vs Rebels")]:
        assert (f'<a href="/topic/{slug}/">{label}</a>' in world), slug
    # The current page is marked (World, on /world/).
    assert '<a href="/world/" aria-current="page">World</a>' in world
    # No hash-anchor menu links anywhere on the page.
    assert 'href="/#world"' not in world
    assert 'href="/#topic-' not in world
    # The old bare chrome is gone.
    assert '<a class="brand" href="/">USNews7</a>' not in world


# ---------------------------------------------------------------------------
# T33.2 — story cards carry photos (feature + river rows).
# ---------------------------------------------------------------------------

def test_t33_2_section_page_story_cards_have_photos(tmp_path):
    _, out_dir, slugs = _world_fixture(tmp_path)
    world = _read(out_dir, "world", "index.html")
    # Lead story is a feature card with its photo on top.
    assert '<article class="story-feature">' in world
    assert world.count("<article") == 3  # 1 feature + 2 grid cards
    assert "<img " in world
    # The feature photo is the first story's stored photo (the
    # fixture's local hero image, made absolute by the renderer).
    assert "https://usnews7.com/images/hero-0.jpg" in world
    # Every story is a card with title + date + dek.
    for title in ("World story one", "World story two",
                  "World story three"):
        assert title in world
    assert '<div class="section-grid">' in world
    assert world.count('<article class="section-card">') == 2
    # The river list is gone.
    assert 'class="story-row' not in world
    assert 'class="thumb"' not in world
    # The plain-text list is gone.
    assert '<div class="story">' not in world
    # Section tag links the card to its section.
    assert '<a class="tag" href="/world/">World</a>' in world


def test_t33_2b_story_without_photo_gets_placeholder_tile():
    """A photo-less story never renders a broken <img>: the grid
    card keeps its 16/9 slot as a neutral placeholder tile, so
    the card still lines up with its neighbours."""
    page = _render_section_page(
        kind="section", page_slug="world", label="World",
        blurb="Borders, journeys and news from every continent.",
        stories=[
            {"title": "Photo story", "url": f"{SITE_URL}/article/a/",
             "published": "02 December 2026", "dek": "Has a photo.",
             "image": "https://example.com/a/img.jpg",
             "image_alt": "Photo story", "section": "world",
             "section_label": "World", "section_url": "/world/"},
            {"title": "No-photo story",
             "url": f"{SITE_URL}/article/b/",
             "published": "02 December 2026", "dek": "No photo.",
             "image": None, "image_alt": None, "section": "world",
             "section_label": "World", "section_url": "/world/"},
        ],
        site_url=SITE_URL, brand="USNews7")
    assert page.count("<img ") == 1
    assert "https://example.com/a/img.jpg" in page
    assert "No-photo story" in page
    assert 'class="card-photo no-photo"' in page
    assert 'class="story-row' not in page


# ---------------------------------------------------------------------------
# T33.3 — the section page carries the full footer.
# ---------------------------------------------------------------------------

def test_t33_3_section_page_full_footer(tmp_path):
    _, out_dir, _ = _world_fixture(tmp_path)
    world = _read(out_dir, "world", "index.html")
    assert '<footer class="site-footer">' in world
    # Four columns: About, Sections, War & Conflicts, Your news.
    assert world.count('class="footer-col"') == 3
    assert "News from around the world, as it happens." in world
    # Normal-sized wordmark (the giant 64–214px banner is gone).
    assert 'class="footer-giant"' in world
    assert "© 2026 USNews7.com" in world
    # Fix #25: the footer no longer over-claims photo credits.
    assert ("Photos carry a credit line where one was supplied "
            "with the image.") in world
    # Footer links reach every section and war topic.
    assert '<a href="/ai/">AI</a>' in world
    assert '<a href="/topic/israel-vs-gaza/">Israel vs Gaza</a>' in world
    # The old one-link footer is gone.
    assert "Back to the USNews7 homepage" not in world


# ---------------------------------------------------------------------------
# T33.4 — the article page: compact top bar + SPA article structure.
# (Phase 34: the article page no longer carries the big masthead —
# the old article layout the owner screenshotted is the SPA article
# page, whose header is the compact TopBar. The two-line menu and
# the full footer are unchanged; the body is the SPA's article
# structure — centred head, giant title, italic dek, monogram
# byline, Key points, drop-cap body, More cards, Up next, Dock.)
# ---------------------------------------------------------------------------

def test_t33_4_article_page_shared_chrome_body_unchanged(tmp_path):
    _, out_dir, slugs = _world_fixture(tmp_path)
    page = _read(out_dir, "article", slugs[0], "index.html")
    # Compact top bar (Phase 34): small logo + the same two-line
    # menu as the masthead, section marked current; the big
    # masthead belongs to the homepage and section pages only.
    assert '<header class="topbar">' in page
    assert '<a class="topbar-logo" href="/" aria-label="USNews7 home">' in page
    assert '<span class="topbar-nav">' in page
    assert '<span class="topbar-nav-war">' in page
    assert '<a href="/world/" aria-current="page">World</a>' in page
    assert '<a class="topbar-latest" href="/">Latest</a>' in page
    assert '<header class="masthead">' not in page
    assert '<footer class="site-footer">' in page
    assert "© 2026 USNews7.com" in page
    # The body is the SPA article structure: centred head, giant
    # title, italic dek, monogram byline, hero image, body text,
    # More cards, Up next, reader dock.
    assert '<article class="story">' in page
    assert '<header class="story-head">' in page
    assert '<nav class="crumbs"' in page
    assert '<h1 class="story-title">World story one</h1>' in page
    assert '<p class="story-dek">Dek for World story one.</p>' in page
    assert '<span class="monogram" aria-hidden="true">US</span>' in page
    assert "By USNews7 Newsroom" in page
    assert '<figure class="story-figure">' in page
    assert "Marker 0 alpha" in page
    assert "More in World" in page
    assert '<a class="next"' in page
    assert "Up next" in page
    assert '<div class="dock" role="toolbar" aria-label="Story tools">' in page
    assert "Listen" in page and "Save" in page and "Share" in page
    # Design/layout L-12: the dock buttons are real client-side
    # tools (buttons + inline script), not links to the SPA story
    # anchor.
    assert 'data-dock-action="listen"' in page
    assert 'data-dock-action="save"' in page
    assert 'data-dock-action="share"' in page
    assert 'href="/#story-' not in page
    # The old Phase 30/33 article chrome is gone: no big masthead,
    # no kicker, no "Related coverage" text list, no article-tools
    # nav, no "Read this story in the app" text link.
    assert '<p class="kicker">' not in page
    assert "Related coverage" not in page
    assert '<nav class="article-tools"' not in page
    assert "Read this story in the app" not in page
    # The old bare header/footer are gone.
    assert '<a class="brand" href="/">USNews7</a>' not in page
    assert "Back to the USNews7 homepage" not in page


# ---------------------------------------------------------------------------
# T33.5 — the SPA TopBar is two rows (sections, then war).
# ---------------------------------------------------------------------------

def test_t33_5_topbar_is_two_rows():
    masthead = (FRONTEND_DIR / "src" / "components"
                / "Masthead.jsx").read_text(encoding="utf-8")
    # The one combined row is gone (no NavLinks component, no
    # single combined nav in the TopBar).
    assert "function NavLinks" not in masthead
    assert "<NavLinks" not in masthead
    # TopBar has two nav rows, sections first, war second.
    assert '<nav className="topbar-nav" aria-label="Sections">' in masthead
    assert ('<nav className="topbar-nav-war" '
            'aria-label="War and conflicts">') in masthead
    assert (masthead.index('aria-label="War and conflicts"',
                           masthead.index("TopBar"))
            > masthead.index('aria-label="Sections"',
                             masthead.index("TopBar")))
    assert "<SectionLinks route={route} />" in masthead
    assert "<WarLinks route={route} />" in masthead
    css = (FRONTEND_DIR / "src" / "styles" / "app.css").read_text(
        encoding="utf-8")
    # Both rows exist in the stylesheet, each scrolling, and the
    # spacer matches the taller two-row bar.
    assert ".topbar-nav-war" in css
    assert ".topbar-navs" in css
    spacer = re.search(r"\.topbar-spacer \{ height: (\d+)px; \}", css)
    assert spacer, ".topbar-spacer rule missing"
    assert int(spacer.group(1)) > 63, spacer.group(1)
    # Below 1100px both navs hide (TabBar instead) and the spacer
    # goes back to the one-row height.
    assert ".topbar-nav, .topbar-nav-war { display: none; }" in css


# ---------------------------------------------------------------------------
# T33.6 — empty section page: chrome + honest empty state, no cards.
# ---------------------------------------------------------------------------

def test_t33_6_empty_section_page_chrome_and_empty_state(tmp_path):
    _, out_dir, _ = _world_fixture(tmp_path)
    opinion = _read(out_dir, "opinion", "index.html")
    assert _title_tag(opinion) == ("Opinion News Today — Arguments Worth Having Daily | USNews7")
    assert "No Opinion stories yet" in opinion
    # Phase 8 (story counts, Dec 5, owner order): no count.
    assert "0 stories" not in opinion
    # Still a real site page: masthead, footer, no story cards.
    assert '<nav class="masthead-nav" aria-label="Sections">' in opinion
    assert '<footer class="site-footer">' in opinion
    assert '<article class="story-feature">' not in opinion
    assert 'class="section-card"' not in opinion
    assert '<div class="section-grid">' not in opinion
