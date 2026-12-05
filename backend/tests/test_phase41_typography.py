"""Phase 41 tests — typography & text-flow fixes (Expert 2 desk).

Fixes the 2026-12-03 typography audit (T-01..T-16). All tests are
local: no network calls; every database is a tmp file. Font
measurements use fontTools against the repo's own woff2 files
(same method as the Phase 35 nav test) — the shipped fonts, not
the Times/Arial fallbacks the pages used to render in.

Test IDs (T41.x) match the audit's defect numbers.
"""

import re

import pytest

from backend.app.sitegen.build import (
    _CHROME_CSS,
    _FONT_FILES,
    _dropcap_class,
    _render_article_page,
)
from backend.tests.test_phase30_audit_batch import FRONTEND_DIR, _read
from backend.tests.test_phase33_section_chrome import _world_fixture

FONTS_DIR = FRONTEND_DIR / "src" / "assets" / "fonts"

# Worst-case live card copy (2026-12-03 measurement over all 462
# section cards): the longest titles/deks on the site. Titles are
# quoted verbatim (owner law) — the test pins that the CLAMPS fit
# them, never that the titles change.
WORST_TITLES = [
    # 204 ch: 5 lines in Instrument Serif at 22px (375px and 324px).
    "Federal Reserve Board finalizes rule that will allow U.S. banks "
    "and credit unions to use intermediaries to transfer funds through "
    "the FedNow\u00ae Service, the Federal Reserve\u2019s instant "
    "payments infrastructure",
    # 155 ch: 4 lines in Instrument Serif at 22px.
    "Every aid worker or civilian killed erodes respect for the "
    "international rules of war. Violations must have consequences | "
    "Penny Wong and Mirjana Spoljaric",
]
WORST_DEKS = [
    # 340 ch: 6 lines in Newsreader at 15px (375px desktop).
    "First Lady Melania Trump emphasized the transformative power of "
    "generosity this Christmas, noting that a single act of kindness "
    "toward a child facing adversity can inspire a lifetime of "
    "imagination and innovation. \u201cA simple toy in a child\u2019s "
    "hands opens an entire world of possibility. It creates kindness, "
    "even when life has been difficult.",
    # 323 ch: 6 lines in Newsreader at 15px.
    "In 1823, with America rising to become a superpower and the "
    "leader of the Western Hemisphere, President James Monroe proudly "
    "proclaimed what the world now knows to be an indisputable fact: "
    "The United States of America will never waver in defending its "
    "freedoms, citizens, and national sovereignty from foreign "
    "interference.",
]


def _split_rules(css: str):
    """Top-level (selector, body) pairs of a minified stylesheet.
    Raises on unbalanced braces."""
    rules, i, n = [], 0, len(css)
    while i < n:
        j = css.find("{", i)
        if j == -1:
            assert not css[i:].strip(), f"trailing text: {css[i:i+80]!r}"
            break
        sel = css[i:j].strip()
        depth, k = 1, j + 1
        while k < n and depth:
            if css[k] == "{":
                depth += 1
            elif css[k] == "}":
                depth -= 1
            k += 1
        assert depth == 0, f"unclosed rule: {sel!r}"
        rules.append((sel, css[j + 1:k - 1]))
        i = k
    return rules


def _flat_rules(css: str):
    """Every rule in the sheet, descending into @media blocks.
    A rule body must never contain another rule (the T-01 class
    of bug: an unclosed rule swallows the rules after it)."""
    for sel, body in _split_rules(css):
        if sel.startswith("@media"):
            yield from _flat_rules(body)
        else:
            assert "{" not in body, (
                f"nested rule inside {sel!r}: {body[:80]!r}")
            yield sel, body


def _rule_body(selector: str) -> str:
    bodies = [b for s, b in _flat_rules(_CHROME_CSS) if s == selector]
    assert bodies, f"no {selector} rule in _CHROME_CSS"
    return " ".join(bodies)


def _text_width(font, text: str, px: float) -> float:
    cmap = font.getBestCmap()
    hmtx = font["hmtx"]
    upm = font["head"].unitsPerEm
    total = 0
    for ch in text:
        glyph = cmap.get(ord(ch))
        if glyph is None:
            continue
        total += hmtx[glyph][0]
    return total / upm * px


def _wrap_lines(font, text: str, px: float, width: float) -> int:
    """Greedy word-wrap line count (same method as the audit)."""
    words = text.split()
    if not words:
        return 0
    space = _text_width(font, " ", px)
    lines, cur = 1, 0.0
    for word in words:
        word_w = _text_width(font, word, px)
        add = word_w if cur == 0 else space + word_w
        if cur + add <= width:
            cur += add
        else:
            lines += 1
            cur = word_w
    return lines


# ---------------------------------------------------------------------------
# T41.1 — T-01: the stylesheet parses cleanly; the Q&A rules are
# top-level rules, not swallowed by an unclosed .keypoints.
# ---------------------------------------------------------------------------

