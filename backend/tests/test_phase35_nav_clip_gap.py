"""Phase 35 tests — the line-2 menu row never clips, and the
article body no longer sits ~200px above "More in".

Owner-visible defect (live visual check 2026-12-02 ~12:41 PKT,
viewport 1919x998): on article pages the line-2 menu row
(WAR & CONFLICTS + 8 war topics) was offset/clipped at both
ends — "& CONFLICTS" on the left, "Syria vs Re" on the right —
on every Fort Hood load and the first AI-article load, while the
homepage showed the full line. The same check found a ~200px
empty white gap between the end of the article body and the
"More in ..." heading on both articles.

Root cause 1 — `justify-content: center` + `overflow-x: auto`
on the nav rows. A centred row that overflows its box clips
BOTH ends: the left overflow is unreachable, because scrollLeft
cannot go negative. Measured with the real Inter Tight woff2
(T35.5): the war row is ~1054px wide at a 1919px viewport, but
the TopBar nav column (between the logo and the tools) is only
~989px — so the row OVERFLOWS even on desktop, by ~65px
(~150px in the Arial fallback before the webfont loads). The
masthead row fits (1320px box), so the homepage never showed it.

Root cause 2 — the 120px bottom padding on `.story-layout`
(SPA `body:has(.dock)` rule + static template) was dead space:
the fixed dock is ~54px tall at bottom:22px (covers the bottom
~76px of the viewport) and the "More in" section follows the
body with its own 72px top padding, so the tail already has
scroll runway. 120 + 72 + the last paragraph's margin put the
"More in" heading ~228px below the body text.

Fix (this phase, SPA app.css + static _CHROME_CSS):

* T35.1 — TopBar nav rows are shrink-to-fit and centred with
  auto margins (`width: max-content; max-width: 100%;
  margin-inline: auto`) plus `justify-content: safe center`:
  centred when the row fits, left-aligned (scrollable right)
  when it overflows.
* T35.2 — Masthead nav rows use `justify-content: safe center`
  (same guard; their full-width borders stay intact).
* T35.3 — No scrollable nav row anywhere uses plain
  `justify-content: center` (the clipping pattern), in either
  stylesheet.
* T35.4 — `.story-layout` bottom padding is 32px (32 + 72 =
  104px of clearance above the dock's ~76px zone) in both
  stylesheets; `.more` keeps its 72px top padding.
* T35.5 — The measured geometry: the war row is wider than the
  TopBar nav column at 1919px, so the safe-centering is
  load-bearing, not cosmetic.

All tests are local: no network calls. T35.5 reads the bundled
Inter Tight woff2 with fontTools (skipped if fontTools is not
installed).
"""

import re

import pytest

from backend.app.sitegen.build import TOPIC_PAGES, _CHROME_CSS
from backend.tests.test_phase30_audit_batch import FRONTEND_DIR


def _spa_css() -> str:
    return (FRONTEND_DIR / "src" / "styles" / "app.css").read_text(
        encoding="utf-8")


def _rule(css: str, selector: str) -> str:
    """The declaration block for ``selector`` (first match).

    Whitespace-tolerant: the SPA stylesheet writes
    ``.a, .b { ... }`` while the static stylesheet writes
    ``.a,.b{...}``.
    """
    pattern = re.escape(selector).replace("\\ ", r"\s*")
    match = re.search(pattern + r"\s*\{([^}]*)\}", css)
    assert match, f"{selector} rule missing"
    return match.group(1)


def _scrollable_rules(css: str) -> list[str]:
    """Every rule block that scrolls horizontally."""
    return [m.group(2) for m in re.finditer(
        r"([^{}]*)\{([^{}]*overflow-x:\s*auto[^{}]*)\}", css)]


# ---------------------------------------------------------------------------
# T35.1 — TopBar nav rows: shrink-to-fit + auto margins + safe center.
# ---------------------------------------------------------------------------

def test_t35_1_topbar_rows_shrink_to_fit_and_safe_center():
    for name, css in (("SPA", _spa_css()), ("static", _CHROME_CSS)):
        block = _rule(css, ".topbar-nav, .topbar-nav-war")
        assert "overflow-x: auto" in block or "overflow-x:auto" in block, name
        assert "width: max-content" in block or "width:max-content" in block, name
        assert "max-width: 100%" in block or "max-width:100%" in block, name
        assert "margin-inline: auto" in block or "margin-inline:auto" in block, name
        assert re.search(r"justify-content:\s*safe center", block), name
        assert not re.search(r"justify-content:\s*center;", block), name


# ---------------------------------------------------------------------------
# T35.2 — Masthead nav rows use safe center (borders stay full-width).
# ---------------------------------------------------------------------------

def test_t35_2_masthead_rows_use_safe_center():
    for name, css in (("SPA", _spa_css()), ("static", _CHROME_CSS)):
        block = _rule(css, ".masthead-nav, .masthead-nav-war")
        assert re.search(r"justify-content:\s*safe center", block), name
        assert not re.search(r"justify-content:\s*center;", block), name
        assert "overflow-x: auto" in block or "overflow-x:auto" in block, name


