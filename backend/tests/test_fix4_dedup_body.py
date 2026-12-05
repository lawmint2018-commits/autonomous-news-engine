"""Fix 4 tests — the article template no longer repeats the dek and
Key points inside the body (Semrush site-wide duplicate, confirmed
2026-12-03).

Mechanism (see ``data/newsroom.json``: 629 stories): the newsroom
builds the dek as the body's first sentence (Mode R: first sentence
of the rewrite; Mode A: the feed summary, which opens the body) and
each Key point as the first sentence of a body paragraph, and the
template rendered the dek + Key points panel above the FULL body —
so every article showed the dek twice and each Key point twice.
Measured on the live newsroom: body[0] == dek verbatim in 69
stories and OPENS with the dek in 547 more (616/629); Key points
match a whole body paragraph in 91 cases and open a paragraph in
1,783 (of 1,883 points). A whole-block drop alone would therefore
fix only ~11% of stories — the fix strips the leading sentence
from a paragraph that opens with it, and drops a block that IS
the sentence.

The fix is render-time only (``_dedup_body_blocks`` in
``backend/app/sitegen/build.py``, ``dedupBody`` in
``frontend/src/pages/Article.jsx``): the stored body is untouched,
the dek still renders as the dek and the Key points still render
as the panel — only the repetition inside the body goes away.
JSON-LD ``articleBody`` / ``wordCount`` use the same deduped body,
so they agree with the visible page. Titles are untouched.

All tests are local: no network calls; every database is a tmp
file; image files are Pillow-generated fixtures. The end-to-end
tests go through the GENERATED FILES (``out_dir/...``) via
:func:`build_site`.
"""

import json
import re

from backend.app.sitegen.build import (
    _dedup_body_blocks,
    _key_points,
    _strip_leading_sentence,
)
from backend.tests.test_phase30_audit_batch import (
    SITE_URL,
    SETTINGS,
    _make_article,
    _make_image,
    _make_jpeg,
    _make_source,
    _migrated_db,
    _now_naive,
    _publish_committed,
    _read,
    _session,
    _words,
)
from backend.app.sitegen.build import build_site
from backend.app.services.article_discovery import make_slug
from datetime import timedelta


# A real-shaped story (cf. the live Yoro story): the first body
# paragraph IS the dek, a subhead follows, and the next paragraphs
# open with the Key points.
YORO_DEK = ("The Premier League\u2019s Key Match Incidents Panel has "
            "unanimously backed the decision to show Manchester United "
            "defender Leny Yoro a red card at Liverpool.")
YORO_SUMMARY = [
    YORO_DEK,
    "Yoro was sent off in the eighth minute of United\u2019s 4-0 "
    "Premier League defeat at Anfield on 22 November.",
    "United disputed that assessment, arguing that Isak would not "
    "have reached the ball before goalkeeper Senne Lammens.",
]
YORO_BODY = [
    YORO_DEK,
    {"type": "h", "text": "The incident"},
    "Yoro was sent off in the eighth minute of United\u2019s 4-0 "
    "Premier League defeat at Anfield on 22 November. Referee Sam "
    "Barrott judged that the defender had denied Liverpool striker "
    "Alexander Isak an obvious goalscoring opportunity.",
    "United disputed that assessment, arguing that Isak would not "
    "have reached the ball before goalkeeper Senne Lammens. The club "
    "pointed to the goalkeeper\u2019s starting position.",
    "The panel reviewed the footage on Monday. Its ruling was "
    "unanimous.",
]


def _yoro_story():
    return {"dek": YORO_DEK, "summary": list(YORO_SUMMARY),
            "body": list(YORO_BODY)}


# ---------------------------------------------------------------------------
# F4.1 — _strip_leading_sentence: the sentence-level primitive.
# ---------------------------------------------------------------------------

def test_f4_1a_exact_block_returns_none():
    assert _strip_leading_sentence(YORO_DEK, YORO_DEK) is None


def test_f4_1b_leading_sentence_stripped_remainder_kept():
    block = ("Yoro was sent off in the eighth minute. Referee Sam "
             "Barrott judged the challenge.")
    assert _strip_leading_sentence(
        block, "Yoro was sent off in the eighth minute.") == (
        "Referee Sam Barrott judged the challenge.")


