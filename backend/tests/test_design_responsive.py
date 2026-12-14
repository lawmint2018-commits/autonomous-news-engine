"""Design audit Phase 2 — Responsive & Mobile fixes (2026-12-03).

Tests for Expert 3's fix list (R-01..R-05, R-07, R-09, R-10, R-12,
L-03, L-19/R-11). All tests are local: no network calls. The fixes
live in the live static stylesheet (``_CHROME_CSS`` in
``backend/app/sitegen/build.py``) and in the <img> emitters — the
SPA stylesheet is a different tree and is not asserted here.
Article titles are never changed by any fix under test.
"""

import re

from backend.app.sitegen.build import (
    _CHROME_CSS,
    _render_article_page,
    _render_section_page,
    _render_static_page,
    _story_card,
    _story_feature,
)

SITE_URL = "https://usnews7.com"


def _style(page: str) -> str:
    if "/assets/chrome-" in page:  # externalised 2026-12-14
        return _CHROME_CSS
    match = re.search(r"<style>(.*?)</style>", page, re.S)
    assert match, "page has no inline <style> block"
    return match.group(1)


def _hub_story(**overrides):
    story = {"title": "Test story with a fairly long headline for cards",
             "url": f"{SITE_URL}/article/test-story/",
             "published": "Dec 3, 2026",
             "dek": "A short dek for the card.",
             "image": "/images/aaa.jpg",
             "image_alt": "A test photo",
             "image_thumb": "/images/aaa-thumb.jpg",
             "image_width": 1280,
             "image_height": 720,
             "thumb_width": 400,
             "section_label": "World",
             "section_url": "/world/"}
    story.update(overrides)
    return story


def _article_page(**story_overrides):
    article = {"slug": "test-story",
               "title": "Test story with a fairly long headline for cards",
               "original_published_at": None, "published_at": None,
               "discovered_at": None, "modified_at": None,
               "image": {"width": 1280, "height": 675}, "tags": [],
               "related": []}
    story = {"section": "world", "topics": [],
             "dek": "A short dek for the card.",
             "summary": ["A short dek for the card."],
             "body": ["First paragraph of the story. It sets the scene.",
                      "Second paragraph with detail. It adds context."],
             "image": "/images/aaa.jpg", "imageAlt": "A test photo",
             "imageThumb": "/images/aaa-thumb.jpg",
             "imageWidth": 1280, "imageHeight": 675, "thumbWidth": 400,
             "readMins": 1}
    story.update(story_overrides)
    return _render_article_page(article, story, site_url=SITE_URL,
                                brand="USNews7")


# ---------------------------------------------------------------------------
# R-01 — article topbar: "Latest" stays on row 1 at <=1100px.
# ---------------------------------------------------------------------------

def test_r01_topbar_latest_stays_on_row_one():
    assert ".topbar-navs{grid-column:1/-1;grid-row:2;}" in _CHROME_CSS
    assert ".topbar-latest{grid-column:2;grid-row:1;}" in _CHROME_CSS
    # The old rule hid the nav rows and left the empty .topbar-navs
    # grid item holding the middle column, which pushed "Latest"
    # onto row 2. It must be gone.
    assert ".topbar-nav,.topbar-nav-war{display:none;}" not in _CHROME_CSS


# ---------------------------------------------------------------------------
# R-02 — persistent navigation on mobile/tablet.
# ---------------------------------------------------------------------------

def test_r02_article_topbar_keeps_scrollable_nav():
    # The nav rows are kept (scrollable) instead of display:none,
    # so the sticky article topbar still navigates at <=1100px.
    assert ".topbar-nav,.topbar-nav-war{display:flex;}" in _CHROME_CSS
    page = _article_page()
    assert 'class="topbar-navs"' in page
    assert 'class="topbar-nav"' in page
    assert 'class="topbar-nav-war"' in page


def test_r02_masthead_sticky_at_1100():
    assert (".masthead{position:sticky;top:0;z-index:60;"
            "background:#060d1c;}") in _CHROME_CSS
    # Logo compacted so the sticky chrome stays small.
    assert ".masthead-logo{padding:12px 20px 10px;}" in _CHROME_CSS
    assert ".masthead .logo{font-size:32px;}" in _CHROME_CSS
    page = _render_section_page(
        kind="section", page_slug="world", label="World",
        blurb="World news.", stories=[_hub_story()],
        site_url=SITE_URL, brand="USNews7")
    assert 'class="masthead"' in page
    assert ".masthead{position:sticky" in _style(page)


