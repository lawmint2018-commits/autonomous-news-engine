"""Phase 34 tests — the static article pages match the OLD (SPA)
article layout.

Owner order 2026-12-02 ~12:13 PKT: new articles look structurally
and visually different from old articles — "huge design issues,
font issues and other issues" — and the overall website must match
the old articles' layout as it was prior to the last deployment
(Phase 33, deploy d07b397). The diff (see
``~/workspace/usnews7-old-vs-new-layout-diff.md``) disproved the
build hypothesis: ``build_site`` regenerates ALL article pages on
every build, so old and new articles already share one template.
The real split was SPA vs STATIC: clicking a story on the SPA
homepage shows the familiar SPA article page, while a direct
``/article/<slug>/`` URL shows the static page, which used a
different font, a smaller title, no Key points, no drop cap and
no Dock.

Phase 34 rebuilds the static article template on the SPA's article
styles (``frontend/src/components/Article.jsx`` + ``app.css``):

* T34.1 — body font is Libre Caslon Text 19px/1.7 (the SPA's
  reading text; Phase 3 React redesign, was Newsreader), NOT the
  Inter Tight sans Phase 33 put there.
* T34.2 — drop cap on the first paragraph (Libre Caslon Display
  4.2em) and 34px Libre Caslon Display subheads.
* T34.3 — Key points panel: the summary items, dek deduped (the
  SPA's ``keyPoints()`` rule), hidden when empty.
* T34.4 — head: centred 940px, giant Libre Caslon Display title
  (clamp 40–78px), centred italic Libre Caslon Text dek, monogram
  byline with publish date and read time.
* T34.5 — hero is the SPA's 16/8 frame (max-height 760px).
* T34.6 — "More in <Section>" photo cards (not the Phase 30 text
  "Related coverage" list) + the "Up next" full-width next story.
* T34.7 — reader dock: fixed Listen / Save / Share pill linking
  to the SPA story.
* T34.8 — article pages use the compact TopBar (small logo +
  two-line menu), NOT the big masthead; section/topic pages keep
  the big masthead (Phase 33, owner-accepted).
* T34.9 — old and new articles are identical: the same template
  (same style block, same structure) for every article page.
* T34.10 — section/topic pages are unchanged (big masthead, lead
  feature + river rows, full footer).

All tests are local: no network calls; every database is a tmp
file; image files are Pillow-generated fixtures. Tests go through
the GENERATED FILES (``out_dir/...``) via :func:`build_site`,
except T34.3 which calls :func:`_key_points` directly.
"""

import re
from datetime import datetime, timedelta, timezone

