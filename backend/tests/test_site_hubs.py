"""Site-hubs tests (#6 TITLE-CHECK, #4 GAP-MINE, #12 MAGNET-LINK,
#44 RANK-6 quality half, #58 WORD-AVG measurement half).

Hub pages only — article titles are never touched here (that is
pinned by T30.1's verbatim-title test and by the full-build title
diff in the site-hubs verification script). All tests are local:
they call the renderer directly with fixture stories.
"""

import re

from backend.app.sitegen.build import (
    HUB_OUTLINES,
    HUB_TITLE_HEADS,
    _hub_data_html,
    _hub_outline_html,
    _hub_title,
    _render_section_page,
)

SITE_URL = "https://usnews7.com"
BRAND = "USNews7"

ALL_HUBS = sorted(HUB_TITLE_HEADS)

STORIES = [
    {"title": "First hub story",
     "url": f"{SITE_URL}/article/first/",
     "published": "02 December 2026",
     "published_dt": "2026-12-02T19:00:00",
     "dek": "First dek.", "image": None, "image_alt": None,
     "section": "world", "section_label": "World",
     "section_url": "/world/"},
    {"title": "Second hub story",
     "url": f"{SITE_URL}/article/second/",
     "published": "01 December 2026",
     "published_dt": "2026-12-01T19:00:00",
     "dek": "Second dek.", "image": None, "image_alt": None,
     "section": "politics", "section_label": "Politics",
     "section_url": "/politics/"},
]


def _page(kind, slug, label, stories=STORIES):
    return _render_section_page(
        kind=kind, page_slug=slug, label=label,
        blurb="Test blurb.", stories=stories,
        site_url=SITE_URL, brand=BRAND)


def _title_tag(page):
    match = re.search(r"<title>(.*?)</title>", page, re.DOTALL)
    assert match, "page has no <title>"
    return match.group(1)


# ---------------------------------------------------------------------------
# #6 TITLE-CHECK — every hub title: unique, keyword, 50-60 chars,
# brand at the end.
# ---------------------------------------------------------------------------

def test_site_hubs_all_19_titles_50_to_60_chars_brand_at_end():
    assert len(ALL_HUBS) == 19
    titles = [_hub_title(kind=k, page_slug=s, label="",
                         brand=BRAND) for k, s in ALL_HUBS]
    assert len(set(titles)) == 19, "hub titles must be unique"
    for (kind, slug), title in zip(ALL_HUBS, titles):
        assert 50 <= len(title) <= 60, (slug, len(title), title)
        assert title.endswith(f" | {BRAND}"), title
        # No "&": esc() would render it as "&amp;" in <title>.
        assert "&" not in title, (slug, title)
        keyword = "u.s." if slug == "us" else slug.replace("-", " ")
        words = [keyword] if slug == "us" else slug.split("-")
        for word in words:
            assert word in title.lower(), (slug, title)


def test_site_hubs_unknown_hub_falls_back_to_short_title():
    assert _hub_title(kind="section", page_slug="future",
                      label="Future", brand=BRAND) == "Future news — USNews7"
    assert _hub_title(kind="topic", page_slug="future-topic",
                      label="Future Topic",
                      brand=BRAND) == "Future Topic — USNews7"


def test_site_hubs_rendered_pages_carry_new_titles():
    assert _title_tag(_page("section", "world", "World")) == (
        "World News Today — Breaking Global Stories | USNews7")
    assert _title_tag(_page("topic", "iran-vs-america",
                            "Iran vs America")) == (
        "Iran vs America — Tensions, Talks, Sanctions News | USNews7")
    assert _title_tag(_page("section", "opinion", "Opinion")) == (
        "Opinion News Today — Arguments Worth Having Daily | USNews7")


# ---------------------------------------------------------------------------
# #4 GAP-MINE — every hub has a subtopic outline (3-6 H2s, 2-3
# sentences each); empty hubs carry general context only, and say
# plainly that no stories are published yet.
# ---------------------------------------------------------------------------