def test_f4_1c_no_match_returns_block_unchanged():
    block = "The panel reviewed the footage on Monday."
    assert _strip_leading_sentence(block, "Yoro was sent off.") is block


def test_f4_1d_case_and_whitespace_insensitive():
    block = "The   council\nmet on Tuesday. It approved the budget."
    assert _strip_leading_sentence(
        block, "the council met on tuesday.") == (
        "It approved the budget.")


def test_f4_1e_prefix_of_longer_word_not_stripped():
    # "Work begins" is a prefix of "Work beginsnext" — not a
    # sentence boundary, so the block must survive untouched.
    block = "Work beginsnext month. The project will take two years."
    assert _strip_leading_sentence(block, "Work begins.") is block


def test_f4_1f_empty_sentence_is_noop():
    block = "The panel reviewed the footage on Monday."
    assert _strip_leading_sentence(block, "") is block
    assert _strip_leading_sentence(block, "   ") is block


# ---------------------------------------------------------------------------
# F4.2 — _dedup_body_blocks: dek + Key points out of the body only.
# ---------------------------------------------------------------------------

def test_f4_2a_dek_block_dropped_key_points_stripped():
    story = _yoro_story()
    deduped = _dedup_body_blocks(story)
    assert deduped == [
        {"type": "h", "text": "The incident"},
        "Referee Sam Barrott judged that the defender had denied "
        "Liverpool striker Alexander Isak an obvious goalscoring "
        "opportunity.",
        "The club pointed to the goalkeeper\u2019s starting position.",
        "The panel reviewed the footage on Monday. Its ruling was "
        "unanimous.",
    ]


def test_f4_2b_dek_as_first_sentence_of_longer_paragraph():
    story = {"dek": "The council met on Tuesday.",
             "summary": ["The council met on Tuesday.",
                         "The mayor praised the decision."],
             "body": ["The council met on Tuesday. It approved the "
                      "new budget.",
                      "The mayor praised the decision. Residents "
                      "welcomed the news.",
                      "Work begins next month."]}
    assert _dedup_body_blocks(story) == [
        "It approved the new budget.",
        "Residents welcomed the news.",
        "Work begins next month.",
    ]


def test_f4_2c_key_points_panel_still_derived_from_story():
    # The panel itself is unchanged by the body dedup: the dek is
    # dropped from it (T34.3 rule) and the points survive.
    assert _key_points(_yoro_story()) == YORO_SUMMARY[1:]


def test_f4_2d_no_dek_no_summary_body_unchanged():
    story = {"dek": "", "summary": [],
             "body": ["First paragraph. Second sentence.",
                      {"type": "h", "text": "Heading"},
                      "Another paragraph."]}
    assert _dedup_body_blocks(story) == list(story["body"])


def test_f4_2e_each_sentence_stripped_at_most_once():
    # The same sentence opens two paragraphs: only the first loses
    # it (the second keeps its text — nothing is ever deleted from
    # the page, the sentence still shows in the Key points panel).
    story = {"dek": "Lead sentence here, long enough to count.",
             "summary": ["Lead sentence here, long enough to count.",
                         "Repeated point sentence here, long enough."],
             "body": ["Repeated point sentence here, long enough. "
                      "First paragraph continues.",
                      "Repeated point sentence here, long enough. "
                      "Second paragraph continues."]}
    assert _dedup_body_blocks(story) == [
        "First paragraph continues.",
        "Repeated point sentence here, long enough. "
        "Second paragraph continues.",
    ]


def test_f4_2f_stored_story_not_mutated():
    story = _yoro_story()
    before = list(story["body"])
    _dedup_body_blocks(story)
    assert story["body"] == before
    assert story["dek"] == YORO_DEK
    assert story["summary"] == YORO_SUMMARY


def test_f4_2g_dek_not_at_body_start_left_alone():
    # A dek that does not open the body (e.g. a truncated-fallback
    # dek) is not hunted down mid-paragraph.
    story = {"dek": "Unrelated dek sentence here, long enough.",
             "summary": ["Unrelated dek sentence here, long enough."],
             "body": ["The body opens differently. It continues here.",
                      "Unrelated dek sentence here, long enough. "
                      "Quoted later in the text."]}
    assert _dedup_body_blocks(story) == list(story["body"])


