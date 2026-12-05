"""Design/layout Phase 2 fix tests (Expert 1 — Layout & Visual
Hierarchy, 2026-12-03).

One test per fixed defect from ``layout-audit-2026-12-03.md`` (all
19 defects independently confirmed by QA). Defects NOT fixed here
have no test: L-06 (no "Latest" rail — open owner decision) and
T-15 (no homepage section headings — see the fix report for why
the homepage stays a single newest-first river).
"""

import json
from datetime import timedelta

from backend.app.sitegen.build import (
    HUB_OUTLINES,
    _CHROME_CSS,
    _hub_data_html,
    _hub_outline_html,
    _is_homepage_story,
    _render_homepage,
    _render_section_page,
    build_homepage_only,
)
from backend.tests.test_phase30_audit_batch import (
    SETTINGS,
    SITE_URL,
    _now_naive,
    _publish_set,
    _read,
)

BRAND = "USNews7"


def _story(title, slug, *, section="world", label="World",
           dek="A dek for the story.", published="02 December 2026",
           published_dt="2026-12-02T19:00:00"):
    return {"title": title,
            "url": f"{SITE_URL}/article/{slug}/",
            "published": published,
            "published_dt": published_dt,
            "dek": dek, "image": None, "image_alt": None,
            "section": section, "section_label": label,
            "section_url": f"/{section}/"}


def _page(kind, slug, label, stories, **kwargs):
    return _render_section_page(
        kind=kind, page_slug=slug, label=label,
        blurb="Test blurb.", stories=stories,
        site_url=SITE_URL, brand=BRAND, **kwargs)


TWO_STORIES = [
    _story("First hub story", "first"),
    _story("Second hub story", "second",
           published="01 December 2026",
           published_dt="2026-12-01T19:00:00"),
]


# ---------------------------------------------------------------------------
# L-01 (High) — hub panels render AFTER the lead story feature.
# ---------------------------------------------------------------------------

def test_layout_l01_panels_after_lead_feature():
    page = _page("section", "world", "World", TWO_STORIES)
    feature = page.index('<article class="story-feature">')
    grid = page.index('<div class="section-grid">')
    outline = page.index('<section class="hub-outline"')
    data = page.index('<section class="hub-data"')
    assert feature < grid < outline < data
    # The panels keep their styling.
    assert "What this page covers" in page
    assert "Coverage on this page" in page


# ---------------------------------------------------------------------------
# L-02 (High) + T-06 + T-11 + T-12 — page-aware hub panels.
# ---------------------------------------------------------------------------

def test_layout_l02_page2_coverage_sentence_older_with_true_range():
    page2 = [_story(f"Older story {n}", f"older-{n}",
                    published="02 December 2026",
                    published_dt="2026-12-02T19:00:00")
             for n in range(50)]
    html = _hub_data_html(kind="section", page_slug="world",
                          stories=page2, label="World",
                          page=2, total_stories=100)
    assert "older World stories" in html
    # Phase 8 (story counts, Dec 5, owner order): no page range.
    assert "stories 51" not in html
    assert "of 100" not in html
    assert "newest" not in html
    assert "02 December 2026" in html  # date range still shown


def test_layout_l02_page1_coverage_sentence_still_newest():
    # Phase 8 (story counts, Dec 5, owner order): no story count is
    # shown anywhere — the summary carries no number.
    html = _hub_data_html(kind="section", page_slug="world",
                          stories=TWO_STORIES, label="World")
    assert "newest World stories" in html
    assert "2 newest" not in html


def test_layout_t06_outline_page2_does_not_repeat_page1_copy():
    page = _page("section", "world", "World", TWO_STORIES,
                 page=2, total_pages=2)
    assert "Continued from page 1" in page
    assert "Recent stories include" not in page
    assert "former first lady charged" not in page


def test_layout_t11_list_labelled_as_newest_8():
    # Phase 8 (story counts, Dec 5, owner order): the list label
    # carries no number.
    html = _hub_data_html(kind="section", page_slug="world",
                          stories=TWO_STORIES * 5, label="World")
    assert "The newest stories on this page:" in html
    assert "8 stories" not in html
    html2 = _hub_data_html(kind="section", page_slug="world",
                           stories=TWO_STORIES * 5, label="World",
                           page=2, total_stories=100)
    assert "The stories on this page:" in html2
    assert "8 stories" not in html2
    assert "newest" not in html2


def test_layout_t12_date_suffix_stays_attached_to_title():
    html = _hub_data_html(kind="section", page_slug="world",
                          stories=TWO_STORIES, label="World")
    assert 'class="hub-data-date"' in html
    # Phase 8 fix (A1.2): the date uses PLAIN spaces, not NBSPs.
    # The NBSP rendered as zero-width in some browsers, jamming
    # the date to "05December2026" on all 19 section/topic pages.
    # The date still cannot wrap alone: the .hub-data-date span
    # has white-space:nowrap, which keeps it on one line without
    # relying on non-breaking spaces.
    assert "02 December 2026" in html
    assert "02\u00a0December\u00a02026" not in html
    assert ".hub-data .hub-data-date{white-space:nowrap;}" in _CHROME_CSS


