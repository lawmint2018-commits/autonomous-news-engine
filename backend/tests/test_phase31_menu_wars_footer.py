"""Phase 31 tests — two-row menu bar, five new war topics, footer fix.

Owner orders 2026-12-02 (from a screenshot of the homepage):

* MENU TWO ROWS — the menu bar wrapped onto three rows (Home +
  first sections / MORE + rest / WAR & CONFLICTS + topics).
  Phase 31 wrongly put everything on one line; the owner
  corrected it 2026-12-02 ~11:28 PKT: LINE 1 is the main menu
  (Home + every section), LINE 2 is the war row ("War &
  Conflicts" label + every war topic). Each row never wraps.
  Section and topic links are the real static page URLs
  (/world/, /topic/iran-vs-america/) — never hash anchors.
* MORE WARS — five new war topics for ongoing conflicts, in the
  same "X vs Y" style: Israel vs Gaza, Sudan vs RSF, Myanmar vs
  Rebels, Yemen vs Houthis, Syria vs Rebels. Each is wired fully:
  classifier keywords (both sides named), a nav entry, a real
  static topic page, and a sitemap entry once it has a story.
* FOOTER — the footer wordmark was a giant 64–214px banner
  dominating the page; it is now a normal footer wordmark
  (26–40px), and the footer grid is four columns (About, Sections,
  War & Conflicts, Your news) so no column wraps to a second row.

NOT in this batch (separate decisions, unapproved): E1
(SemrushBot — a Cloudflare setting), E3 (pre-render the
homepage), the editorial synthesis plan, W9 (removing commerce
stories).

All tests are local: no network calls; every database is a tmp
file. Backend tests go through the GENERATED FILES (``out_dir/...``)
via :func:`build_site`; frontend checks read the source files
(no JS test runner is set up — ``package.json`` has only ``build``).
"""

import re
from datetime import timedelta
from pathlib import Path

from backend.app.services import major as major_mod
from backend.app.services.classifier import (
    TOPIC_IDS,
    classify,
    classify_topics,
)
from backend.app.sitegen.build import TOPIC_PAGES
from backend.tests.test_phase30_audit_batch import (
    FRONTEND_DIR,
    NS,
    SITE_URL,
    _now_naive,
    _publish_set,
    _read,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]

#: The five new topics: (classifier id, URL slug, label).
NEW_TOPICS = (
    ("israel-gaza", "israel-vs-gaza", "Israel vs Gaza"),
    ("sudan-rsf", "sudan-vs-rsf", "Sudan vs RSF"),
    ("myanmar-rebels", "myanmar-vs-rebels", "Myanmar vs Rebels"),
    ("yemen-houthis", "yemen-vs-houthis", "Yemen vs Houthis"),
    ("syria-rebels", "syria-vs-rebels", "Syria vs Rebels"),
)

#: Hub titles for the five new topics (#6 TITLE-CHECK, site-hubs):
#: 50-60 chars, keyword first, brand at the end — the old
#: "<label> — USNews7" short titles are gone on every hub page.
NEW_TOPIC_TITLES = {
    "israel-vs-gaza":
        "Israel vs Gaza — War News, Aid and Ceasefire Talks | USNews7",
    "sudan-vs-rsf":
        "Sudan vs RSF — War News, Aid, Humanitarian Crisis | USNews7",
    "myanmar-vs-rebels":
        "Myanmar vs Rebels — Conflict News and Resistance | USNews7",
    "yemen-vs-houthis":
        "Yemen vs Houthis — Conflict, Strikes and Aid News | USNews7",
    "syria-vs-rebels":
        "Syria vs Rebels — Civil War News and Aftermath | USNews7",
}


# ---------------------------------------------------------------------------
# T31.1 — the five new topics classify on both sides named, never one.
# ---------------------------------------------------------------------------