def test_t41_1_chrome_css_has_no_nested_or_unclosed_rule():
    rules = list(_flat_rules(_CHROME_CSS))
    assert len(rules) > 100, f"expected a full sheet, got {len(rules)} rules"
    selectors = [s for s, _ in rules]
    for want in (".keypoints", ".qa", ".qa h2", ".qa h3", ".qa p"):
        assert want in selectors, f"{want} is not a top-level rule"
    keypoints = _rule_body(".keypoints")
    # Phase 8 (A6.10): the Key Points panel is a boxed panel now
    # (mist background, full border, radius) — the old two-rules
    # style (border-top 2px + border-bottom 1px, no background)
    # was the audit's complaint. The panel must stay a top-level
    # rule and must not swallow the .qa rules below it.
    assert "background:#f4f6f9" in keypoints
    assert "border:1px solid #dde3ec" in keypoints
    assert "border-radius:12px" in keypoints
    assert ".qa" not in keypoints
    qa = _rule_body(".qa")
    assert "max-width:680px" in qa
    assert "border-top:1px solid #dde3ec" in qa
    assert "font-size:20px" in _rule_body(".qa h2")
    assert "font-size:16px" in _rule_body(".qa h3")


# ---------------------------------------------------------------------------
# T41.2 — T-08: the webfonts ship in dist/fonts/ and _CHROME_CSS
# loads them with font-display:swap; no base64 bundle per page.
# ---------------------------------------------------------------------------

def test_t41_2_fonts_copied_into_dist_and_declared(tmp_path):
    _, out_dir, _ = _world_fixture(tmp_path)
    fonts_out = out_dir / "fonts"
    assert sorted(p.name for p in fonts_out.iterdir()) == sorted(_FONT_FILES)
    for name in _FONT_FILES:
        data = (fonts_out / name).read_bytes()
        assert data[:4] == b"wOF2", f"{name} is not a woff2 file"
    page = _read(out_dir, "world", "index.html")
    assert "@font-face" in page
    assert "font-display:swap" in page
    assert "base64" not in page
    assert len(_CHROME_CSS) < 20000, (
        "the inline sheet must stay small — fonts are files, not inlined")


def test_t41_2_font_face_families_match_spa_names():
    faces = [b for s, b in _flat_rules(_CHROME_CSS) if s == "@font-face"]
    assert len(faces) == 7, f"expected 7 @font-face rules, got {len(faces)}"
    joined = " ".join(faces)
    for family in ("'Libre Caslon Display'", "'Libre Caslon Text'",
                   "'Libre Franklin'", "'LogoUS'", "'LogoNews'"):
        assert f"font-family:{family}" in joined
    for name in _FONT_FILES:
        assert f"url('/fonts/{name}')" in joined
    assert joined.count("font-display:swap") == 7


# ---------------------------------------------------------------------------
# T41.3 — T-03/T-04: the re-tuned clamps fit the worst live copy
# in the shipped fonts (measured, not guessed).
# ---------------------------------------------------------------------------

def test_t41_3_card_clamps_fit_worst_live_copy():
    pytest.importorskip("fontTools")
    from fontTools.ttLib import TTFont

    h3 = _rule_body(".section-card h3")
    dek = _rule_body(".section-card .dek")
    assert "-webkit-line-clamp:5" in h3
    assert "-webkit-line-clamp:6" in dek

    serif = TTFont(str(FONTS_DIR / "instrument-serif-latin-400-normal.woff2"))
    news = TTFont(str(FONTS_DIR / "newsreader-latin-opsz-normal.woff2"))
    # Desktop card column 375px, mobile 324px (360px viewport).
    # The clamps cover the longest live copy at both widths, so no
    # card title or dek is truncated anywhere (mobile deks are
    # unclamped entirely — see test_t41_3_mobile_dek_is_unclamped).
    for title in WORST_TITLES:
        assert _wrap_lines(serif, title, 22, 375) <= 5
        assert _wrap_lines(serif, title, 22, 324) <= 5
    for text in WORST_DEKS:
        assert _wrap_lines(news, text, 15, 375) <= 6


def test_t41_3_mobile_dek_is_unclamped():
    # Below 860px the grid is a single stacked column: there is no
    # row to align to, so the dek clamp comes off entirely and the
    # full dek shows (0 mobile dek truncations in the 462-card
    # measurement, vs 212/462 at the old 3-line clamp in Newsreader).
    media = [b for s, b in _split_rules(_CHROME_CSS)
             if s == "@media (max-width:860px)"]
    assert media, "missing the <=860px media block"
    joined = " ".join(media)
    assert ".section-card .dek{display:block;" in joined
    assert "-webkit-line-clamp:unset" in joined


# ---------------------------------------------------------------------------
# T41.4 — T-05: article H1s balance and breathe.
# ---------------------------------------------------------------------------

def test_t41_4_story_title_balanced_with_roomy_leading():
    title = _rule_body(".story-title")
    assert "text-wrap:balance" in title
    assert "line-height:1.05" in title
    assert "line-height:1;" not in title


# ---------------------------------------------------------------------------
# T41.5 — T-07: the "More in" header row wraps on phones.
# ---------------------------------------------------------------------------