from backend.app.services.newest import NEWEST_ONLY_CUTOFF
from backend.app.sitegen.build import _key_points
from backend.tests.test_phase30_audit_batch import (
    SITE_URL,
    _now_naive,
    _publish_set,
    _read,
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


def _style_block(page):
    if "/assets/chrome-" in page:  # externalised 2026-12-14
        from backend.app.sitegen.build import _CHROME_CSS
        return _CHROME_CSS
    match = re.search(r"<style>(.*?)</style>", page, re.DOTALL)
    assert match, "page has no <style> block"
    return match.group(1)


# The body text the Key points tests use: real sentences (the
# fixture's "word word ..." filler has no sentence boundary, so
# the newsroom's _first_sentence finds no usable sentence and the
# summary comes out empty — see _SENT_RE in newsroom.py, which
# only splits before a capital letter).
_KEYPOINTS_BODY = (
    "The council met on Tuesday. It approved the new budget.\n\n"
    "The mayor praised the decision. Residents welcomed the news.\n\n"
    "Work begins next month. The project will take two years.")


def _keypoints_fixture(tmp_path):
    fresh_at = _now_naive() - timedelta(hours=1)
    return _publish_set(tmp_path, [
        {"title": "World story one",
         "url": "https://example.com/world/1",
         "published_at": fresh_at, "category": "world",
         "body": _KEYPOINTS_BODY},
        {"title": "World story two",
         "url": "https://example.com/world/2",
         "published_at": fresh_at - timedelta(minutes=5),
         "category": "world"},
    ])


# ---------------------------------------------------------------------------
# T34.1 — body font is Newsreader 19px/1.7 (the SPA's reading text).
# ---------------------------------------------------------------------------

def test_t34_1_body_font_is_newsreader_19px_17(tmp_path):
    _, out_dir, slugs = _world_fixture(tmp_path)
    page = _read(out_dir, "article", slugs[0], "index.html")
    css = _style_block(page)
    # The SPA's reading text: Libre Caslon Text 19px/1.7, ink
    # #0b1a33 (Phase 3 React redesign: was Newsreader / #1d1f24).
    # Phase 41 (T-14) adds overflow-wrap to the same rule.
    assert (".story-body{font-family:'Libre Caslon Text',"
            "'Iowan Old Style',Georgia,serif;font-size:19px;"
            "line-height:1.7;color:#0b1a33;"
            "overflow-wrap:break-word;}") in css
    # The Phase 33 article body inherited the Inter Tight sans
    # (16px/1.55) — no article rule may still do that.
    assert "article p{margin:0 0 16px;}" not in css
    assert ".story-body{font-family:'Inter Tight'" not in css


# ---------------------------------------------------------------------------
# T34.2 — drop cap + 34px subheads.
# ---------------------------------------------------------------------------

def test_t34_2_drop_cap_and_subheads(tmp_path):
    _, out_dir, slugs = _world_fixture(tmp_path)
    page = _read(out_dir, "article", slugs[0], "index.html")
    css = _style_block(page)
    # Drop cap: Libre Caslon Display 4.2em/0.8, floated left — the
    # SPA's first-letter rule. Phase 41 (T-09) gates it on the
    # .has-dropcap class (long, letter-led opener only), so the
    # selector carries the class; the float itself is unchanged.
    assert (".story-body.has-dropcap>p:first-of-type::first-letter{float:left;"
            "font-family:'Libre Caslon Display','Times New Roman',"
            "Georgia,serif;font-size:4.2em;line-height:.8;") in css
    # Subheads: Libre Caslon Display 34px/1.1 (Phase 33 had 22px/1.35).
    assert (".story-body>h2{font-family:'Libre Caslon Display',"
            "'Times New Roman',Georgia,serif;font-size:34px;"
            "line-height:1.1;") in css


# ---------------------------------------------------------------------------
# T34.3 — Key points panel: summary items, dek deduped, hidden
# when empty (the SPA's keyPoints() rule).
# ---------------------------------------------------------------------------

def test_t34_3a_key_points_dedupe_against_dek():
    story = {"dek": "The dek sentence.",
             "summary": ["The dek sentence.", "Point two.",
                         "Point three."]}
    assert _key_points(story) == ["Point two.", "Point three."]


def test_t34_3b_key_points_empty_when_only_dek_or_empty():
    assert _key_points({"dek": "Dek.", "summary": ["Dek."]}) == []
    assert _key_points({"dek": "Dek.", "summary": []}) == []
    assert _key_points({"dek": "Dek.", "summary": None}) == []
    assert _key_points({"dek": None, "summary": []}) == []


def test_t34_3c_key_points_drops_exact_duplicates():
    story = {"dek": "Dek.",
             "summary": ["Point one.", "Point one.", "Point two."]}
    assert _key_points(story) == ["Point one.", "Point two."]


def test_t34_3d_key_points_panel_renders(tmp_path):
    _, out_dir, slugs = _keypoints_fixture(tmp_path)
    page = _read(out_dir, "article", slugs[0], "index.html")
    # The panel renders above the body with the three summary
    # points (none of them is the dek, so none is deduped).
    assert '<aside class="keypoints" aria-label="Key points">' in page
    assert "<h2>Key points</h2>" in page
    for point in ("Marker 0 alpha: the story reports the latest "
                  "developments in full.",
                  "The mayor praised the decision.",
                  "Work begins next month."):
        assert f"<li>{point}</li>" in page
    # The dek itself is NOT a key point.
    assert "<li>Dek for World story one.</li>" not in page


def test_t34_3e_key_points_panel_hidden_when_summary_empty(tmp_path):
    # The plain fixture's summary is empty (the "word word ..."
    # filler has no usable sentence), so no panel renders — the
    # SPA hides it the same way.
    _, out_dir, slugs = _world_fixture(tmp_path)
    page = _read(out_dir, "article", slugs[0], "index.html")
    assert '<aside class="keypoints"' not in page


# ---------------------------------------------------------------------------
# T34.4 — head: centred 940px, giant title, italic dek, monogram
# byline with publish date and read time.
# ---------------------------------------------------------------------------

def test_t34_4_head_matches_spa(tmp_path):
    _, out_dir, slugs = _world_fixture(tmp_path)
    page = _read(out_dir, "article", slugs[0], "index.html")
    css = _style_block(page)
    # Centred 940px head.
    assert (".story-head{max-width:940px;margin:0 auto;"
            "padding:48px 20px 8px;text-align:center;}") in css
    # Giant Libre Caslon Display title (clamp 40–78px), not the
    # Phase 33 32px left-aligned one. Phase 41 (T-05): leading
    # 1.05 with text-wrap:balance (was 1.0, orphaned last words).
    assert (".story-title{font-family:'Libre Caslon Display',"
            "'Times New Roman',Georgia,serif;"
            "font-size:clamp(40px,5.6vw,78px);line-height:1.05;") in css
    assert '<h1 class="story-title">World story one</h1>' in page
    # Centred italic Libre Caslon Text dek, 44ch measure.
    assert (".story-dek{margin:22px auto 0;max-width:44ch;"
            "font-family:'Libre Caslon Text','Iowan Old Style',Georgia,serif;"
            "font-style:italic;") in css
    assert '<p class="story-dek">Dek for World story one.</p>' in page
    # Monogram byline: black "US" circle + name + role line with
    # publish date and read time (Phase 33 had text only, no
    # monogram, no read time).
    assert '<span class="monogram" aria-hidden="true">US</span>' in page
    assert '<p class="byline-name">By USNews7 Newsroom</p>' in page
    assert "Published" in page
    assert "min read" in page


# ---------------------------------------------------------------------------
# T34.5 — hero is a 16/9 frame (max-height 760px), cropped toward
# the top (design audit 2026-12-03, R-05: was 16/8 centre-cropped,
# which cut ~50% off the Fort Hood photo).
# ---------------------------------------------------------------------------

def test_t34_5_hero_is_16_by_9_frame(tmp_path):
    _, out_dir, slugs = _world_fixture(tmp_path)
    page = _read(out_dir, "article", slugs[0], "index.html")
    css = _style_block(page)
    # Phase 8 (hero images, Dec 5, owner order): the hero fits
    # whole (contain), not a 16/9 cover crop.
    assert (".story-figure img{display:block;width:100%;height:auto;"
            "max-height:640px;object-fit:contain;margin:0 auto;}"
            ) in css
    assert '<figure class="story-figure">' in page


# ---------------------------------------------------------------------------
# T34.6 — "More in <Section>" photo cards + "Up next".
# ---------------------------------------------------------------------------

def test_t34_6_more_cards_and_up_next(tmp_path):
    _, out_dir, slugs = _world_fixture(tmp_path)
    page = _read(out_dir, "article", slugs[0], "index.html")
    # "More in World" band with a "See all" section link.
    assert '<section class="more" aria-label="More in this section">' in page
    assert "<h2>More in World</h2>" in page
    assert '<a href="/world/">See all</a>' in page
    # The cards are photo cards (the Phase 30 text "Related
    # coverage" list is gone) — each related story links to its
    # static article page and shows its photo.
    assert page.count('<article class="more-card">') == 2
    assert "https://usnews7.com/images/hero-1.jpg" in page
    assert "https://usnews7.com/images/hero-2.jpg" in page
    assert "Related coverage" not in page
    # "Up next": the next-newest article, full-width, with its
    # title and photo.
    assert '<a class="next"' in page
    assert '<p class="next-label">Up next</p>' in page
    assert "World story two" in page


def test_t34_6b_oldest_article_has_no_up_next(tmp_path):
    # The oldest article has no next-newest story, so no Up next
    # renders — but its More band still shows the newer stories.
    _, out_dir, slugs = _world_fixture(tmp_path)
    page = _read(out_dir, "article", slugs[-1], "index.html")
    assert '<a class="next"' not in page
    assert "Up next" not in page
    assert "More in World" in page


# ---------------------------------------------------------------------------
# T34.7 — reader dock: fixed Listen / Save / Share pill.
# ---------------------------------------------------------------------------

def test_t34_7_reader_dock(tmp_path):
    _, out_dir, slugs = _world_fixture(tmp_path)
    page = _read(out_dir, "article", slugs[0], "index.html")
    css = _style_block(page)
    assert (".dock{position:fixed;left:50%;"
            "bottom:calc(22px + env(safe-area-inset-bottom,0px));"
            "transform:translateX(-50%);") in css
    # Design audit 2026-12-03 (R-10): the dock clears the iPhone
    # home indicator via the safe-area inset (was a flat 22px).
    assert ('<div class="dock" role="toolbar" '
            'aria-label="Story tools">') in page
    # Design/layout L-12: the dock buttons are real client-side
    # tools now (buttons + inline script), NOT dead links to the
    # SPA story anchor — the old href="/#story-..." pins were
    # removed with the dead links.
    for action in ("listen", "save", "share"):
        assert f'data-dock-action="{action}"' in page
    assert 'href="/#story-' not in page
    assert "navigator.share" in page
    assert "speechSynthesis" in page
    assert "usnews7-saved" in page


# ---------------------------------------------------------------------------
# T34.8 — article pages use the compact TopBar; section/topic
# pages keep the big masthead.
# ---------------------------------------------------------------------------

def test_t34_8_article_topbar_section_masthead(tmp_path):
    _, out_dir, slugs = _world_fixture(tmp_path)
    page = _read(out_dir, "article", slugs[0], "index.html")
    # Article page: compact TopBar (small logo + two-line menu),
    # NOT the big masthead.
    assert '<header class="topbar">' in page
    assert '<a class="topbar-logo" href="/" aria-label="USNews7 home">' in page
    assert '<span class="topbar-nav">' in page
    assert '<span class="topbar-nav-war">' in page
    assert '<a href="/world/" aria-current="page">World</a>' in page
    assert '<a class="topbar-latest" href="/">Latest</a>' in page
    assert '<header class="masthead">' not in page
    # Section page: the big masthead is unchanged (Phase 33).
    world = _read(out_dir, "world", "index.html")
    assert '<header class="masthead">' in world
    assert '<nav class="masthead-nav" aria-label="Sections">' in world
    assert ('<nav class="masthead-nav-war" '
            'aria-label="War and conflicts">') in world
    assert '<header class="topbar">' not in world


# ---------------------------------------------------------------------------
# T34.9 — old and new articles are identical: the same template
# (same style block, same structure) for every article page.
# ---------------------------------------------------------------------------

def test_t34_9_old_and_new_articles_identical(tmp_path):
    # "Old" = just after the newest-only cutoff (2026-11-30
    # 19:00 UTC — an article before it is refused at publish
    # time), "new" = one hour ago. Both publish; the old one is
    # ~39 hours older than the new one.
    fresh_at = _now_naive() - timedelta(hours=1)
    old_at = NEWEST_ONLY_CUTOFF + timedelta(hours=1)
    _, out_dir, slugs = _publish_set(tmp_path, [
        {"title": "New world story",
         "url": "https://example.com/world/new",
         "published_at": fresh_at, "category": "world"},
        {"title": "Old world story",
         "url": "https://example.com/world/old",
         "published_at": old_at, "category": "world"},
    ])
    new_page = _read(out_dir, "article", slugs[0], "index.html")
    old_page = _read(out_dir, "article", slugs[1], "index.html")
    # The same template: byte-identical style blocks.
    assert _style_block(new_page) == _style_block(old_page)
    # The same structure on both: head, hero, body, More, Dock.
    markers = ('<header class="topbar">',
               '<article class="story">',
               '<header class="story-head">',
               '<h1 class="story-title">',
               '<p class="story-dek">',
               '<span class="monogram" aria-hidden="true">US</span>',
               '<figure class="story-figure">',
               '<div class="story-layout">',
               # Phase 41 (T-09): the div carries has-dropcap when
               # the opener qualifies, so match the opening tag.
               '<div class="story-body',
               '<section class="more"',
               '<div class="dock"',
               '<footer class="site-footer">')
    for marker in markers:
        assert marker in new_page, f"new article missing {marker}"
        assert marker in old_page, f"old article missing {marker}"
    # The old article's page is NOT the Phase 33 template: no
    # kicker, no "Related coverage", no article-tools nav.
    for gone in ('<p class="kicker">', "Related coverage",
                 '<nav class="article-tools"'):
        assert gone not in old_page, f"old article still has {gone}"


# ---------------------------------------------------------------------------
# T34.10 — section/topic pages are not article pages (big masthead,
# lead feature + card grid, full footer; no article chrome).
# ---------------------------------------------------------------------------

def test_t34_10_section_pages_not_article_pages(tmp_path):
    _, out_dir, _ = _world_fixture(tmp_path)
    world = _read(out_dir, "world", "index.html")
    assert '<header class="masthead">' in world
    assert '<article class="story-feature">' in world
    assert '<div class="section-grid">' in world
    assert world.count('<article class="section-card">') == 2
    assert 'class="story-row' not in world
    assert '<footer class="site-footer">' in world
    assert "© 2026 USNews7.com" in world
    # The section page never carries article-page chrome.
    assert '<header class="topbar">' not in world
    assert '<article class="story">' not in world
    assert '<div class="dock"' not in world