def test_t31_1_new_topics_need_both_sides():
    cases = [
        ("Israel strikes Gaza as Hamas fires rockets",
         "Israeli forces struck targets in Gaza. Hamas said the "
         "attacks would not stop the resistance.",
         ["israel-gaza"]),
        ("Sudan army battles RSF in Khartoum",
         "The Sudanese army fought the Rapid Support Forces for "
         "control of Khartoum. The RSF denied losing ground.",
         ["sudan-rsf"]),
        ("Myanmar rebels advance as military loses ground",
         "Myanmar rebel forces took towns from the military. The "
         "resistance said the offensive would continue.",
         ["myanmar-rebels"]),
        ("Yemen Houthis attack ships in the Red Sea",
         "Yemen's Houthis claimed the attack. The Houthi group "
         "said Yemeni waters were closed to Israeli ships.",
         ["yemen-houthis"]),
        ("Syria rebels clash with forces in Aleppo",
         "Syria rebel fighters clashed with government forces in "
         "Aleppo. The rebels said the city was surrounded.",
         ["syria-rebels"]),
    ]
    for title, body, expected in cases:
        assert classify({"title": title, "body_text": body})["topics"] == expected, title
    # One side only: no topic.
    assert classify({"title": "Gaza hospitals overwhelmed by casualties",
                     "body_text": ""})["topics"] == []
    assert classify({"title": "Sudan floods displace thousands",
                     "body_text": ""})["topics"] == []
    assert classify({"title": "Myanmar earthquake kills dozens",
                     "body_text": ""})["topics"] == []
    assert classify({"title": "Yemen cholera outbreak spreads",
                     "body_text": ""})["topics"] == []
    assert classify({"title": "Syria opens new schools in Damascus",
                     "body_text": ""})["topics"] == []
    # A story can carry two topics (Israel named on both sides).
    assert classify_topics({
        "title": "Israel and Iran trade threats as Gaza war rages",
        "body_text": ""}) == ["iran-israel", "israel-gaza"]
    # The old topics still classify (regression).
    assert classify({
        "title": "Ukraine says Russia launched overnight strikes on Kyiv",
        "body_text": ""})["topics"] == ["ukraine-russia"]
    assert classify({
        "title": "Iran says the United States must lift sanctions",
        "body_text": ""})["topics"] == ["iran-us"]


# ---------------------------------------------------------------------------
# T31.2 — the new topics are war topics (homepage War block).
# ---------------------------------------------------------------------------

def test_t31_2_new_topics_are_war_topics():
    assert set(major_mod.WAR_TOPICS) == {
        "iran-us", "iran-israel", "ukraine-russia",
        "israel-gaza", "sudan-rsf", "myanmar-rebels",
        "yemen-houthis", "syria-rebels"}
    for topic_id, _, _ in NEW_TOPICS:
        assert major_mod.is_war([topic_id])
    assert major_mod.is_war(["israel-gaza", "world"])
    assert not major_mod.is_war(["world"])
    assert not major_mod.is_war([])


# ---------------------------------------------------------------------------
# T31.5 — a manual topics_override wins over the regex (Phase 8 round 3).
# ---------------------------------------------------------------------------

def test_t31_5_topics_override_wins_over_regex():
    # Petrol story: the regex files iran-us + iran-israel from the
    # "US-Israel conflict with Iran" mention; an empty override
    # clears both.
    assert classify_topics({
        "title": "Petrol prices fall 16p in November",
        "body_text": "Despite the reduction, prices remain much more "
                     "expensive than before the US-Israel conflict "
                     "with Iran.",
        "topics_override": []}) == []
    # A Syria story with no side named gets syria-rebels by override.
    assert classify_topics({
        "title": "Syria opens new schools in Damascus",
        "body_text": "",
        "topics_override": ["syria-rebels"]}) == ["syria-rebels"]
    # Unknown ids are dropped; the result is in TOPIC_IDS order.
    assert classify_topics({
        "title": "x", "body_text": "",
        "topics_override": ["syria-rebels", "nonsense",
                            "iran-us"]}) == ["iran-us", "syria-rebels"]
    # None means no override: the regex runs as before.
    assert classify_topics({
        "title": "Ukraine says Russia launched overnight strikes on Kyiv",
        "body_text": "", "topics_override": None}) == ["ukraine-russia"]


# ---------------------------------------------------------------------------
# T31.3 — the new topics get real static pages + sitemap entries.
# ---------------------------------------------------------------------------