# ---------------------------------------------------------------------------
# R-03 — "More in" grid + "Up next" step down like .section-grid.
# ---------------------------------------------------------------------------

def test_r03_more_grid_and_next_step_down():
    css = _CHROME_CSS
    i1100 = css.index("@media (max-width:1100px){")
    i860 = css.index("@media (max-width:860px){")
    # 2 columns at <=1100px, inside the 1100 block.
    i2 = css.index(".more-grid{grid-template-columns:"
                   "repeat(2,minmax(0,1fr));}")
    assert i1100 < i2 < i860
    # 1 column at <=860px, inside the 860 block.
    i1 = css.index(".more-grid{grid-template-columns:"
                   "minmax(0,1fr);}", i860)
    i_next = css.index(".next{grid-template-columns:"
                       "minmax(0,1fr);}", i860)
    assert i860 < i1 and i860 < i_next


# ---------------------------------------------------------------------------
# R-04 — pagination nav is styled.
# ---------------------------------------------------------------------------

def test_r04_pagination_styled():
    assert (".pagination{display:flex;flex-wrap:wrap;align-items:center;"
            "gap:8px;") in _CHROME_CSS
    assert ".pagination a,.pagination .page-prev,.pagination .page-num,.pagination .page-current{" in _CHROME_CSS
    assert "min-height:44px" in _CHROME_CSS
    assert (".pagination .page-current{background:#e0182d;"
            "border-color:#e0182d;color:#fff;}") in _CHROME_CSS
    page = _render_section_page(
        kind="section", page_slug="world", label="World",
        blurb="World news.", stories=[_hub_story()],
        site_url=SITE_URL, brand="USNews7", page=2, total_pages=3)
    assert 'class="pagination"' in page
    assert 'class="page-current"' in page
    assert ".pagination{display:flex" in _style(page)


# ---------------------------------------------------------------------------
# R-05 — hero: 16/9 + top-biased crop.
# ---------------------------------------------------------------------------

def test_r05_hero_16_by_9_top_bias():
    # Phase 8 (hero images, Dec 5, owner order): the hero must FIT
    # — the whole image visible, never a 16/9 cover crop. Natural
    # ratio, capped at 640px tall, object-fit contain. The old
    # 16/9 cover + center-25% rule and the 16/8 centre crop are gone.
    assert (".story-figure img{display:block;width:100%;height:auto;"
            "max-height:640px;object-fit:contain;margin:0 auto;}"
            ) in _CHROME_CSS
    assert (".story-figure img{width:100%;aspect-ratio:16/9;"
            "max-height:760px;object-fit:cover;"
            "object-position:center 25%;}") not in _CHROME_CSS
    # The old 16/8 centre crop is gone.
    assert "aspect-ratio:16/8" not in _CHROME_CSS


# ---------------------------------------------------------------------------
# R-07 — global base guards.
# ---------------------------------------------------------------------------

def test_r07_base_guards():
    assert "*,*::before,*::after{box-sizing:border-box}" in _CHROME_CSS
    assert "html,body{overflow-x:hidden;overflow-x:clip;}" in _CHROME_CSS


# ---------------------------------------------------------------------------
# R-09 — tap targets toward 44px.
# ---------------------------------------------------------------------------

def test_r09_tap_targets():
    assert (".footer-col a{display:flex;align-items:center;"
            "min-height:44px;") in _CHROME_CSS
    # Integration (layout L-12 + responsive R-09): the dock rule
    # keeps layout's live client-side buttons (.dock a,.dock button)
    # at responsive's 44px tap target.
    assert (".dock a,.dock button{display:inline-flex;align-items:center;"
            "gap:8px;") in _CHROME_CSS
    assert "min-height:44px;" in _CHROME_CSS
    # Topbar Latest pill: 12px 16px padding (~45px tall, was ~37px).
    assert "padding:12px 16px;" in _CHROME_CSS
    # Short nav labels ("AI") get a 24px minimum width.
    assert _CHROME_CSS.count("min-width:24px;text-align:center;") == 2