def test_site_hubs_every_hub_has_outline():
    assert len(HUB_OUTLINES) == 19
    for key, entries in HUB_OUTLINES.items():
        if key in (("topic", "sudan-vs-rsf"),
                   ("topic", "myanmar-vs-rebels"),
                   ("topic", "syria-vs-rebels")):
            assert len(entries) == 2, key
        else:
            assert 3 <= len(entries) <= 6, key
        for heading, text in entries:
            assert heading and text
            # 2-3 sentences each.
            sentences = [s for s in text.split(". ") if s.strip()]
            assert 2 <= len(sentences) <= 3, (key, heading, text)
            # No invented figures: no bare casualty/stat numbers.
            assert not re.search(r"\b\d{2,}%\b", text), (key, text)


def test_site_hubs_empty_topics_say_no_stories_yet_once():
    # Design/layout L-14: the empty message is stated ONCE — by
    # the standalone empty state, not by the outline copy too.
    for slug, label in (("sudan-vs-rsf", "Sudan vs RSF"),
                        ("myanmar-vs-rebels", "Myanmar vs Rebels"),
                        ("syria-vs-rebels", "Syria vs Rebels")):
        outline = _hub_outline_html(kind="topic", page_slug=slug)
        assert "No stories in this topic have been published" \
            not in outline
        page = _page("topic", slug, label, stories=[])
        assert page.count(f"No {label} stories yet") == 1
        assert "No stories in this topic have been published" \
            not in page


def test_site_hubs_outline_renders_on_page_after_cards():
    # Design/layout L-01: the news comes first — the outline panel
    # renders AFTER the lead feature (and the card grid), not
    # above it.
    page = _page("section", "world", "World")
    assert '<section class="hub-outline"' in page
    assert (page.index('<article class="story-feature">')
            < page.index('<section class="hub-outline"'))
    assert "<h2>Wars and conflicts</h2>" in page
    # Outline renders even on an empty hub (general context).
    empty = _page("topic", "sudan-vs-rsf", "Sudan vs RSF", stories=[])
    assert "<h2>What this conflict is</h2>" in empty
    assert "No Sudan vs RSF stories yet" in empty


# ---------------------------------------------------------------------------
# #12 MAGNET-LINK — coverage data block built only from the hub's
# own stories: count, date range, linked main stories.
# ---------------------------------------------------------------------------

def test_site_hubs_data_block_from_stories_only():
    html = _hub_data_html(kind="section", page_slug="world",
                          stories=STORIES, label="World")
    assert '<section class="hub-data"' in html
    # Phase 8 (story counts, Dec 5, owner order): no number.
    assert "newest World stories" in html
    assert "2 newest" not in html
    assert "01 December 2026 to 02 December 2026" in html
    assert "First hub story" in html
    assert f'href="{SITE_URL}/article/first/"' in html
    # No stories -> no block (the empty state speaks instead).
    assert _hub_data_html(kind="topic", page_slug="sudan-vs-rsf",
                          stories=[], label="Sudan vs RSF") == ""
    # Stories without dates -> range omitted, never guessed.
    dateless = [dict(STORIES[0], published_dt=None)]
    html2 = _hub_data_html(kind="section", page_slug="world",
                           stories=dateless, label="World")
    assert "covering" not in html2
    # Phase 8 (story counts, Dec 5, owner order): no number.
    assert "newest World stories" in html2
    assert "1 newest" not in html2


def test_site_hubs_data_block_renders_on_page_after_cards():
    # Design/layout L-01: the coverage panel, like the outline,
    # renders AFTER the lead feature — the first viewport is news.
    page = _page("topic", "ukraine-vs-russia", "Ukraine vs Russia")
    assert '<section class="hub-data"' in page
    assert (page.index('<article class="story-feature">')
            < page.index('<section class="hub-data"'))
    assert "Coverage on this page" in page


def test_site_hubs_no_source_names_in_outline_or_data():
    for key in HUB_OUTLINES:
        html = _hub_outline_html(kind=key[0], page_slug=key[1])
        for name in ("BBC", "Guardian", "CNN", "Al Jazeera"):
            assert name not in html, (key, name)