# ---------------------------------------------------------------------------
# S-06 / QA-05 (Low) — World outline first sentence describes the
# theme instead of repeating coverage-panel wording.
# ---------------------------------------------------------------------------

def test_layout_s06_world_outline_theme_first_sentence():
    text = HUB_OUTLINES[("section", "world")][0][1]
    assert text.startswith("Armed conflict is the defining thread")
    assert "Coverage on this page follows" not in text
    html = _hub_outline_html(kind="section", page_slug="world")
    assert "Coverage on this page follows" not in html


# ---------------------------------------------------------------------------
# L-05 (Medium) — war-topic hero must be on-topic.
# ---------------------------------------------------------------------------

def test_layout_l05_topic_hero_prefers_on_topic_lead():
    stories = [
        _story("Petrol prices fall 16p in November in biggest "
               "monthly drop on record",
               "petrol-prices-fall-16p-in-november-in-biggest-monthly-drop-on-record",
               dek="Petrol prices fell by 16p per litre in November."),
        _story("Ghost ships and deserted beaches on the front "
               "lines of Iran\u2019s war with the US",
               "ghost-ships-and-deserted-beaches-on-the-front-lines-of-irans-war-with-the-us",
               dek="Ghost ships off the Iranian coast."),
    ]
    page = _page("topic", "iran-vs-america", "Iran vs America",
                 stories)
    feature = page[page.index('<article class="story-feature">'):
                   page.index('</article>')]
    assert "ghost-ships-and-deserted-beaches" in feature
    assert "petrol-prices-fall" not in feature
    # The skipped newest story is not lost: it stays in the grid
    # (after the feature), in order.
    feature_end = page.index('</article>')
    assert page.index("petrol-prices-fall") > feature_end


def test_layout_l05_topic_hero_ukraine_rejects_melania_story():
    stories = [
        _story("First Lady Melania Trump Honors the Spirit of "
               "Blair House and the Enduring Pursuit of World Peace",
               "first-lady-melania-trump-honors-the-spirit-of-blair-house-and-the-enduring",
               section="politics", label="Politics",
               dek="The First Lady hosts a ceremony at Blair House."),
        _story("NATO chief: Russia\u2019s actions are "
               "\u2018increasingly dangerous\u2019",
               "nato-chief-russias-actions-are-increasingly-dangerous",
               dek="NATO warns over Russia\u2019s actions."),
    ]
    page = _page("topic", "ukraine-vs-russia", "Ukraine vs Russia",
                 stories)
    feature = page[page.index('<article class="story-feature">'):
                   page.index('</article>')]
    assert "nato-chief-russias-actions" in feature
    assert "first-lady-melania" not in feature


def test_layout_l05_topic_hero_falls_back_to_newest_when_nothing_matches():
    stories = [
        _story("Petrol prices fall 16p in November",
               "petrol-prices-fall-16p-in-november",
               dek="Petrol prices fell."),
        _story("A story about nothing in particular",
               "a-story-about-nothing-in-particular",
               dek="Nothing topical here."),
    ]
    page = _page("topic", "sudan-vs-rsf", "Sudan vs RSF", stories)
    feature = page[page.index('<article class="story-feature">'):
                   page.index('</article>')]
    assert "petrol-prices-fall-16p-in-november" in feature


# ---------------------------------------------------------------------------
# L-07 (Medium) — homepage pagination.
# ---------------------------------------------------------------------------

def test_layout_l07_homepage_renders_pagination_nav():
    page = _render_homepage(
        stories=TWO_STORIES, site_url=SITE_URL, brand=BRAND,
        page=2, total_pages=3)
    assert '<nav class="pagination"' in page
    assert 'href="/page/3/"' in page
    assert 'href="/"' in page
    assert "Older stories" in page
    assert "Newer stories" in page
    assert "<title>USNews7 — News from around the world, as it " \
        "happens — Page 2</title>" in page
    assert (f'<link rel="canonical" href="{SITE_URL}/page/2/">'
            in page)