def test_t31_3_new_topic_pages_and_sitemap(tmp_path):
    fresh_at = _now_naive() - timedelta(hours=1)
    specs = [
        {"title": "Israel strikes Gaza as Hamas fires rockets",
         "url": "https://example.com/world/israel-gaza",
         "published_at": fresh_at, "category": "world",
         "body": "Israeli forces struck targets in Gaza. Hamas said "
                 "the attacks would not stop the resistance."},
        {"title": "Sudan army battles RSF in Khartoum",
         "url": "https://example.com/world/sudan-rsf",
         "published_at": fresh_at - timedelta(minutes=5),
         "category": "world",
         "body": "The Sudanese army fought the Rapid Support Forces "
                 "for control of Khartoum."},
        {"title": "Myanmar rebels advance as military loses ground",
         "url": "https://example.com/world/myanmar-rebels",
         "published_at": fresh_at - timedelta(minutes=10),
         "category": "world",
         "body": "Myanmar rebel forces took towns from the military."},
        {"title": "Yemen Houthis attack ships in the Red Sea",
         "url": "https://example.com/world/yemen-houthis",
         "published_at": fresh_at - timedelta(minutes=15),
         "category": "world",
         "body": "Yemen's Houthis claimed the attack on the ships."},
        {"title": "Syria rebels clash with forces in Aleppo",
         "url": "https://example.com/world/syria-rebels",
         "published_at": fresh_at - timedelta(minutes=20),
         "category": "world",
         "body": "Syria rebel fighters clashed with forces in Aleppo."},
    ]
    stats, out_dir, slugs = _publish_set(tmp_path, specs)
    assert stats["section_pages"] == 19  # 11 sections + 8 topics

    redirects = _read(out_dir, "_redirects")
    for i, (topic_id, slug, label) in enumerate(NEW_TOPICS):
        page = _read(out_dir, "topic", slug, "index.html")
        assert (f"<title>{NEW_TOPIC_TITLES[slug]}</title>" in page)
        assert ('<link rel="canonical" '
                f'href="{SITE_URL}/topic/{slug}/">') in page
        assert f'href="{SITE_URL}/article/{slugs[i]}/"' in page
        # Phase 8 (story counts, Dec 5, owner order): no count.
        assert "1 story" not in page
        assert 'http-equiv="refresh"' not in page
        # The old /topic/<classifier-id>/ page is gone (Fix #63,
        # CANON-301): legacy links 301 to the real page via
        # _redirects instead of a meta-refresh page.
        if topic_id != slug:
            assert (f"/topic/{topic_id} /topic/{slug}/ 301"
                    in redirects)
            assert not (out_dir / "topic" / topic_id).exists()

    # The static section-page nav lists all eight war topics.
    world = _read(out_dir, "world", "index.html")
    for _, slug, label in NEW_TOPICS:
        assert f'<a href="/topic/{slug}/">{label}</a>' in world

    # The sitemap carries the five non-empty new topic pages
    # (homepage + 5 articles + world + 5 topics + 5 trust pages
    # (Fix #60) = 17 URLs).
    import xml.etree.ElementTree as ET
    root = ET.fromstring(_read(out_dir, "sitemap.xml"))
    locs = {e.find(f"{{{NS}}}loc").text
            for e in root.iter(f"{{{NS}}}url")}
    assert len(locs) == 17
    for _, slug, _ in NEW_TOPICS:
        assert f"{SITE_URL}/topic/{slug}/" in locs


# ---------------------------------------------------------------------------
# T31.4 — the four topic lists agree (no drift between them).
# ---------------------------------------------------------------------------

def test_t31_4_frontend_and_backend_topic_lists_agree():
    # Phase 4: the frontend data file is TypeScript now
    # (sections.js -> sections.ts in the Phase 1/2 redesign);
    # the invariant is unchanged.
    text = (FRONTEND_DIR / "src" / "data" / "sections.ts").read_text(
        encoding="utf-8")
    entries = re.findall(
        r"\{\s*id:\s*'([^']+)',\s*slug:\s*'([^']+)',\s*name:\s*'([^']+)'",
        text)
    assert len(entries) == 8, entries
    # Same ids, same order, as the classifier.
    assert [e[0] for e in entries] == list(TOPIC_IDS)
    # Same slug + label as the site builder's TOPIC_PAGES.
    for topic_id, slug, name in entries:
        topic_id_b, label_b, blurb_b = TOPIC_PAGES[slug]
        assert topic_id_b == topic_id, slug
        assert label_b == name, slug
    # The homepage War block uses exactly these topics.
    assert tuple(major_mod.WAR_TOPICS) == tuple(TOPIC_IDS)


