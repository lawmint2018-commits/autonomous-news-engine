"""Semrush rerun regressions 2026-12-14: hreflang conflicts,
email-protection broken links, low text/HTML."""
import json
import re

from backend.app.sitegen.build import (
    _CHROME_CSS_LINK, _json_ld_script, _protect_bare_emails,
    _publisher_json_ld, _render_not_found,
    _render_static_page, _STATIC_PAGES)


def _trust(slug="contact"):
    page = {p[0]: p for p in _STATIC_PAGES}[slug]
    return _render_static_page(
        path=f"/{slug}/", page_title=page[1], description=page[2],
        heading=page[3], intro=page[4], sections=page[5],
        site_url="https://usnews7.com", brand="USNews7")


def test_no_hreflang_single_language():
    for slug in ("about", "contact", "corrections", "privacy"):
        assert "hreflang" not in _trust(slug)


def test_no_plain_email_in_json_ld():
    blob = json.dumps(_publisher_json_ld("https://usnews7.com", "USNews7"))
    assert "lawmint2018@gmail.com" not in blob
    assert "email-protection" not in blob


def test_every_mailto_email_off_wrapped():
    for slug in ("about", "contact", "corrections", "privacy"):
        html = _trust(slug)
        for m in re.finditer(r'href="mailto:[^"]+"', html):
            before = html[max(0, m.start() - 200):m.start()]
            assert "<!--email_off-->" in before, (slug, m.group(0))
        # no bare email outside email_off regions in JSON-LD/head
        head = html.split("</head>")[0]
        assert "lawmint2018@gmail.com" not in head


def test_chrome_css_external_not_inline():
    html = _trust()
    assert _CHROME_CSS_LINK in html
    assert "<style>" not in html


def test_404_keeps_inline_css_and_wrapped_email():
    html = _render_not_found(site_url="https://usnews7.com", brand="USNews7")
    assert "<style>" in html and "hreflang" not in html
    assert "<!--email_off-->" in html


def test_hub_keyword_meta_intro_anchors():
    from backend.app.sitegen.build import _render_section_page
    h = _render_section_page(
        kind="topic", page_slug="iran-israel", label="Iran vs Israel",
        blurb="x", stories=[], site_url="https://usnews7.com",
        brand="USNews7")
    assert "Iran war news" in h and "hub-intro" in h
    assert 'href="/topic/iran-vs-america/"' in h
    assert "preconnect" in h and "hreflang" not in h

def test_bare_body_emails_email_off_wrapped():
    html = ("<p>Contact camille.m.gallo@nasa.gov or "
            "<a href=\"mailto:lawmint2018@gmail.com\">us</a></p>"
            "<script>{\"a\":\"x@y.gov\"}</script>")
    out = _protect_bare_emails(html)
    assert "<!--email_off-->camille.m.gallo@nasa.gov<!--/email_off-->" in out
    assert out.count("email_off") == 2  # open+close, script untouched


def test_json_ld_email_escaped_and_valid():
    s = _json_ld_script({"@type": "NewsArticle",
                         "articleBody": "mail a@b.gov now"})
    assert "a@b.gov" not in s and "\\u0040" in s
    data = json.loads(s.split("\n")[1])
    assert data["articleBody"] == "mail a@b.gov now"
