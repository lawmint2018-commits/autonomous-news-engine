"""Q&A structured-answers tests — integration (2026-12-03): the #18
GEO-30 / #70 LLM-LOOPHOLE Q&A block. All tests are local: no network
calls; every database is a tmp file. Article titles are never changed
by any fix under test. Q&A pairs are drawn ONLY from the story's own
dek + Key points — nothing invented.
"""

import json
import re

from backend.app.sitegen.build import (
    _faq_json_ld,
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


def test_qa_pairs_from_dek_and_key_points():
    story = {"dek": "The minister resigned after the report.",
             "summary": ["The minister resigned after the report.",
                         "Parliament will debate the findings on Monday.",
                         "The opposition called for a full inquiry."]}
    pairs = _qa_pairs(story)
    assert pairs[0] == ("What happened?",
                        "The minister resigned after the report.")
    assert pairs[1][0] == "What are the key points?"
    assert "Parliament will debate" in pairs[1][1]
    assert "full inquiry" in pairs[1][1]


def test_qa_pairs_empty_without_dek_or_points():
    assert _qa_pairs({"dek": "", "summary": []}) == []
    assert _qa_html({"dek": "", "summary": []}) == ""
    assert _faq_json_ld({"dek": "", "summary": []}) == ""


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
                         "Parliament will debate the findings on Monday.",
                         "The opposition called for a full inquiry."],
             "body": ["The minister resigned after the report. "
                      "The announcement came late on Monday.",
                      "Parliament will debate the findings on Monday.",
                      "The opposition called for a full inquiry."],
             "image": None, "imageAlt": None, "readMins": 1}
    page = _render_article_page(article, story, site_url="https://usnews7.com",
                                brand="USNews7")
    assert "Questions and answers" in page
    assert "What happened?" in page
    assert "The minister resigned after the report." in page
    assert "What are the key points?" in page
    faqs = [b for b in _ld_blocks(page) if b.get("@type") == "FAQPage"]
    assert len(faqs) == 1
    qs = [e["name"] for e in faqs[0]["mainEntity"]]
    assert qs == ["What happened?", "What are the key points?"]
    # Answers are verbatim story text — nothing invented.
    answers = " ".join(e["acceptedAnswer"]["text"]
                       for e in faqs[0]["mainEntity"])
    assert "Parliament will debate" in answers
    assert "invented" not in answers.lower()