# ---------------------------------------------------------------------------
# F4.3 — end to end: the rendered static article page.
# ---------------------------------------------------------------------------

# Mode A body (one paragraph per line): the dek is the first
# sentence of paragraph 1, the Key points are the first sentences
# of paragraphs 1–3. The 250-word filler line has no sentence
# boundary, so it contributes no Key point.
_E2E_BODY = (
    "The council met on Tuesday. It approved the new budget.\n"
    "The mayor praised the decision. Residents welcomed the news.\n"
    "Work begins next month. The project will take two years.\n"
    + _words(250))
_E2E_TITLE = "Council approves budget after late-night session"
_E2E_URL = "https://example.com/world/council-budget"


def _e2e_page(tmp_path):
    fresh_at = _now_naive() - timedelta(hours=1)
    db_path = _migrated_db(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    hero = _make_jpeg(images_dir / "hero.jpg", 1200, 675)
    _make_jpeg(images_dir / "hero-thumb.jpg", 400, 225)
    with _session(db_path) as session:
        source = _make_source(session, "gov", full_text=True, images=True)
        article = _make_article(
            session, source, _E2E_TITLE, _E2E_URL, content_mode="A",
            body=_E2E_BODY, summary="The council met on Tuesday.",
            published_at=fresh_at)
        _make_image(session, article, f"{_E2E_URL}/img.jpg",
                    1200, 675, local_path=str(hero))
        article_id = article.id
    assert _publish_committed(db_path, article_id)["status"] == "published"
    out_dir = tmp_path / "dist"
    stats = build_site(db_path, out_dir, site_url=SITE_URL, brand="USNews7",
                       settings=SETTINGS)
    assert stats["articles"] == 1
    return _read(out_dir, "article",
                 make_slug(_E2E_TITLE, _E2E_URL), "index.html")


def test_f4_3a_dek_and_key_points_appear_once_each(tmp_path):
    page = _e2e_page(tmp_path)
    # The dek renders once, as the dek.
    assert page.count(
        '<p class="story-dek">The council met on Tuesday.</p>') == 1
    assert "<p>The council met on Tuesday." not in page
    # Each Key point renders once, as a panel item — never again
    # as a body paragraph.
    for point in ("The mayor praised the decision.",
                  "Work begins next month."):
        assert page.count(f"<li>{point}</li>") == 1
        assert f"<p>{point}" not in page
    # The paragraphs keep their remaining sentences.
    assert "<p>It approved the new budget.</p>" in page
    assert "<p>Residents welcomed the news.</p>" in page
    assert "<p>The project will take two years.</p>" in page


def test_f4_3b_json_ld_matches_visible_body(tmp_path):
    page = _e2e_page(tmp_path)
    match = re.search(
        r'<script type="application/ld\+json">\n(.*?)\n</script>',
        page, re.DOTALL)
    assert match, "page has no JSON-LD block"
    data = json.loads(match.group(1))
    body = data["articleBody"]
    assert "The council met on Tuesday." not in body
    assert "The mayor praised the decision." not in body
    assert "Work begins next month." not in body
    assert "It approved the new budget." in body
    assert "Residents welcomed the news." in body
    # wordCount is counted on the deduped body, not the stored one.
    assert data["wordCount"] == len(body.split())


def test_f4_3c_title_unchanged(tmp_path):
    page = _e2e_page(tmp_path)
    match = re.search(r"<title>(.*?)</title>", page, re.DOTALL)
    assert match and match.group(1) == _E2E_TITLE + " | USNews7"
    # Phase 8 (A4.6/A4.10): the H1's hyphenated token is wrapped in
    # a nowrap span so the line never breaks after the hyphen — the
    # title TEXT is still verbatim, only the markup has the span.
    assert '<h1 class="story-title">Council approves budget after <span class="nb">late-night</span> session</h1>' in page
    assert re.search(r"<h1[^>]*>(.*?)</h1>", page, re.DOTALL).group(1).replace('<span class="nb">', "").replace("</span>", "") == _E2E_TITLE