# ---------------------------------------------------------------------------
# T35.3 — No scrollable row anywhere uses plain justify-content: center.
# ---------------------------------------------------------------------------

def test_t35_3_no_scrollable_row_uses_plain_center():
    for name, css in (("SPA", _spa_css()), ("static", _CHROME_CSS)):
        rules = _scrollable_rules(css)
        assert rules, f"{name}: no scrollable rules found"
        for block in rules:
            assert not re.search(r"justify-content:\s*center;", block), (
                f"{name}: a scrollable row still uses plain "
                f"justify-content: center (clips both ends on "
                f"overflow): {block[:120]}")


# ---------------------------------------------------------------------------
# T35.4 — story-layout bottom padding is 16px; .more keeps 28px.
# (Phase 36 supersedes the Phase 35 values 32px / 72px: the dock
# clearance comes from the More / Up next / footer runway below
# the body, not this padding — the old 32 + 72 left a ~135px dead
# gap before "More in", visual check 2026-12-02.)
# ---------------------------------------------------------------------------

def test_t35_4_story_layout_bottom_padding_is_32px():
    spa = _spa_css()
    match = re.search(
        r"body:has\(\.dock\) \.story-layout \{[^}]*padding-bottom:\s*(\d+)px",
        spa)
    assert match, "SPA dock story-layout rule missing"
    assert int(match.group(1)) == 16, match.group(1)
    assert "padding-bottom: 120px" not in spa
    assert "padding-bottom: 32px" not in spa

    match = re.search(
        r"\.story-layout\{[^}]*padding:40px 20px (\d+)px", _CHROME_CSS)
    assert match, "static story-layout rule missing"
    assert int(match.group(1)) == 16, match.group(1)

    # The section rhythm itself: .more now opens with 28px top
    # padding in both stylesheets (Phase 36, was 72px).
    for name, css in (("SPA", spa), ("static", _CHROME_CSS)):
        more = _rule(css, ".more")
        assert re.search(r"padding[^;]*28px", more), name


# ---------------------------------------------------------------------------
# T35.5 — Measured geometry (Phase 36 supersedes the Phase 35
# overflow): the war row at 13px links and 12px gaps now FITS the
# TopBar nav column at a 1919px viewport with headroom to spare,
# so the safe-centering is a narrow-viewport guard, not the thing
# holding the desktop layout together. (Phase 35 measured the
# 13.5px / 20px-gap row at ~1054px vs a ~989px column — wider,
# which is why the right end clipped on every article load.)
# ---------------------------------------------------------------------------

def _text_width(font, text: str, px: float) -> float:
    upm = font["head"].unitsPerEm
    cmap = font.getBestCmap()
    hmtx = font["hmtx"]
    total = 0
    for ch in text:
        glyph = cmap.get(ord(ch))
        if glyph is None:
            continue
        total += hmtx[glyph][0]
    return total / upm * px


def test_t35_5_war_row_wider_than_topbar_nav_column():
    fontTools = pytest.importorskip("fontTools")
    from fontTools.ttLib import TTFont
    from fontTools.varLib.instancer import instantiateVariableFont

    fonts = FRONTEND_DIR / "src" / "assets" / "fonts"
    inter = fonts / "inter-tight-latin-wght-normal.woff2"

    def load(wght: int):
        font = TTFont(str(inter))
        instantiateVariableFont(font, {"wght": wght}, inplace=True)
        return font

    it500 = load(500)
    it600 = load(600)
    it800 = load(800)
    serif_italic = TTFont(
        str(fonts / "instrument-serif-latin-400-italic.woff2"))

    labels = [label for _, label, _ in TOPIC_PAGES.values()]
    assert len(labels) == 8, labels
    # 13px/500 topics (+4px link padding) and the 12px/600
    # "WAR & CONFLICTS" label (+0.06em letter-spacing), 8 gaps of
    # clamp(8px, 1vw, 12px) = 12px at a 1919px viewport.
    gap = 12.0
    label_w = _text_width(it600, "WAR & CONFLICTS", 12) + 0.06 * 12 * 15
    topics_w = sum(_text_width(it500, t, 13.0) + 4 for t in labels)
    line2 = label_w + topics_w + gap * 8

    # TopBar nav column at a 1919px viewport: the wrap holds
    # 1320px of content; the logo (~107px) and the tools (two
    # 38px icon buttons + the Latest pill, ~176px) flank it with
    # 24px grid gaps on each side.
    logo_w = (_text_width(it800, "US", 23)
              + _text_width(serif_italic, "News", 23 * 1.14)
              + 23 * 1.08 + 23 * 0.08 + 23 * 0.12)
    tools_w = (38 + 38
               + _text_width(it600, "Latest", 14) + 9 + 9 + 12 + 14
               + 8 * 2)
    nav_col = 1320 - logo_w - tools_w - 24 * 2

    assert line2 < nav_col - 20, (
        f"war row {line2:.1f}px must fit the TopBar nav column "
        f"{nav_col:.1f}px with >=20px to spare at 1919px "
        f"(Phase 36: 13px links, 12px gaps)")
    # And the masthead row (full 1320px box) fits with room.
    assert line2 < 1320, f"war row {line2:.1f}px should fit the masthead"
