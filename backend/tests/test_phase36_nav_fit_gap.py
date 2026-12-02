"""Phase 36 tests — the line-2 menu row actually FITS the TopBar
nav column, and the gap before "More in" is ~100px, not ~135px.

Owner-visible defect (live visual check 2026-12-02 ~13:04 PKT,
viewport 1919x998): Phase 35 fixed the LEFT end of the line-2
row ("WAR & CONFLICTS" now shows in full) but the RIGHT end was
still clipped on EVERY article load — only "Syria" visible, "vs
Rebels" cut off at the search button (3/3 Fort Hood loads and
the AI article; the homepage showed the full row). The gap before
"More in" was smaller than before but still ~135-150px of white
space (heading ~160-185px below the last body line).

Root cause — Phase 35 changed HOW the overflow is presented,
not WHETHER it overflows. `safe center` + `width: max-content`
left-aligns the row (fixing the left end) but the row is
1053.8px in Inter Tight while the TopBar nav column is only
989.3px, so the last ~65px still sits beyond the visible area,
reachable only by horizontal scrolling — which no reader does.
The row must FIT, not just scroll gracefully.

Fix (this phase, SPA app.css + static _CHROME_CSS):

* T36.1 — Measured geometry: the war row at 13px links and
  12px gaps is ~962px, fitting the 989.3px SPA nav column with
  ~27px to spare at a 1919px viewport (still ~25px with the
  widest topic at weight 600, and ~21px even against the
  static stylesheet's worst-case 983px column).
* T36.2 — The TopBar war row uses 12px gaps and 13px links in
  both stylesheets; the section row keeps its 20px gaps and
  13.5px links (it is only ~716px, so it never overflowed).
* T36.3 — The gap before "More in" is cut to ~100px: `.more`
  top padding 72px -> 28px and `.story-layout` bottom padding
  32px -> 16px in both stylesheets (the dock clearance comes
  from the More / Up next / footer runway below the body, not
  this padding). No 32px story-layout padding remains anywhere.
* T36.4 — The safe-centering guard from Phase 35 is intact
  (narrower viewports still scroll left-aligned, never clip
  both ends).

All tests are local: no network calls. T36.1 reads the bundled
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


def _war_row_width(it500, it600) -> float:
    """War-row width at the Phase 36 values: 13px links, 12px gaps."""
    labels = [label for _, label, _ in TOPIC_PAGES.values()]
    assert len(labels) == 8, labels
    label_w = _text_width(it600, "WAR & CONFLICTS", 12) + 0.06 * 12 * 15
    topics_w = sum(_text_width(it500, t, 13.0) + 4 for t in labels)
    return label_w + topics_w + 12.0 * 8


# ---------------------------------------------------------------------------
# T36.1 — Measured geometry: the war row FITS the TopBar nav column.
# ---------------------------------------------------------------------------

def test_t36_1_war_row_fits_topbar_nav_column():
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

    line2 = _war_row_width(it500, it600)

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
        f"{nav_col:.1f}px with >=20px to spare at 1919px — "
        f"otherwise the right end clips on every article load")
    # Even with the widest topic at weight 600 (the active-page
    # state), the row must still fit.
    labels = [label for _, label, _ in TOPIC_PAGES.values()]
    worst = max(_text_width(it600, t, 13.0)
                - _text_width(it500, t, 13.0) for t in labels)
    assert line2 + worst < nav_col, (
        f"war row {line2:.1f}px + active-topic widening "
        f"{worst:.1f}px must still fit the {nav_col:.1f}px column")
    # And against the static stylesheet's worst-case column
    # (border-box 1360px box -> ~983px), it must fit too.
    assert line2 < 983.2 - 20, (
        f"war row {line2:.1f}px must also fit the static "
        f"worst-case ~983px column")


# ---------------------------------------------------------------------------
# T36.2 — War row: 12px gaps, 13px links (both stylesheets).
# Section row unchanged: 20px gaps, 13.5px links.
# ---------------------------------------------------------------------------

def test_t36_2_war_row_gap_and_font():
    for name, css in (("SPA", _spa_css()), ("static", _CHROME_CSS)):
        # The standalone .topbar-nav-war override rule (not the
        # shared ".topbar-nav, .topbar-nav-war" rule, which keeps
        # the 20px gaps for the section row).
        gap = re.search(
            r"\.topbar-nav-war\s*\{[^}]*gap:\s*4px\s+"
            r"clamp\(8px,\s*1vw,\s*12px\)[^}]*\}", css)
        assert gap, f"{name}: .topbar-nav-war 12px gap override missing"
        font = re.search(
            r"\.topbar-nav-war a\s*\{[^}]*font-size:\s*13px;[^}]*\}",
            css)
        assert font, f"{name}: .topbar-nav-war a 13px override missing"
        # The shared rule still gives the section row its 20px
        # gaps and 13.5px links.
        shared = re.search(
            r"\.topbar-nav,\s*\.topbar-nav-war\s*\{[^}]*"
            r"gap:\s*4px\s+clamp\(10px,\s*1\.2vw,\s*20px\)[^}]*\}",
            css)
        assert shared, f"{name}: shared nav rule lost its 20px gaps"


# ---------------------------------------------------------------------------
# T36.3 — Gap before "More in": .more 28px top, story-layout 16px.
# ---------------------------------------------------------------------------

def test_t36_3_more_gap_is_28px_and_story_tail_is_16px():
    spa = _spa_css()
    more = re.search(r"\.more\s*\{\s*padding-top:\s*(\d+)px", spa)
    assert more, "SPA .more rule missing"
    assert int(more.group(1)) == 28, more.group(1)
    dock = re.search(
        r"body:has\(\.dock\) \.story-layout \{[^}]*"
        r"padding-bottom:\s*(\d+)px", spa)
    assert dock, "SPA dock story-layout rule missing"
    assert int(dock.group(1)) == 16, dock.group(1)
    assert "padding-bottom: 32px" not in spa

    more_s = re.search(r"\.more\{[^}]*padding:(\d+)px 20px 0", _CHROME_CSS)
    assert more_s, "static .more rule missing"
    assert int(more_s.group(1)) == 28, more_s.group(1)
    tail = re.search(
        r"\.story-layout\{[^}]*padding:40px 20px (\d+)px", _CHROME_CSS)
    assert tail, "static story-layout rule missing"
    assert int(tail.group(1)) == 16, tail.group(1)
    assert "padding:40px 20px 32px" not in _CHROME_CSS
    assert "padding:72px 20px 0" not in _CHROME_CSS


# ---------------------------------------------------------------------------
# T36.4 — Safe-centering guard intact (narrow viewports still
# scroll left-aligned, never clip both ends).
# ---------------------------------------------------------------------------

def test_t36_4_safe_centering_guard_intact():
    for name, css in (("SPA", _spa_css()), ("static", _CHROME_CSS)):
        block = re.search(
            r"\.topbar-nav,\s*\.topbar-nav-war\s*\{([^}]*)\}", css)
        assert block, f"{name}: shared TopBar nav rule missing"
        body = block.group(1)
        assert re.search(r"justify-content:\s*safe center", body), name
        assert not re.search(r"justify-content:\s*center;", body), name
        assert "overflow-x" in body and "auto" in body, name
        assert "max-content" in body, name
