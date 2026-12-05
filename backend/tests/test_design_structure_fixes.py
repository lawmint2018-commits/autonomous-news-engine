"""Design audit Phase 2 fixes — Expert 4 (Structure, Navigation &
Templates), branch ``design/structure`` (2026-12-03).

One test per fixed defect from the Phase 1 audit
(``~/workspace/usnews7-design-audit/structure-audit-2026-12-03.md``):

* S-01 — SPA Footer trust links (Masthead.jsx)
* S-02 — 404 page rebuilt from the shared chrome (build.py)
* S-03 — /topic/iran-vs-israel/ -> /topic/iran-israel/ 301
* S-05 — numbered page links (3..N) in the article "More in" band
* S-07 — page-2+ H1 suffix on hub pages
* S-08 — image credit renders when one is supplied (confirmation:
  the template already did this; the gap is data-side)

All tests are local: no network calls. Article titles are never
changed by any fix under test.
"""

import re
from pathlib import Path

from backend.app import migrate as migrate_mod
from backend.app.config import load_settings
from backend.app.sitegen.build import (
    _load_extra_redirects,
    _older_link,
    _render_article_page,
    _render_not_found,
    _render_section_page,
    build_site,
    render_redirects_text,
)

SETTINGS = load_settings(env={})
SITE_URL = "https://usnews7.com"
BRAND = "USNews7"
PROJECT_ROOT = Path(__file__).resolve().parents[2]
FRONTEND = PROJECT_ROOT / "frontend" / "src"


def _migrated_db(tmp_path, name="test.db"):
    db_path = tmp_path / name
    migrate_mod.migrate(db_path)
    return db_path


# ---------------------------------------------------------------------------
# S-01 — SPA Footer carries the five trust links
# ---------------------------------------------------------------------------

def test_s01_spa_footer_has_all_five_trust_links():
    # Phase 6: the SPA footer lives in Chrome.tsx now (Masthead.jsx
    # was removed in the Phase 1/2 redesign); the invariant is
    # unchanged — the footer carries all five trust links.
    text = (FRONTEND / "components" / "Chrome.tsx").read_text(
        encoding="utf-8")
    footer = text[text.index("export function Footer"):]
    for href in ("/about/", "/newsroom/", "/contact/",
                 "/corrections/", "/privacy/"):
        assert f'href="{href}"' in footer, href


def test_s01_spa_footer_trust_links_are_plain_static_urls():
    # Trust pages are real static pages, not hash routes: the links
    # must be plain URLs (as in _static_footer), never "#...".
    # Phase 6: Chrome.tsx (was Masthead.jsx). The footer's only hash
    # hrefs are the home links written as href={to.home} / the Saved
    # link as href={to.saved} — the test excludes the home form.
    text = (FRONTEND / "components" / "Chrome.tsx").read_text(
        encoding="utf-8")
    footer = text[text.index("export function Footer"):]
    assert 'href="#' not in footer.replace('href={to.home}', "")


# ---------------------------------------------------------------------------
# S-02 — 404 page rebuilt from the shared chrome
# ---------------------------------------------------------------------------

def test_s02_404_has_masthead_nav_and_footer():
    page = _render_not_found(site_url=SITE_URL, brand=BRAND)
    assert '<header class="masthead">' in page
    assert '<nav class="masthead-nav"' in page
    assert '<nav class="masthead-nav-war"' in page
    assert '<footer class="site-footer">' in page
    # The footer on the 404 carries the section/topic/trust links,
    # so a lost reader can navigate anywhere from here.
    assert 'href="/about/"' in page
    assert 'href="/world/"' in page
    assert 'href="/topic/iran-israel/"' in page


def test_s02_404_red_link_no_orange_no_external_deps():
    page = _render_not_found(site_url=SITE_URL, brand=BRAND)
    assert "Page not found" in page
    assert "does not exist or has been removed" in page
    assert "Read the latest news" in page
    assert 'href="/"' in page
    assert 'style="color:#e0182d;"' in page
    assert "#e04d1a" not in page  # superseded orange accent: gone
    assert "#E04D1A" not in page
    assert "styles.css" not in page  # no stylesheet dependency
    assert "<link" not in page  # no external resources at all
    # The GA4 tag rides along (installed by the site team
    # 2026-12-03, commit 4e62d44): exactly the loader + the inline
    # gtag config, and no other script.
    scripts = re.findall(r"<script[^>]*>", page)
    assert len(scripts) == 2, scripts
    assert 'src="https://www.googletagmanager.com/gtag/js?id=G-L5SN3RPDP7"' in page
    assert "gtag('config', 'G-L5SN3RPDP7')" in page
    assert "<svg" in page and "E0182D" in page  # the red 7 mark
    assert page.count("<h1") == 1  # exactly one H1