# ---------------------------------------------------------------------------
# T31.5 — the menu bar is two rows of real static URLs (owner
# correction 2026-12-02 ~11:28 PKT: Phase 31 wrongly put
# everything on one line; the war row belongs on line 2).
# ---------------------------------------------------------------------------

def _read_frontend(*parts):
    return (FRONTEND_DIR.joinpath(*parts)).read_text(encoding="utf-8")


def test_t31_5_menu_is_two_rows_of_real_urls():
    masthead = _read_frontend("src", "components", "Masthead.jsx")
    # The three-row menu is gone: no "More" row.
    assert "nav-more" not in masthead
    # Two nav rows in the masthead: sections on line 1, war on line 2.
    assert 'className="masthead-nav wrap" aria-label="Sections"' in masthead
    assert ('className="masthead-nav-war wrap" '
            'aria-label="War and conflicts"') in masthead
    assert "<SectionLinks route={route} />" in masthead
    assert "<WarLinks route={route} />" in masthead
    # The war row comes after the main menu row.
    assert (masthead.index('aria-label="War and conflicts"')
            > masthead.index('aria-label="Sections"'))
    # The "War & Conflicts" label lives in the war row, not the main menu.
    assert "War &amp; Conflicts" in masthead
    assert "TOPICS.map" in masthead
    # Section/topic links are the real static URLs, never hash anchors.
    router = _read_frontend("src", "lib", "router.js")
    assert "section: (id) => `/${id}/`" in router
    assert "topic: (id) => `/topic/${topicById[id].slug}/`" in router
    # The menu CSS: two rows, each scrolling instead of wrapping;
    # the old standalone .nav-war rule is gone.
    css = _read_frontend("src", "styles", "app.css")
    assert ".nav-more" not in css
    assert ".nav-war {" not in css
    match = re.search(r"\.masthead-nav, \.masthead-nav-war \{[^}]*\}", css)
    assert match, ".masthead-nav/.masthead-nav-war rule missing"
    assert "overflow-x: auto" in match.group(0)
    assert "display: flex" in match.group(0)
    # Line 1 carries the top rule, line 2 the heavy bottom rule.
    assert re.search(r"\.masthead-nav \{ border-top: 1px solid var\(--rule\); \}",
                     css)
    assert re.search(
        r"\.masthead-nav-war \{ border-bottom: 1px solid var\(--ink\); \}",
        css)


# ---------------------------------------------------------------------------
# T31.6 — the footer: normal-sized wordmark, four-column grid.
# ---------------------------------------------------------------------------

def test_t31_6_footer_wordmark_normal_size_and_grid():
    css = _read_frontend("src", "styles", "app.css")
    # Every .footer-giant font-size is a modest clamp (26–40px
    # desktop, 24–32px phones) — never the old 64–214px banner.
    clamps = re.findall(
        r"\.footer-giant \{[^}]*font-size:\s*clamp\((\d+)px,\s*[^,]+,\s*(\d+)px\)",
        css)
    assert clamps, "no .footer-giant font-size found"
    for minimum, maximum in clamps:
        assert int(maximum) <= 44, f"footer wordmark max {maximum}px"
        assert int(minimum) <= 32, f"footer wordmark min {minimum}px"
    # The grid is four columns: About, Sections, War & Conflicts,
    # Your news — no column wraps to a second row.
    grid = re.search(
        r"\.footer-grid \{[^}]*grid-template-columns:\s*([^;]+);", css)
    assert grid, ".footer-grid rule missing"
    assert grid.group(1).count("minmax(0,") == 4, grid.group(1)
    # The wordmark element itself is kept (resized, not removed).
    masthead = _read_frontend("src", "components", "Masthead.jsx")
    assert "footer-giant" in masthead
    assert "footer-grid" in masthead
