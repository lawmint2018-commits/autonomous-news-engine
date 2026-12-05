"""Language switcher (owner order, Dec 5 ~10:47 PKT): the header
carries a language <select> with the top 30 languages by total
speakers worldwide (Ethnologue 2026), on every page (masthead +
topbar). On change it navigates to Google Translate's proxy for
the current page (see frontend/src/lib/languages.ts for why the
proxy, not the dead Google widget or GTranslate free)."""

from pathlib import Path

from backend.app.sitegen.build import (
    _lang_select_html,
    _static_masthead,
    _static_topbar,
    LANGUAGES,
)

FRONTEND = Path(__file__).resolve().parents[2] / "frontend"

#: The 30 language codes, in speaker-count order (Ethnologue 2026).
EXPECTED_CODES = [
    "en", "zh-CN", "hi", "es", "ar", "fr", "bn", "pt", "id", "ur",
    "ru", "de", "ja", "mr", "te", "ha", "tr", "pa", "tl", "ta",
    "vi", "ko", "fa", "th", "it", "gu", "kn", "pl", "uk", "ml",
]


def test_language_list_is_top_30_by_speakers():
    assert len(LANGUAGES) == 30
    assert [code for code, _name, _native in LANGUAGES] == EXPECTED_CODES
    # Every entry has an English name and a native name.
    for code, name, native in LANGUAGES:
        assert name and native
    # No duplicates.
    assert len({code for code, _, _ in LANGUAGES}) == 30


def test_lang_select_has_30_options():
    html = _lang_select_html()
    assert html.count("<option") == 30
    for code in EXPECTED_CODES:
        assert f'<option value="{code}">' in html
    # The select navigates via a tiny inline onchange (no <script>
    # tag — the static pages pin exact script counts). It builds
    # the translate.goog proxy URL from the current location.
    assert 'onchange="' in html
    assert "usnews7-com.translate.goog" in html
    assert "_x_tr_tl" in html
    assert "usn7Lang" not in html
    assert 'aria-label="Language"' in html
    # Native names (a visitor reads their own language's name).
    assert "Español" in html
    assert "हिन्दी" in html
    assert "中文" in html
    assert "اردو" in html


def test_masthead_and_topbar_carry_the_switcher():
    masthead = _static_masthead()
    topbar = _static_topbar()
    # Masthead: full select, top-right. Topbar: compact select (fixed
    # narrow width) as the grid's fourth column beside Latest.
    assert 'class="lang-select"' in masthead
    assert 'class="lang-select compact"' in topbar
    for page in (masthead, topbar):
        assert "<option" in page
        # The inline onchange builds the proxy URL (no <script>
        # tag — the static pages pin exact script counts).
        assert "usnews7-com.translate.goog" in page
        assert "_x_tr_tl" in page
        assert "<script" not in page
    # The topbar keeps Latest as a direct grid child (R-01 pin:
    # Latest stays on row 1) — no wrapper div around it.
    assert '<a class="topbar-latest" href="/">Latest</a>' in topbar
    assert "topbar-right" not in topbar


def test_spa_language_module_matches_static_list():
    # The SPA's language list must be the same 30 (same order, same
    # codes) — the two headers must offer the same languages.
    text = (FRONTEND / "src" / "lib" / "languages.ts").read_text(
        encoding="utf-8")
    for code in EXPECTED_CODES:
        assert f"code: '{code}'" in text
    assert text.count("code: '") == 30
    # The proxy navigation (not the dead Google widget). The module's
    # comments NAME the dead widget to explain why it is not used —
    # so assert no widget LOADING (a script src or a constructor
    # call), not no mention.
    assert "usnews7-com.translate.goog" in text
    assert "_x_tr_tl" in text
    assert "google.translate.TranslateElement(" not in text
    assert "element.js" not in text or "is DEAD" in text


def test_spa_header_renders_the_select():
    text = (FRONTEND / "src" / "components" / "Chrome.tsx").read_text(
        encoding="utf-8")
    assert "LanguageSelect" in text
    assert "LANGUAGES" in text
    # In the top row AND in the sticky nav (visible while scrolled).
    assert "<LanguageSelect />" in text
    assert '<LanguageSelect className="nav-lang" />' in text