def test_s02_404_in_built_site(tmp_path):
    db_path = _migrated_db(tmp_path)
    out_dir = tmp_path / "dist"
    build_site(db_path, out_dir, site_url=SITE_URL, brand=BRAND,
               settings=SETTINGS)
    text = (out_dir / "404.html").read_text(encoding="utf-8")
    assert '<header class="masthead">' in text
    assert '<footer class="site-footer">' in text
    assert "#e04d1a" not in text
    assert "<link" not in text


# ---------------------------------------------------------------------------
# S-03 — iran-vs-israel redirect (both spellings)
# ---------------------------------------------------------------------------

def test_s03_iran_vs_israel_redirect_rules_present():
    rules = _load_extra_redirects(
        PROJECT_ROOT / "data" / "redirects.json")
    by_from = {r["from"]: r for r in rules}
    for src in ("/topic/iran-vs-israel", "/topic/iran-vs-israel/"):
        assert src in by_from, src
        assert by_from[src]["to"] == "/topic/iran-israel/"
        assert by_from[src]["status"] == "301"


def test_s03_iran_vs_israel_redirect_in_generated_redirects():
    rules = _load_extra_redirects(
        PROJECT_ROOT / "data" / "redirects.json")
    text = render_redirects_text(
        category_targets={}, topic_targets=set(),
        extra_redirects=rules)
    assert "/topic/iran-vs-israel /topic/iran-israel/ 301" in text
    assert "/topic/iran-vs-israel/ /topic/iran-israel/ 301" in text


def test_s03_committed_redirects_file_is_in_sync():
    # The file that actually ships (frontend/public/_redirects)
    # must carry the rules: it is regenerated by
    # scripts/build_redirects.py, never hand-edited.
    text = (PROJECT_ROOT / "frontend" / "public" / "_redirects"
            ).read_text(encoding="utf-8")
    assert "/topic/iran-vs-israel /topic/iran-israel/ 301" in text
    assert "/topic/iran-vs-israel/ /topic/iran-israel/ 301" in text


def test_s03_headers_stale_comment_removed():
    headers = (PROJECT_ROOT / "frontend" / "public" / "_headers"
               ).read_text(encoding="utf-8")
    assert "does not honour _redirects" not in headers


# ---------------------------------------------------------------------------
# S-05 — numbered page links (3..N) in the "More in" band
# ---------------------------------------------------------------------------

def test_s05_older_link_single_page_is_empty():
    assert _older_link("world", "World", 1) == ""


def test_s05_older_link_two_pages_links_only_page_2():
    link = _older_link("world", "World", 2)
    assert 'href="/world/page/2/"' in link
    assert "Older World stories" in link
    assert "Page 3" not in link


def test_s05_older_link_many_pages_links_pages_3_to_n():
    # Phase 8 (A6.14): the numbered links to pages 3..N are GONE —
    # they rendered as a tiny scattered "Page 3 … Page 10" row
    # inside the article "More in" band-head. Only the "Older
    # stories" link to page 2 remains; deep pagination is one click
    # away via page 2's nav, which lists every page number.
    link = _older_link("world", "World", 6)
    assert 'href="/world/page/2/"' in link
    assert "Older World stories" in link
    for page in range(3, 7):
        assert f'href="/world/page/{page}/"' not in link, page
        assert f"Page {page}" not in link
    assert "/world/page/7/" not in link