# ---------------------------------------------------------------------------
# R-10 — viewport-fit=cover everywhere + dock safe area.
# ---------------------------------------------------------------------------

def test_r10_viewport_fit_and_safe_area():
    assert "env(safe-area-inset-bottom" in _CHROME_CSS
    assert "bottom:calc(22px + env(safe-area-inset-bottom,0px));" in _CHROME_CSS
    static = _render_static_page(
        path="/about/", page_title="About USNews7",
        description="About the newsroom.", heading="About USNews7",
        intro="We report the news.",
        sections=(("Our newsroom", ("We report the news.",)),),
        site_url=SITE_URL, brand="USNews7")
    assert "viewport-fit=cover" in static
    assert "viewport-fit=cover" in _article_page()
    section = _render_section_page(
        kind="section", page_slug="world", label="World",
        blurb="World news.", stories=[_hub_story()],
        site_url=SITE_URL, brand="USNews7")
    assert "viewport-fit=cover" in section


# ---------------------------------------------------------------------------
# R-12 — article head padding on phones.
# ---------------------------------------------------------------------------

def test_r12_story_head_padding_phones():
    assert ("@media (max-width:760px){.story-head{padding-top:28px;}}"
            in _CHROME_CSS)


# ---------------------------------------------------------------------------
# L-03 — lead feature image eager + fetchpriority high; cards lazy.
# ---------------------------------------------------------------------------

def test_l03_feature_eager_cards_lazy():
    feature = _story_feature(_hub_story(), SITE_URL)
    assert 'loading="eager"' in feature
    assert 'fetchpriority="high"' in feature
    card = _story_card(_hub_story(), SITE_URL)
    assert 'loading="lazy"' in card
    assert "fetchpriority" not in card


# ---------------------------------------------------------------------------
# L-19 / R-11 — width/height + srcset from the existing thumb pipeline.
# ---------------------------------------------------------------------------

def test_l19_feature_and_card_dimensions_and_srcset():
    for html in (_story_feature(_hub_story(), SITE_URL),
                 _story_card(_hub_story(), SITE_URL)):
        assert 'width="1280"' in html
        assert 'height="720"' in html
        assert ('srcset="https://usnews7.com/images/aaa-thumb.jpg 400w, '
                'https://usnews7.com/images/aaa.jpg 1280w"') in html
        assert 'sizes="' in html
    # No thumb produced: plain <img> with dimensions, no srcset.
    no_thumb = _hub_story(image_thumb=None, thumb_width=None)
    card = _story_card(no_thumb, SITE_URL)
    assert 'width="1280"' in card and 'height="720"' in card
    assert "srcset" not in card
    assert "sizes" not in card


def test_l19_hero_srcset_and_fetchpriority():
    page = _article_page()
    match = re.search(
        r'<figure class="story-figure"><img ([^>]+)>', page)
    assert match, "article page has no hero <img>"
    attrs = match.group(1)
    assert 'width="1280"' in attrs and 'height="675"' in attrs
    assert 'srcset="/images/aaa-thumb.jpg 400w, /images/aaa.jpg 1280w"' in attrs
    assert 'sizes="(max-width: 1320px) 100vw, 1320px"' in attrs
    assert 'fetchpriority="high"' in attrs
    # The hero is eager by default: no loading="lazy".
    assert 'loading="lazy"' not in attrs
    # Title verbatim, always.
    assert "Test story with a fairly long headline for cards" in page


def test_l19_hero_without_thumb_has_no_srcset():
    page = _article_page(imageThumb=None, thumbWidth=None)
    match = re.search(
        r'<figure class="story-figure"><img ([^>]+)>', page)
    assert match, "article page has no hero <img>"
    attrs = match.group(1)
    assert 'width="1280"' in attrs and 'height="675"' in attrs
    assert "srcset" not in attrs


# ---------------------------------------------------------------------------
# Guardrail — no #c8102a red anywhere: the layout desk's single-red
# fix (L-17) removed all 5 occurrences this desk's base carried,
# so the count is now 0, not 5. Any red this desk adds is #e0182d.
# ---------------------------------------------------------------------------

def test_no_new_c8102a_red():
    assert _CHROME_CSS.count("#c8102a") == 0
