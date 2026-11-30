"""Phase 19 tests (2026-11-30): CNN via its Google News sitemap +
self-chaining real-time collect.

* T19.1 — sitemap parser: a Google News sitemap yields FeedItems
  (title / link / publication date / sitemap image), newest first,
  feed_format "sitemap", description empty (a sitemap carries no
  excerpt).
* T19.2 — sitemap edge cases: an empty urlset yields no items and no
  crash; a sitemap index yields no items; an RSS feed still parses
  (the sitemap branch does not disturb the RSS path).
* T19.3 — extract_meta_description: name-first and content-first
  attribute orders, og:description fallback, no meta tag -> "",
  a meta tag in the body is NOT read (only <head> is scanned),
  entities unescaped.
* T19.4 — fetch_meta_description through the real fetcher
  (MockTransport, allow_private): 200 with a meta tag -> the
  description; 404 / transport error -> "" (never raises).
* T19.5 — monitor enrichment: a NEW Mode B article from a sitemap
  source gets its excerpt from the article page's meta description
  (capped at 200 chars); an article whose page has no meta tag stays
  excerpt-less; duplicates trigger no extra fetch.
* T19.6 — seed: the CNN spec is active, feed_format "sitemap", feed
  URL the robots.txt-listed news sitemap.
* T19.7 — self-chaining collect (workflow YAML): the collect
  workflow declares the repository_dispatch trigger, the chain
  dispatch step that always runs after the guard passes, the
  single-run guard, the 5-minute pace sleep, and the 30-minute cron
  backup.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
import yaml

from backend.app import migrate as migrate_mod
from backend.app.config import load_settings
from backend.app.database import get_engine, get_session
from backend.app.models import Article, Source
from backend.app.seed_sources import SOURCES
from backend.app.services.feed_fetcher import FeedFetcher
from backend.app.services.feed_monitor import _insert_new_items
from backend.app.services.feed_parser import FeedItem, parse_feed
from backend.app.services.meta_description import (
    extract_meta_description,
    fetch_meta_description,
)
from backend.app.services.permission_manager import MAX_EXCERPT_CHARS
from backend.app.services.source_manager import add_source

SETTINGS = load_settings(env={})
PROJECT_ROOT = Path(__file__).resolve().parents[2]

SITEMAP_XML = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"
        xmlns:news="http://www.google.com/schemas/sitemap-news/0.9"
        xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">
  <url>
    <loc>https://www.cnn.com/2026/11/30/us/alaska-earthquake-test</loc>
    <news:news>
      <news:publication><news:name>CNN</news:name><news:language>en</news:language></news:publication>
      <news:publication_date>2026-11-30T06:43:15.810Z</news:publication_date>
      <news:title>Strong 7.4-magnitude earthquake near Alaska prompts brief tsunami advisory</news:title>
    </news:news>
    <image:image><image:loc>https://media.cnn.com/api/v1/images/stellar/test-quake.jpg</image:loc></image:image>
  </url>
  <url>
    <loc>https://www.cnn.com/2026/11/29/politics/senate-test</loc>
    <news:news>
      <news:publication><news:name>CNN</news:name><news:language>en</news:language></news:publication>
      <news:publication_date>2026-11-29T11:45:15.000Z</news:publication_date>
      <news:title>Senate reaches deal on spending bill</news:title>
    </news:news>
  </url>
  <url>
    <loc>https://www.cnn.com/2026/11/30/tech/ai-test</loc>
    <news:news>
      <news:publication><news:name>CNN</news:name><news:language>en</news:language></news:publication>
      <news:publication_date>2026-11-30T06:22:34.000Z</news:publication_date>
      <news:title>AI chipmaker unveils new processor</news:title>
    </news:news>
  </url>
</urlset>
"""

EMPTY_SITEMAP_XML = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"
        xmlns:news="http://www.google.com/schemas/sitemap-news/0.9"
        xmlns:image="http://www.google.com/schemas/sitemap-image/1.1"></urlset>