def test_s05_older_link_page_numbers_on_article_page():
    # Phase 8 (A6.14): no numbered page links on the article page
    # (see test_s05_older_link_many_pages_links_pages_3_to_n) —
    # only the "Older stories" link to page 2. Deep pagination is
    # reached via page 2's nav.
    article = {"slug": "minister-resigns",
               "title": "Minister resigns after damning report",
               "original_published_at": None, "published_at": None,
               "discovered_at": None, "modified_at": None,
               "image": {"width": 1200, "height": 675}, "tags": [],
               "related": [{"url": f"{SITE_URL}/article/related-one/",
                            "title": "Related story one",
                            "image": None,
                            "published": "02 December 2026"}]}
    story = {"section": "world", "topics": [],
             "dek": "The minister resigned after the report.",
             "summary": ["The minister resigned after the report."],
             "body": ["The minister resigned after the report."],
             "image": None, "imageAlt": None, "readMins": 1}
    page = _render_article_page(article, story, site_url=SITE_URL,
                                brand=BRAND, section_total_pages=6)
    assert 'href="/world/page/2/"' in page
    assert 'href="/world/page/6/"' not in page
    assert "Page 6" not in page


def test_s05_spa_article_links_pages_3_to_n():
    # No JS test harness in the repo (frontend/package.json has no
    # test script), so the SPA mirror is pinned by source: the
    # "More in" band must render numbered links for pages 3..N
    # next to the "Older stories" link.
    text = (FRONTEND / "pages" / "Article.jsx").read_text(
        encoding="utf-8")
    assert "to.sectionPage(section.id, p)" in text
    assert "Page {p}" in text
    assert "totalPages >= 3" in text


# ---------------------------------------------------------------------------
# S-07 — page-2+ H1 suffix on hub pages
# ---------------------------------------------------------------------------

_HUB_STORIES = [
    {"title": "First hub story",
     "url": f"{SITE_URL}/article/first/",
     "published": "02 December 2026",
     "published_dt": "2026-12-02T19:00:00",
     "dek": "First dek.", "image": None, "image_alt": None,
     "section": "ai", "section_label": "AI",
     "section_url": "/ai/"},
]


def _hub_page(page, total_pages):
    return _render_section_page(
        kind="section", page_slug="ai", label="AI",
        blurb="Test blurb.", stories=_HUB_STORIES,
        site_url=SITE_URL, brand=BRAND,
        page=page, total_pages=total_pages)


def _h1(page):
    match = re.search(r"<h1>(.*?)</h1>", page, re.DOTALL)
    assert match, "page has no <h1>"
    return match.group(1)


def test_s07_page_1_h1_has_no_suffix():
    assert _h1(_hub_page(1, 2)) == "AI"


def test_s07_page_2_h1_carries_page_suffix():
    assert _h1(_hub_page(2, 2)) == "AI — Page 2"


def test_s07_page_3_h1_carries_page_suffix():
    assert _h1(_hub_page(3, 6)) == "AI — Page 3"


def test_s07_page_2_keeps_title_suffix_and_own_canonical():
    page = _hub_page(2, 2)
    assert "<title>" in page and "— Page 2" in page
    assert f'href="{SITE_URL}/ai/page/2/"' in page


# ---------------------------------------------------------------------------
# S-08 — image credit renders when one is supplied (confirmation)
# ---------------------------------------------------------------------------

def _credit_article_page(image_credit):
    article = {"slug": "minister-resigns",
               "title": "Minister resigns after damning report",
               "original_published_at": None, "published_at": None,
               "discovered_at": None, "modified_at": None,
               "image": {"width": 1200, "height": 675}, "tags": [],
               "related": []}
    story = {"section": "politics", "topics": [],
             "dek": "The minister resigned after the report.",
             "summary": ["The minister resigned after the report."],
             "body": ["The minister resigned after the report."],
             "image": "/images/test-photo.jpg",
             "imageAlt": "Test photo.", "imageCredit": image_credit,
             "readMins": 1}
    return _render_article_page(article, story, site_url=SITE_URL,
                                brand=BRAND)


def test_s08_credit_renders_as_figcaption_when_supplied():
    page = _credit_article_page("Example Photographer")
    assert "<figcaption>Example Photographer</figcaption>" in page


def test_s08_no_figcaption_when_no_credit_supplied():
    # The template branch is data-gated: no credit supplied, no
    # caption — the 0/11 sampled articles are a data gap, not a
    # template defect.
    page = _credit_article_page(None)
    assert "<figcaption>" not in page