def test_t41_5_band_head_wraps():
    assert "flex-wrap:wrap" in _rule_body(".band-head")


# ---------------------------------------------------------------------------
# T41.6 — T-09: the drop cap is gated on a long, letter-led opener.
# ---------------------------------------------------------------------------

def test_t41_6_dropcap_guard_unit():
    short = "Cameras caught the moment the crowd turned toward the square."
    assert _dropcap_class([short]) == ""
    numeral = ("9 people were hurt when the stand collapsed during the "
               "second half, and stewards moved quickly to clear the area "
               "around the barriers while medics treated the injured fans.")
    assert _dropcap_class([numeral]) == ""
    assert len(numeral) >= 155  # long, but a numeral: still no drop cap
    quoted_short = ("\u201cThe city will rebuild,\u201d the mayor said, as "
                    "residents gathered in the square to hear the plan.")
    assert len(quoted_short) < 155
    assert _dropcap_class([quoted_short]) == ""
    quoted_long = ("\u201cThe city will rebuild,\u201d the mayor said, as "
                   "residents gathered in the square to hear the plan for "
                   "the damaged quarter and the timetable for the repairs "
                   "ahead of the winter months.")
    assert len(quoted_long) >= 155  # quote skipped, letter found
    assert _dropcap_class([quoted_long]) == " has-dropcap"
    long_letter = ("The minister resigned after the report was published, "
                   "and parliament will debate the findings on Monday "
                   "before a vote that is expected to follow next week.")
    assert len(long_letter) >= 155
    assert _dropcap_class([long_letter]) == " has-dropcap"
    # A subhead first: the guard measures the first PARAGRAPH.
    assert _dropcap_class([{"type": "h", "text": "Markets react"},
                           long_letter]) == " has-dropcap"


def _article_page(first_para: str):
    article = {"slug": "dropcap-check", "title": "Drop cap check",
               "original_published_at": None, "published_at": None,
               "discovered_at": None, "modified_at": None,
               "image": {}, "tags": [], "related": []}
    story = {"section": "world", "topics": [],
             "dek": "An unrelated one-line dek.",
             "summary": [], "body": [first_para, "Second paragraph here."],
             "image": None, "imageAlt": None, "readMins": 1}
    return _render_article_page(article, story,
                                site_url="https://usnews7.com",
                                brand="USNews7")


def test_t41_6_dropcap_guard_on_rendered_page():
    short = "Cameras caught the moment the crowd turned toward the square."
    page = _article_page(short)
    # The CSS rule itself mentions has-dropcap; pin the DIV markup.
    assert '<div class="story-body">' in page
    assert '<div class="story-body has-dropcap">' not in page
    long_letter = ("The minister resigned after the report was published, "
                   "and parliament will debate the findings on Monday "
                   "before a vote that is expected to follow next week.")
    page = _article_page(long_letter)
    assert '<div class="story-body has-dropcap">' in page


# ---------------------------------------------------------------------------
# T41.7 — T-10: the 3-line title min-height aligns multi-column
# rows but drops below 860px, where it reads as a hole.
# ---------------------------------------------------------------------------

def test_t41_7_card_title_min_height_desktop_only():
    h3 = _rule_body(".section-card h3")
    assert "min-height:calc(1.35em * 3)" in h3
    media = [b for s, b in _split_rules(_CHROME_CSS)
             if s == "@media (max-width:860px)"]
    assert media, "missing the <=860px media block"
    assert ".section-card h3{min-height:0;}" in " ".join(media)


# ---------------------------------------------------------------------------
# T41.8 — T-16: Up-next titles/deks are clamped and balanced.
# ---------------------------------------------------------------------------

def test_t41_8_next_title_and_dek_clamped_and_balanced():
    title = _rule_body(".next-title")
    assert "-webkit-line-clamp:4" in title
    assert "text-wrap:balance" in title
    dek = _rule_body(".next-dek")
    assert "-webkit-line-clamp:4" in dek
    assert "text-wrap:pretty" in dek
    # Stacked below 640px, the clamps come off: the full next
    # title/dek show.
    media = [b for s, b in _split_rules(_CHROME_CSS)
             if s == "@media (max-width:640px)"]
    assert media, "missing the <=640px media block"
    joined = " ".join(media)
    assert ".next-title{display:block;" in joined
    assert ".next-dek{display:block;" in joined


# ---------------------------------------------------------------------------
# T41.9 — T-14: long unbroken strings are contained in body text
# (overflow-wrap on the text rules, NOT a global * rule).
# ---------------------------------------------------------------------------

def test_t41_9_overflow_wrap_on_body_text_not_global():
    for selector in (".story-body", ".story-dek", ".story-title",
                     ".section-card h3", ".section-card .dek",
                     ".story-feature .dek", ".next-title", ".next-dek",
                     ".keypoints li", ".qa p"):
        assert "overflow-wrap:break-word" in _rule_body(selector), selector
    selectors = [s for s, _ in _flat_rules(_CHROME_CSS)]
    assert "*" not in selectors, "no global * rule (Desk 3 owns it)"
