"""Q&A structured-answers tests — integration (2026-12-03): the #18
GEO-30 / #70 LLM-LOOPHOLE Q&A block. All tests are local: no network
calls. Article titles are never changed by any fix under test. Q&A
pairs are drawn ONLY from the body's own subhead sections — never the
dek or Key points (Fix 4: those render once, above the body), and
nothing is invented.
"""

import json
import re

from backend.app.sitegen.build import (
    _qa_html,
    _qa_pairs,
    _render_article_page,
)


def _ld_blocks(page: str) -> list[dict]:
    out = []
    for raw in re.findall(
            r'<script type="application/ld\+json">\s*(.*?)\s*</script>',
            page, re.S):
        out.append(json.loads(raw.replace("<\\/", "</")))
    return out


def test_qa_pairs_from_subheads():
    story = {"dek": "The minister resigned after the report.",
             "summary": ["The minister resigned after the report.",
                         "Parliament will debate the findings on Monday."],
             "body": ["The minister resigned after the report.",
                      {"type": "h", "text": "Markets react"},
                      "Stocks fell sharply on Tuesday. Traders were cautious.",
                      {"type": "h", "text": "What happens next"},
                      "Parliament will debate the findings on Monday. "
                      "A vote is expected next week."]}
    pairs = _qa_pairs(story)
    # Owner order 2026-12-20: the required "What happens next"
    # section renders in the body and is NOT duplicated as a
    # Q&A pair; ordinary subheads still contribute pairs.
    assert pairs == [("Markets react?",
                     "Stocks fell sharply on Tuesday.")]


def test_qa_pairs_skip_required_added_value_headings():
    # Both required added-value headings (owner order 2026-12-20)
    # are excluded case-insensitively; other subheads still pair.
    story = {"dek": "The minister resigned after the report.",
             "summary": ["The minister resigned after the report."],
             "body": ["The minister resigned after the report.",
                      {"type": "h", "text": "why it matters"},
                      "The report ends a long dispute over the "
                      "department and its budget for next year.",
                      {"type": "h", "text": "WHAT HAPPENS NEXT"},
                      "Parliament will debate the findings on "
                      "Monday and a vote is expected next week.",
                      {"type": "h", "text": "Markets react"},
                      "Stocks fell sharply on Tuesday."]}
    assert _qa_pairs(story) == [("Markets react?",
                                 "Stocks fell sharply on Tuesday.")]


def test_qa_pairs_skip_dek_and_key_points():
    # A subhead whose first paragraph opens with the dek / a Key
    # point contributes no pair — Fix 4: those render once already.
    story = {"dek": "The council met on Tuesday.",
             "summary": ["The council met on Tuesday.",
                         "The mayor praised the decision."],
             "body": [{"type": "h", "text": "The decision"},
                      "The council met on Tuesday. It was unanimous.",
                      {"type": "h", "text": "Reaction"},
                      "The mayor praised the decision. Work begins next month."]}
    pairs = _qa_pairs(story)
    # The first pair's answer is the paragraph's second sentence:
    # its first sentence IS the dek, so it is skipped, not repeated.
    assert pairs == [("The decision?",
                     "It was unanimous."),
                    ("Reaction?",
                     "Work begins next month.")]


def test_qa_pairs_skip_question_subheads():
    # Phase 8 (A6.11): a subhead that IS already a question
    # contributes no pair — the Q&A question would be the subhead
    # verbatim, duplicating the body. Only a statement subhead
    # becomes a question.
    story = {"dek": "The council met on Tuesday.",
             "summary": ["The council met on Tuesday."],
             "body": [{"type": "h", "text": "What is known about the crash?"},
                      "The jet went down near the strait. The pilot was rescued.",
                      {"type": "h", "text": "The decision"},
                      "The council met on Tuesday. It was unanimous."]}
    pairs = _qa_pairs(story)
    assert pairs == [("The decision?",
                     "It was unanimous.")]


def test_qa_pairs_empty_without_subheads():
    assert _qa_pairs({"dek": "Something happened.",
                      "summary": [], "body": ["Something happened."]}) == []
    assert _qa_html({"dek": "", "summary": [], "body": []}) == ""


def test_qa_renders_on_article_page():
    article = {"slug": "minister-resigns",
               "title": "Minister resigns after damning report",
               "original_published_at": None, "published_at": None,
               "discovered_at": None, "modified_at": None,
               "image": {"width": 1200, "height": 675}, "tags": [],
               "related": []}
    story = {"section": "politics", "topics": [],
             "dek": "The minister resigned after the report.",
             "summary": ["The minister resigned after the report.",
                         "Parliament will debate the findings on Monday."],
             "body": ["The minister resigned after the report.",
                      {"type": "h", "text": "Markets react"},
                      "Stocks fell sharply on Tuesday. Traders were cautious.",
                      {"type": "h", "text": "What happens next"},
                      "Parliament will debate the findings on Monday. "
                      "A vote is expected next week."],
             "image": None, "imageAlt": None, "readMins": 1}
    page = _render_article_page(article, story, site_url="https://usnews7.com",
                                brand="USNews7")
    assert "Questions and answers" in page
    assert "Markets react?" in page
    # The required section stays in the body only — no Q&A copy.
    assert "What happens next?" not in page
    assert "Stocks fell sharply on Tuesday." in page
    assert "A vote is expected next week." in page
    # The dek and Key points still appear exactly once each (Fix 4)
    # — the Q&A does not repeat them.
    assert page.count("The minister resigned after the report.") == 1
    # Owner order 2026-12-07: visible Q&A stays, FAQPage JSON-LD goes.
    faqs = [b for b in _ld_blocks(page) if b.get("@type") == "FAQPage"]
    assert faqs == []