"""

RSS_XML = """<?xml version="1.0"?>
<rss version="2.0"><channel><title>Test</title>
<item><title>Plain RSS still works</title>
<link>https://example.com/rss/1</link>
<description>A plain RSS item.</description>
<pubDate>Mon, 30 Nov 2026 06:00:00 GMT</pubDate></item>
</channel></rss>
"""

LONG_META = (
    "Ministers say the new framework will reshape how the country "
    "handles energy security, with binding targets for renewables, "
    "a levy on imported gas, and a fast-track consent regime for "
    "offshore wind that officials claim could cut approval times "
    "from seven years to eighteen months."
)  # 300+ chars: the 200-char cap must bite.


def _migrated_db(tmp_path, name="test.db"):
    db_path = tmp_path / name
    migrate_mod.migrate(db_path)
    return db_path


def _make_sitemap_source(session):
    return add_source(
        session, name="CNN Top Stories", slug="cnn-top-stories",
        feed_url="https://www.cnn.com/sitemap/news.xml",
        feed_format="sitemap",
        permission_full_text=False, permission_images=False,
        permission_basis="terms", category="world")


# ---------------------------------------------------------------------------
# T19.1 — sitemap parser
# ---------------------------------------------------------------------------

def test_t19_1_sitemap_parses_newest_first():
    result = parse_feed(SITEMAP_XML.encode("utf-8"))
    assert result.feed_format == "sitemap", result.warnings
    assert len(result.items) == 3, [i.title for i in result.items]
    # Newest first: the 06:43 Alaska quake, then the 06:22 AI story,
    # then the Nov 29 Senate story.
    assert result.items[0].title.startswith("Strong 7.4-magnitude")
    assert result.items[0].link == (
        "https://www.cnn.com/2026/11/30/us/alaska-earthquake-test")
    assert result.items[0].published_at == datetime(
        2026, 11, 30, 6, 43, 15, 810000, tzinfo=timezone.utc)
    assert result.items[0].image_url == (
        "https://media.cnn.com/api/v1/images/stellar/test-quake.jpg")
    # A sitemap carries no excerpt.
    assert all(i.description == "" for i in result.items)
    # No image on the Senate entry; its guid is its link.
    senate = result.items[2]
    assert senate.title == "Senate reaches deal on spending bill"
    assert senate.image_url == ""
    assert senate.guid == senate.link
    assert result.items[1].title == "AI chipmaker unveils new processor"


# ---------------------------------------------------------------------------
# T19.2 — sitemap edge cases + RSS unaffected
# ---------------------------------------------------------------------------

def test_t19_2_sitemap_edge_cases_and_rss_unaffected():
    empty = parse_feed(EMPTY_SITEMAP_XML.encode("utf-8"))
    assert empty.feed_format == "sitemap"
    assert empty.items == []
    index = parse_feed(
        b'<?xml version="1.0"?><sitemapindex '
        b'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        b'<sitemap><loc>https://www.cnn.com/sitemap/news.xml</loc>'
        b'</sitemap></sitemapindex>')
    assert index.items == []
    rss = parse_feed(RSS_XML.encode("utf-8"))
    assert rss.feed_format == "rss"
    assert len(rss.items) == 1
    assert rss.items[0].title == "Plain RSS still works"
    assert rss.items[0].description == "A plain RSS item."


# ---------------------------------------------------------------------------
# T19.3 — extract_meta_description
# ---------------------------------------------------------------------------

def test_t19_3_meta_description_extraction():
    assert extract_meta_description(
        '<html><head><meta name="description" content="Hello world.">'
        '</head><body>x</body></html>') == "Hello world."
    # Content attribute first.
    assert extract_meta_description(
        '<html><head><meta content="Reversed order." '
        'name="description"></head></html>') == "Reversed order."
    # og:description fallback.
    assert extract_meta_description(
        '<html><head><meta property="og:description" '
        'content="Open Graph summary."></head></html>') == (
        "Open Graph summary.")
    # A meta tag in the body is NOT read — only <head> is scanned.
    assert extract_meta_description(
        '<html><head><title>No meta here</title></head><body>'
        '<meta name="description" content="Body decoy."></body>'
        '</html>') == ""
    # No meta tag at all.
    assert extract_meta_description(
        '<html><head><title>Nothing</title></head></html>') == ""
    # Entities unescaped, whitespace collapsed.
    assert extract_meta_description(
        '<html><head><meta name="description" content="Fish &amp; '
        'chips   are  great."></head></html>') == (
        "Fish & chips are great.")
    assert extract_meta_description(b"") == ""
    assert extract_meta_description("") == ""


# ---------------------------------------------------------------------------
# T19.4 — fetch_meta_description through the real fetcher
# ---------------------------------------------------------------------------

def _mock_fetcher(handler):
    return FeedFetcher(
        settings=SETTINGS, transport=httpx.MockTransport(handler),
        allow_private=True)


def test_t19_4_fetch_meta_description():
    html = ('<html><head><meta name="description" '
            'content="Fetched summary."></head></html>')

    def ok(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=html.encode("utf-8"))

    assert fetch_meta_description(
        _mock_fetcher(ok), "http://127.0.0.1/article") == (
        "Fetched summary.")

    def not_found(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, content=b"nope")

    assert fetch_meta_description(
        _mock_fetcher(not_found), "http://127.0.0.1/missing") == ""

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    assert fetch_meta_description(
        _mock_fetcher(boom), "http://127.0.0.1/down") == ""
    assert fetch_meta_description(_mock_fetcher(ok), "") == ""


# ---------------------------------------------------------------------------
# T19.5 — monitor enrichment for new sitemap Mode B articles
# ---------------------------------------------------------------------------

class _RecordingFetcher:
    """A stub fetcher: serves canned article HTML, records the URLs
    it was asked for. No network."""

    def __init__(self, pages: dict[str, str]):
        self.pages = pages
        self.fetched: list[str] = []

    def fetch(self, url: str):
        self.fetched.append(url)

        class _Result:
            pass

        result = _Result()
        result.error = None
        result.content = self.pages.get(url, "").encode("utf-8")
        return result


def test_t19_5_monitor_enriches_new_sitemap_mode_b(tmp_path):
    db_path = _migrated_db(tmp_path)
    now = datetime(2026, 11, 30, 6, 50, tzinfo=timezone.utc)
    engine = get_engine(SETTINGS, db_path=db_path)
    try:
        with get_session(engine) as session:
            cnn = _make_sitemap_source(session)
            session.commit()
        fetcher = _RecordingFetcher({
            "https://www.cnn.com/2026/11/30/us/alaska-earthquake-test":
                '<html><head><meta name="description" content="'
                + LONG_META + '"></head><body>body text never used'
                '</body></html>',
            "https://www.cnn.com/2026/11/29/politics/senate-test":
                "<html><head><title>No meta</title></head></html>",
        })
        items = [
            FeedItem(guid="https://www.cnn.com/2026/11/30/us/alaska-earthquake-test",
                     title="Strong 7.4-magnitude earthquake near Alaska",
                     link="https://www.cnn.com/2026/11/30/us/alaska-earthquake-test",
                     description="", published_at=now),
            FeedItem(guid="https://www.cnn.com/2026/11/29/politics/senate-test",
                     title="Senate reaches deal on spending bill",
                     link="https://www.cnn.com/2026/11/29/politics/senate-test",
                     description="",
                     published_at=datetime(2026, 11, 29, 11, 45,
                                           tzinfo=timezone.utc)),
        ]
        with get_session(engine) as session:
            cnn = session.query(Source).filter_by(
                slug="cnn-top-stories").one()
            new, jobs, skipped = _insert_new_items(
                session, cnn, items, now, dry_run=False,
                settings=SETTINGS, fetcher=fetcher)
            assert (new, jobs, skipped) == (2, 0, 0)
            # Only the two new articles were fetched for enrichment.
            assert fetcher.fetched == [
                "https://www.cnn.com/2026/11/30/us/alaska-earthquake-test",
                "https://www.cnn.com/2026/11/29/politics/senate-test",
            ]
            quake = session.query(Article).filter_by(
                canonical_url="https://www.cnn.com/2026/11/30/us/alaska-earthquake-test").one()
            assert quake.content_mode == "B"
            # The meta description, capped at 200 chars (199 + …).
            assert quake.summary is not None
            assert len(quake.summary) == MAX_EXCERPT_CHARS
            assert quake.summary.endswith("…")
            assert quake.summary.startswith(LONG_META[:100])
            # The page without a meta tag stays excerpt-less: the
            # publish gate will refuse it rather than publish it
            # without an excerpt.
            senate = session.query(Article).filter_by(
                canonical_url="https://www.cnn.com/2026/11/29/politics/senate-test").one()
            assert not (senate.summary or "").strip()
            # A second insert of the same items finds duplicates and
            # fetches nothing more.
            new2, _, _ = _insert_new_items(
                session, cnn, items, now, dry_run=False,
                settings=SETTINGS, fetcher=fetcher)
            assert new2 == 0
            assert len(fetcher.fetched) == 2
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T19.6 — seed: CNN is active via its news sitemap
# ---------------------------------------------------------------------------

def test_t19_6_cnn_seed_is_active_sitemap():
    cnn = next(s for s in SOURCES if s["slug"] == "cnn-top-stories")
    assert cnn["is_active"] is True
    assert cnn.get("feed_format") == "sitemap"
    assert cnn["feed_url"] == "https://www.cnn.com/sitemap/news.xml"
    assert cnn["permission_full_text"] is False


# ---------------------------------------------------------------------------
# T19.7 — self-chaining collect workflow shape
# ---------------------------------------------------------------------------

def _collect_workflow():
    with open(PROJECT_ROOT / ".github" / "workflows" / "collect.yml") as fh:
        return yaml.safe_load(fh)


def _collect_triggers(wf):
    # PyYAML parses the YAML 1.1 `on:` key as boolean True (the
    # same gotcha the Phase 9/10/11 workflow tests handle).
    return wf.get(True, wf.get("on", {}))


def test_t19_7_self_chaining_collect_workflow():
    wf = _collect_workflow()
    triggers = _collect_triggers(wf)
    # The chain trigger: repository_dispatch events from the chain
    # itself (GITHUB_TOKEN-triggered repository_dispatch DOES start
    # a run — the documented exception to the token rule).
    dispatch = triggers.get("repository_dispatch", {})
    types = dispatch.get("types", []) if isinstance(dispatch, dict) else []
    assert "ane-collect-chain" in types
    # The cron is a sparse BACKUP (self-heal only), not the driver.
    crons = [s.get("cron", "") for s in triggers.get("schedule", [])]
    assert crons == ["0,30 * * * *"], crons
    steps = wf["jobs"]["collect"]["steps"]
    by_name = {s.get("name", ""): s for s in steps}
    assert any("sleep" in name.lower() or "pace" in name.lower()
               for name in by_name), list(by_name)
    guard = next(s for n, s in by_name.items() if "guard" in n.lower())
    assert "proceed" in str(guard.get("run", ""))
    chain = next(s for n, s in by_name.items()
                 if "chain" in n.lower() and "dispatch" in n.lower())
    # The chain dispatch runs even when the work failed, as long as
    # the guard passed — a single failed run must not kill the chain.
    assert "always()" in str(chain.get("if", ""))
    assert "proceed" in str(chain.get("if", ""))
    assert "dispatches" in str(chain.get("run", ""))
    assert "ane-collect-chain" in str(chain.get("run", ""))
    # Runs still serialize (one writer on the versioned DB).
    assert wf["concurrency"]["group"] == "ane-collect"
    assert wf["concurrency"]["cancel-in-progress"] is False
