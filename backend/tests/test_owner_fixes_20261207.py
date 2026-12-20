"""Owner fixes 2026-12-07: branded pieces, bylines, FAQPage,
owner/editor/contact identity."""

import json
import re

import pytest

from backend.app.services.major import is_outlet_branded
from backend.app.sitegen.build import (
    _publisher_json_ld,
    _render_article_page,
    _render_static_page,
    _STATIC_PAGES,
)


@pytest.mark.parametrize("title,author", [
    ("The Guardian view on Lebanon: danger persists | Editorial",
     "Editorial"),
    ("Rachel Roddy’s recipe for panettone | A kitchen in Rome",
     "Rachel Roddy"),
    ("Flipping tasty: 17 delicious upside-down recipes",
     "Tim Dowling"),
    ("Share your memories and tributes to Michael Caine",
     "Guardian community team"),
    ("AI is raising concerns: tell us how you are responding",
     "Guardian community team"),
    ("The hospital bombed in a ceasefire – podcast", "Presenter"),
])
def test_outlet_branded_caught(title, author):
    assert is_outlet_branded(title, author=author)


@pytest.mark.parametrize("title,author", [
    ("Spotify Wrapped: what streaming stats tell us about music", None),
    ("Minister warns policy is a recipe for disaster", None),
    ("Fire chiefs call for funding amid rise in callouts", None),
    ("Guardian reporter wins award for investigation", "Staff"),
    ("Chef dies after subway attack", "Edward Helmore"),
])
def test_legitimate_news_kept(title, author):
    assert not is_outlet_branded(title, author=author)


def _article(author):
    return {"slug": "subway-story", "title": "Subway story",
            "author": author, "original_published_at": None,
            "published_at": None, "discovered_at": None,
            "modified_at": None, "image": {"width": 1200, "height": 675},
            "tags": [], "related": []}


def _story():
    return {"section": "us", "topics": [], "dek": "A dek.",
            "summary": ["A dek."],
            "body": ["First paragraph.", {"type": "h", "text": "Detail"},
                     "Second paragraph."],
            "image": None, "imageAlt": None, "readMins": 1}


def test_news_byline_is_newsroom_not_source_journalist():
    page = _render_article_page(
        _article("Edward Helmore"), _story(),
        site_url="https://usnews7.com", brand="USNews7")
    assert "By USNews7 Newsroom" in page
    assert "By Edward Helmore" not in page
    assert "FAQPage" not in page
    blocks = [json.loads(raw.replace("<\\/", "</")) for raw in re.findall(
        r'<script type="application/ld\+json">\s*(.*?)\s*</script>',
        page, re.S)]
    news = [b for b in blocks if b.get("@type") == "NewsArticle"][0]
    assert news["author"]["name"] == "USNews7 Newsroom"
    assert news["publisher"]["founder"]["name"] == "Nadeem Tanwari"
    assert "email" not in news["publisher"]  # CF obfuscation guard


def test_opinion_byline_exception_is_nadeem():
    page = _render_article_page(
        _article("Nadeem"), _story(),
        site_url="https://usnews7.com", brand="USNews7")
    assert 'By <a href="/author/nadeem/">Nadeem</a>' in page


def test_publisher_schema_owner_editor_email():
    publisher = _publisher_json_ld("https://usnews7.com", "USNews7")
    # Plain email removed from JSON-LD: CF obfuscation rewrites it
    # to /cdn-cgi/l/email-protection (Semrush broken link).
    assert "email" not in publisher
    assert publisher["founder"]["name"] == "Nadeem Tanwari"
    assert publisher["employee"]["jobTitle"] == "Owner and editor"
    assert "email" not in publisher["contactPoint"]
    assert publisher["contactPoint"]["url"].endswith("/contact/")


def test_trust_pages_name_owner_editor_and_email():
    pages = {page[0]: page for page in _STATIC_PAGES}
    for slug in ("about", "contact", "corrections"):
        _slug, title, description, heading, intro, sections = pages[slug]
        html = _render_static_page(
            path=f"/{slug}/", page_title=title,
            description=description, heading=heading, intro=intro,
            sections=sections, site_url="https://usnews7.com",
            brand="USNews7")
        assert "Nadeem Tanwari" in html
        assert "lawmint2018@gmail.com" in html
        assert "does not publish an email address" not in html