def test_layout_l07_l13_homepage_only_paginates_and_filters(tmp_path):
    out_dir = tmp_path / "dist"
    (out_dir / "data").mkdir(parents=True)
    stories = []
    for n in range(25):
        stories.append({"id": f"politics-story-{n:02d}",
                        "title": f"Politics story {n:02d} breaks",
                        "section": "politics", "major": True,
                        "topics": [],
                        "published": "2026-12-03T10:00:00Z",
                        "dek": "Politics dek.", "image": None})
    stories.append({"id": "war-world-story",
                    "title": "Russia\u2019s war against Ukraine "
                             "could spread, US warns",
                    "section": "world", "major": True,
                    "topics": ["ukraine-russia"],
                    "published": "2026-12-03T09:00:00Z",
                    "dek": "War dek.", "image": None})
    for n in range(3):
        stories.append({"id": f"ai-story-{n}",
                        "title": f"AI story {n} about models",
                        "section": "ai", "major": True, "topics": [],
                        "published": "2026-12-03T08:00:00Z",
                        "dek": "AI dek.", "image": None})
    for n in range(2):
        stories.append({"id": f"world-story-{n}",
                        "title": f"World story {n} about a festival",
                        "section": "world", "major": True, "topics": [],
                        "published": "2026-12-03T07:00:00Z",
                        "dek": "World dek.", "image": None})
    (out_dir / "data" / "newsroom.json").write_text(
        json.dumps({"stories": stories}), encoding="utf-8")
    stats = build_homepage_only(out_dir, site_url=SITE_URL,
                                brand=BRAND)
    # Pool is 25 Politics + 1 war-filed World = 26: 21 + 5.
    assert stats["homepage_stories"] == 21
    assert stats["homepage_pages"] == 2
    page1 = _read(out_dir, "index.html")
    page2 = _read(out_dir, "page", "2", "index.html")
    assert 'href="/page/2/"' in page1
    assert "Older stories" in page1
    assert "Newer stories" in page2
    for n in range(3):
        assert f"AI story {n} about models" not in page1
        assert f"AI story {n} about models" not in page2
    for n in range(2):
        assert f"World story {n} about a festival" not in page1
        assert f"World story {n} about a festival" not in page2
    assert ("Russia\u2019s war against Ukraine could spread, US warns"
            in page1 or "Russia\u2019s war against Ukraine could spread, "
            "US warns" in page2)


# ---------------------------------------------------------------------------
# L-13 (Medium) — homepage selector: Politics, US and War only.
# ---------------------------------------------------------------------------

def test_layout_l13_homepage_selector():
    assert _is_homepage_story({"major": True, "section": "politics",
                               "topics": []})
    assert _is_homepage_story({"major": True, "section": "us",
                               "topics": []})
    assert _is_homepage_story({"major": True, "section": "world",
                               "topics": ["ukraine-russia"]})
    assert _is_homepage_story({"major": True, "section": "business",
                               "topics": ["iran-us"]})
    assert not _is_homepage_story({"major": True, "section": "world",
                                   "topics": []})
    assert not _is_homepage_story({"major": True, "section": "ai",
                                   "topics": []})
    assert not _is_homepage_story({"major": True, "section": "sports",
                                   "topics": []})
    assert not _is_homepage_story({"major": False,
                                   "section": "politics", "topics": []})
    # A war filing does not rescue a non-major story.
    assert not _is_homepage_story({"major": False, "section": "world",
                                   "topics": ["ukraine-russia"]})


def test_layout_l13_l07_build_site_homepage_pool_paginates(tmp_path):
    specs = [{"title": f"Politics story {n:02d} breaks overnight",
              "url": f"https://example.com/politics/{n:02d}",
              "published_at": _now_naive() - timedelta(minutes=n),
              "category": "politics"}
             for n in range(22)]
    specs.append({"title": "AI story about new models",
                  "url": "https://example.com/ai/1",
                  "published_at": _now_naive() - timedelta(minutes=30),
                  "category": "ai"})
    stats, out_dir, _slugs = _publish_set(tmp_path, specs)
    # 22 Politics stories: 21 on page 1, 1 on page 2. The AI story
    # is major but not Politics/US/War, so it never reaches the
    # homepage — while still living on its section page.
    assert stats["homepage_stories"] == 21
    assert stats["homepage_pages"] == 2
    home = _read(out_dir, "index.html")
    assert "AI story about new models" not in home
    assert 'href="/page/2/"' in home
    assert (out_dir / "page" / "2" / "index.html").is_file()
    sitemap = _read(out_dir, "sitemap.xml")
    assert f"{SITE_URL}/page/2/" in sitemap
    ai_page = _read(out_dir, "ai", "index.html")
    assert "AI story about new models" in ai_page


# ---------------------------------------------------------------------------
# L-12 (Medium) — reader dock buttons do real things.
# ---------------------------------------------------------------------------

def test_layout_l12_dock_buttons_are_real_tools(tmp_path):
    _, out_dir, slugs = _publish_set(tmp_path, [
        {"title": "World story one breaks overnight",
         "url": "https://example.com/world/1",
         "published_at": _now_naive() - timedelta(hours=1),
         "category": "world"},
    ])
    page = _read(out_dir, "article", slugs[0], "index.html")
    for action in ("listen", "save", "share"):
        assert f'data-dock-action="{action}"' in page
    assert 'href="/#story-' not in page
    assert "navigator.share" in page
    assert "speechSynthesis" in page
    assert "usnews7-saved" in page
    assert "localStorage" in page


# ---------------------------------------------------------------------------
# L-17 (Low) — one red only.
# ---------------------------------------------------------------------------

def test_layout_l17_single_accent_red():
    assert "#c8102a" not in _CHROME_CSS
    assert "#e0182d" in _CHROME_CSS
