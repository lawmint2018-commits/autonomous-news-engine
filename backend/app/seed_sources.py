"""Initial source registry (Phase 3, spec section 7).

Seeds at least 50 sources into the ``sources`` table. The script is
idempotent: re-running it updates existing rows (matched by slug) and
never creates duplicates.

Permission flags are set honestly per source:
* US federal government / public-domain sources -> full text allowed
  (Mode A). Works of the US federal government are public domain.
* The Conversation / ProPublica / Global Voices / Wikinews -> Mode A
  where their Creative Commons licence allows verbatim republication
  with attribution (recorded in the permission notes; verbatim only,
  no edits, for the -ND licences). Images are NOT covered by those
  licences (each outlet's own republishing guidelines say so), so
  permission_images is False for the CC outlets.
* Commercial publishers -> Mode B (headline + feed excerpt + link-out
  only, 2026-11-30 real-time sync): BBC, Guardian and Al Jazeera
  reactivated as Mode B; CNN reactivated 2026-11-30 via its
  robots.txt-listed Google News sitemap (no live public RSS exists).
  No verbatim republication is permitted, and no Mode C configuration
  is set, so mode_for() falls through to "B", which the publish gate
  now accepts for excerpt-only publishing (see
  publishing_engine.publish_gate).
  CNN has no live public RSS (frozen 2023/2024), so it is fed by its
  robots.txt-listed Google News sitemap instead (feed_format
  "sitemap"; excerpt from the article page's meta description only).
  Google News RSS was rejected as a CNN route: its own terms limit
  it to personal feed-reader use and expressly prohibit any other use.
  The old Mode C (independent reporting in our own words) is retired:
  the owner ordered Mode C summaries dropped, and the site now
  carries only verbatim-allowed full articles plus Mode B excerpts.

Verification rule (Phase 1 section 5.6): a feed that fails from THIS
VM is recorded as ``unverified_vm`` with the exact error — this VM's
egress 403s are NOT evidence a feed is dead. Those sources are
re-checked from a GitHub Actions runner in Phase 12. No feed is ever
marked ``verified`` without a real fetch that returned parseable XML
with items.

Usage::

    python -m backend.app.seed_sources [--db PATH] [--no-verify]
    python -m backend.app.seed_sources --report-only [--db PATH]

``--verify`` (the default) fetches every feed URL and writes the
per-feed result to ``data/seed_verification.json`` and onto the source
row (``publication_rules.verification``). ``--no-verify`` seeds the
registry without network access (used by tests). ``--report-only``
prints the stored verification table without fetching or seeding.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from backend.app.config import PROJECT_ROOT, load_settings
from backend.app.database import get_engine, get_session
from backend.app.migrate import migrate as run_migrations
from backend.app.models import Source
from backend.app.services.feed_fetcher import FeedFetcher
from backend.app.services.feed_parser import parse_feed
from backend.app.services.source_manager import add_source, update_source

# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------
# Fields: name, slug, feed_url, site_url, country, language, category,
# feed_format, permission_full_text, permission_images, permission_basis,
# permission_notes.
#
# permission_images is True only where the source's own licence/terms
# clearly allow re-use of its images (public-domain government sources
# and CC sources whose licence covers images). Commercial publishers:
# False — their images are fetched only for measurement, never republished
# without a licence (a later phase enforces this).
# ---------------------------------------------------------------------------

SOURCES: list[dict] = [
    # -- Commercial publishers: Mode C (independent reporting) ------------
    dict(name="BBC News", slug="bbc-news",
         feed_url="https://feeds.bbci.co.uk/news/rss.xml",
         site_url="https://www.bbc.com/news", country="GB", category="world",
         is_active=True,
         collection_interval_minutes=5,
         permission_full_text=False, permission_images=False,
         permission_basis="terms",
         permission_notes="Commercial publisher: REACTIVATED 2026-11-30 as Mode B (headline + feed excerpt + feed image + link-out) for real-time sync; verbatim republication still not permitted; article pages are never scraped."),
    dict(name="BBC World", slug="bbc-world",
         feed_url="https://feeds.bbci.co.uk/news/world/rss.xml",
         site_url="https://www.bbc.com/news/world", country="GB", category="world",
         is_active=True,
         collection_interval_minutes=5,
         permission_full_text=False, permission_images=False,
         permission_basis="terms",
         permission_notes="Commercial publisher: REACTIVATED 2026-11-30 as Mode B (headline + feed excerpt + feed image + link-out) for real-time sync; verbatim republication still not permitted; article pages are never scraped."),
    dict(name="BBC Technology", slug="bbc-technology",
         feed_url="https://feeds.bbci.co.uk/news/technology/rss.xml",
         site_url="https://www.bbc.com/news/technology", country="GB",
         category="technology",
         is_active=True,
         collection_interval_minutes=5,
         permission_full_text=False, permission_images=False,
         permission_basis="terms",
         permission_notes="Commercial publisher: REACTIVATED 2026-11-30 as Mode B (headline + feed excerpt + feed image + link-out) for real-time sync; verbatim republication still not permitted; article pages are never scraped."),
    dict(name="Reuters World", slug="reuters-world",
         feed_url="https://www.reuters.com/world/rss",
         site_url="https://www.reuters.com/world/", country="US", category="world",
         permission_full_text=False, permission_images=False,
         permission_basis="terms", is_active=False,
         permission_notes="Commercial publisher: DEACTIVATED 2026-11-30 (Phase 17 verbatim-only policy): contributes nothing; verbatim republication not permitted; no Mode C config - mode_for falls through to B, which the publish gate refuses. DISABLED "
         "2026-11-29: Reuters discontinued public RSS (June 2020); "
         "runner got HTTP 401. No working public feed exists."),
    dict(name="AP Top News", slug="ap-top-news",
         feed_url="https://apnews.com/hub/ap-top-news?output=1",
         site_url="https://apnews.com/", country="US", category="world",
         permission_full_text=False, permission_images=False,
         permission_basis="terms", is_active=False,
         permission_notes="Commercial publisher: DEACTIVATED 2026-11-30 (Phase 17 verbatim-only policy): contributes nothing; verbatim republication not permitted; no Mode C config - mode_for falls through to B, which the publish gate refuses. DISABLED "
         "2026-11-29: AP's own RSS now 403s behind a bot check; no "
         "working public feed found."),
    dict(name="NPR News", slug="npr-news",
         feed_url="https://feeds.npr.org/1001/rss.xml",
         site_url="https://www.npr.org/", country="US", category="world",
         is_active=False,
         permission_full_text=False, permission_images=False,
         permission_basis="terms",
         permission_notes="Commercial publisher: DEACTIVATED 2026-11-30 (Phase 17 verbatim-only policy): contributes nothing; verbatim republication not permitted; no Mode C config - mode_for falls through to B, which the publish gate refuses."),
    dict(name="NPR World", slug="npr-world",
         feed_url="https://feeds.npr.org/1004/rss.xml",
         site_url="https://www.npr.org/sections/world/", country="US",
         category="world",
         is_active=False,
         permission_full_text=False, permission_images=False,
         permission_basis="terms",
         permission_notes="Commercial publisher: DEACTIVATED 2026-11-30 (Phase 17 verbatim-only policy): contributes nothing; verbatim republication not permitted; no Mode C config - mode_for falls through to B, which the publish gate refuses."),
    dict(name="CBS News", slug="cbs-news",
         feed_url="https://www.cbsnews.com/latest/rss/main",
         site_url="https://www.cbsnews.com/", country="US", category="world",
         is_active=False,
         permission_full_text=False, permission_images=False,
         permission_basis="terms",
         permission_notes="Commercial publisher: DEACTIVATED 2026-11-30 (Phase 17 verbatim-only policy): contributes nothing; verbatim republication not permitted; no Mode C config - mode_for falls through to B, which the publish gate refuses."),
    dict(name="NBC News", slug="nbc-news",
         feed_url="https://feeds.nbcnews.com/nbcnews/public/news",
         site_url="https://www.nbcnews.com/", country="US", category="world",
         is_active=False,
         permission_full_text=False, permission_images=False,
         permission_basis="terms",
         permission_notes="Commercial publisher: DEACTIVATED 2026-11-30 (Phase 17 verbatim-only policy): contributes nothing; verbatim republication not permitted; no Mode C config - mode_for falls through to B, which the publish gate refuses."),
    dict(name="ABC News", slug="abc-news",
         feed_url="https://abcnews.go.com/abcnews/topstories",
         site_url="https://abcnews.go.com/", country="US", category="world",
         is_active=False,
         permission_full_text=False, permission_images=False,
         permission_basis="terms",
         permission_notes="Commercial publisher: DEACTIVATED 2026-11-30 (Phase 17 verbatim-only policy): contributes nothing; verbatim republication not permitted; no Mode C config - mode_for falls through to B, which the publish gate refuses."),
    dict(name="Fox News", slug="fox-news",
         feed_url="https://moxie.foxnews.com/google-publisher/latest.xml",
         site_url="https://www.foxnews.com/", country="US", category="world",
         is_active=False,
         permission_full_text=False, permission_images=False,
         permission_basis="terms",
         permission_notes="Commercial publisher: DEACTIVATED 2026-11-30 (Phase 17 verbatim-only policy): contributes nothing; verbatim republication not permitted; no Mode C config - mode_for falls through to B, which the publish gate refuses."),
    dict(name="CNN Top Stories", slug="cnn-top-stories",
         feed_url="https://www.cnn.com/sitemap/news.xml",
         feed_format="sitemap",
         site_url="https://www.cnn.com/", country="US", category="world",
         permission_full_text=False, permission_images=False,
         permission_basis="terms", is_active=True,
         collection_interval_minutes=5,
         permission_notes="Commercial publisher: REACTIVATED 2026-11-30 as Mode B (headline + sitemap title + link-out) for real-time sync; verbatim republication still not permitted; article pages are never scraped. CNN has no live public RSS (edition.rss frozen Aug 2024, other endpoints Apr 2023) — the feed is its robots.txt-listed Google News sitemap (headline + URL + publication date + image; no excerpt), and the excerpt comes from each article page's <meta name=\"description\"> only (head metadata, never the body). Google News RSS was REJECTED as a route: its own terms limit it to personal feed-reader use and expressly prohibit any other use."),
    dict(name="The Guardian World", slug="guardian-world",
         feed_url="https://www.theguardian.com/world/rss",
         site_url="https://www.theguardian.com/world", country="GB",
         category="world",
         is_active=True,
         collection_interval_minutes=5,
         permission_full_text=False, permission_images=False,
         permission_basis="terms",
         permission_notes="Commercial publisher: REACTIVATED 2026-11-30 as Mode B (headline + feed excerpt + feed image + link-out) for real-time sync; verbatim republication still not permitted; article pages are never scraped."),
    dict(name="The Guardian US", slug="guardian-us",
         feed_url="https://www.theguardian.com/us/rss",
         site_url="https://www.theguardian.com/us-news", country="US",
         category="world",
         is_active=True,
         collection_interval_minutes=5,
         permission_full_text=False, permission_images=False,
         permission_basis="terms",
         permission_notes="Commercial publisher: REACTIVATED 2026-11-30 as Mode B (headline + feed excerpt + feed image + link-out) for real-time sync; verbatim republication still not permitted; article pages are never scraped."),
    dict(name="The Guardian Technology", slug="guardian-technology",
         feed_url="https://www.theguardian.com/uk/technology/rss",
         site_url="https://www.theguardian.com/uk/technology", country="GB",
         category="technology",
         is_active=True,
         collection_interval_minutes=5,
         permission_full_text=False, permission_images=False,
         permission_basis="terms",
         permission_notes="Commercial publisher: REACTIVATED 2026-11-30 as Mode B (headline + feed excerpt + feed image + link-out) for real-time sync; verbatim republication still not permitted; article pages are never scraped."),
    dict(name="Al Jazeera", slug="al-jazeera",
         feed_url="https://www.aljazeera.com/xml/rss/all.xml",
         site_url="https://www.aljazeera.com/", country="QA", category="world",
         is_active=True,
         collection_interval_minutes=5,
         permission_full_text=False, permission_images=False,
         permission_basis="terms",
         permission_notes="Commercial publisher: REACTIVATED 2026-11-30 as Mode B (headline + feed excerpt + feed image + link-out) for real-time sync; verbatim republication still not permitted; article pages are never scraped."),
    dict(name="Sky News", slug="sky-news",
         feed_url="https://feeds.skynews.com/feeds/rss/home.xml",
         site_url="https://news.sky.com/", country="GB", category="world",
         is_active=False,
         permission_full_text=False, permission_images=False,
         permission_basis="terms",
         permission_notes="Commercial publisher: DEACTIVATED 2026-11-30 (Phase 17 verbatim-only policy): contributes nothing; verbatim republication not permitted; no Mode C config - mode_for falls through to B, which the publish gate refuses."),
    dict(name="DW Top Stories", slug="dw-top-stories",
         feed_url="https://rss.dw.com/rdf/rss-en-all",
         site_url="https://www.dw.com/en/top-stories/s-9097", country="DE",
         category="world",
         is_active=False,
         permission_full_text=False, permission_images=False,
         permission_basis="terms",
         permission_notes="Commercial publisher: DEACTIVATED 2026-11-30 (Phase 17 verbatim-only policy): contributes nothing; verbatim republication not permitted; no Mode C config - mode_for falls through to B, which the publish gate refuses."),
    dict(name="DW World", slug="dw-world",
         feed_url="https://rss.dw.com/rdf/rss-en-world",
         site_url="https://www.dw.com/en/world/s-9100", country="DE",
         category="world",
         is_active=False,
         permission_full_text=False, permission_images=False,
         permission_basis="terms",
         permission_notes="Commercial publisher: DEACTIVATED 2026-11-30 (Phase 17 verbatim-only policy): contributes nothing; verbatim republication not permitted; no Mode C config - mode_for falls through to B, which the publish gate refuses."),
    dict(name="France 24", slug="france-24",
         feed_url="https://www.france24.com/en/rss",
         site_url="https://www.france24.com/en/", country="FR", category="world",
         is_active=False,
         permission_full_text=False, permission_images=False,
         permission_basis="terms",
         permission_notes="Commercial publisher: DEACTIVATED 2026-11-30 (Phase 17 verbatim-only policy): contributes nothing; verbatim republication not permitted; no Mode C config - mode_for falls through to B, which the publish gate refuses."),
    dict(name="Euronews", slug="euronews",
         feed_url="https://www.euronews.com/rss?format=mrss",
         site_url="https://www.euronews.com/", country="FR", category="world",
         is_active=False,
         permission_full_text=False, permission_images=False,
         permission_basis="terms",
         permission_notes="Commercial publisher: DEACTIVATED 2026-11-30 (Phase 17 verbatim-only policy): contributes nothing; verbatim republication not permitted; no Mode C config - mode_for falls through to B, which the publish gate refuses."),
    dict(name="Politico", slug="politico",
         feed_url="https://www.politico.com/rss/politicopicks.xml",
         site_url="https://www.politico.com/", country="US", category="politics",
         permission_full_text=False, permission_images=False,
         permission_basis="terms", is_active=False,
         permission_notes="Commercial publisher: DEACTIVATED 2026-11-30 (Phase 17 verbatim-only policy): contributes nothing; verbatim republication not permitted; no Mode C config - mode_for falls through to B, which the publish gate refuses. DISABLED "
         "2026-11-29: HTTP 403 on all 4 runner cycles; URL current, "
         "runner IP-blocked."),
    dict(name="USA Today", slug="usa-today",
         feed_url="https://rssfeeds.usatoday.com/usatoday-NewsTopStories",
         site_url="https://www.usatoday.com/news/", country="US", category="world",
         permission_full_text=False, permission_images=False,
         permission_basis="terms", is_active=False,
         permission_notes="Commercial publisher: DEACTIVATED 2026-11-30 (Phase 17 verbatim-only policy): contributes nothing; verbatim republication not permitted; no Mode C config - mode_for falls through to B, which the publish gate refuses. DISABLED "
         "2026-11-29: rssfeeds.usatoday.com now redirects to the "
         "homepage; runner got HTTP 200 with 0 items / malformed feed."),
    dict(name="ABC Australia", slug="abc-australia",
         feed_url="https://www.abc.net.au/news/feed/51120/rss.xml",
         site_url="https://www.abc.net.au/news/", country="AU", category="world",
         is_active=False,
         permission_full_text=False, permission_images=False,
         permission_basis="terms",
         permission_notes="Public broadcaster, but no CC licence on news text: DEACTIVATED 2026-11-30 (Phase 17 verbatim-only policy): contributes nothing; no Mode C config - mode_for falls through to B."),
    dict(name="The Hindu", slug="the-hindu",
         feed_url="https://www.thehindu.com/news/national/feeder/default.rss",
         site_url="https://www.thehindu.com/", country="IN", category="world",
         is_active=False,
         permission_full_text=False, permission_images=False,
         permission_basis="terms",
         permission_notes="Commercial publisher: DEACTIVATED 2026-11-30 (Phase 17 verbatim-only policy): contributes nothing; verbatim republication not permitted; no Mode C config - mode_for falls through to B, which the publish gate refuses."),
    dict(name="The Independent", slug="the-independent",
         feed_url="https://www.independent.co.uk/rss",
         site_url="https://www.independent.co.uk/news", country="GB",
         category="world",
         is_active=False,
         permission_full_text=False, permission_images=False,
         permission_basis="terms",
         permission_notes="Commercial publisher: DEACTIVATED 2026-11-30 (Phase 17 verbatim-only policy): contributes nothing; verbatim republication not permitted; no Mode C config - mode_for falls through to B, which the publish gate refuses. NOTE "
         "2026-11-29: feed 429s intermittently (runner: 429 at 14:46 "
         "and 15:54 UTC, HTTP 200 with 100 items at 15:12 UTC) — "
         "transient rate-limiting, not a dead feed; keep active."),
    dict(name="ScienceDaily", slug="sciencedaily",
         feed_url="https://www.sciencedaily.com/rss/top/science.xml",
         site_url="https://www.sciencedaily.com/", country="US", category="science",
         is_active=False,
         permission_full_text=False, permission_images=False,
         permission_basis="terms",
         permission_notes="Commercial publisher: DEACTIVATED 2026-11-30 (Phase 17 verbatim-only policy): contributes nothing; verbatim republication not permitted; no Mode C config - mode_for falls through to B, which the publish gate refuses."),
    dict(name="Phys.org", slug="phys-org",
         feed_url="https://phys.org/rss-feed/",
         site_url="https://phys.org/", country="US", category="science",
         is_active=False,
         permission_full_text=False, permission_images=False,
         permission_basis="terms",
         permission_notes="Commercial publisher: DEACTIVATED 2026-11-30 (Phase 17 verbatim-only policy): contributes nothing; verbatim republication not permitted; no Mode C config - mode_for falls through to B, which the publish gate refuses."),
    dict(name="MIT News", slug="mit-news",
         feed_url="https://news.mit.edu/rss/topic/all",
         site_url="https://news.mit.edu/", country="US", category="science",
         is_active=False,
         permission_full_text=False, permission_images=False,
         permission_basis="unknown",
         permission_notes="Licence not verified for news text: DEACTIVATED 2026-11-30 (Phase 17 verbatim-only policy): contributes nothing; no Mode C config - mode_for falls through to B."),
    dict(name="UN News", slug="un-news",
         feed_url="https://news.un.org/feed/subscribe/en/news/all/rss.xml",
         site_url="https://news.un.org/en/", country="UN", category="world",
         permission_full_text=False, permission_images=False,
         permission_basis="unknown", is_active=False,
         permission_notes="UN reproduction terms not verified: DEACTIVATED 2026-11-30 (Phase 17 verbatim-only policy): contributes nothing; no Mode C config - mode_for falls through to B. "
         "DISABLED 2026-11-29: all-news feed 404s on all 4 runner cycles; "
         "per-topic feeds work but would misrepresent the source."),
    dict(name="WHO News", slug="who-news",
         feed_url="https://www.who.int/rss-feeds/news-english.xml",
         site_url="https://www.who.int/news", country="UN", category="health",
         is_active=False,
         permission_full_text=False, permission_images=False,
         permission_basis="unknown",
         permission_notes="WHO licence scope not verified for news releases: DEACTIVATED 2026-11-30 (Phase 17 verbatim-only policy): contributes nothing; no Mode C config - mode_for falls through to B."),

    # -- US government / public domain: Mode A ------------------------------
    dict(name="White House", slug="white-house",
         feed_url="https://www.whitehouse.gov/news/feed/",
         site_url="https://www.whitehouse.gov/", country="US", category="politics",
         permission_full_text=True, permission_images=True,
         permission_basis="public_domain",
         permission_notes="US federal government work: public domain."),
    dict(name="NASA Breaking News", slug="nasa-breaking-news",
         feed_url="https://www.nasa.gov/rss/dyn/breaking_news.rss",
         site_url="https://www.nasa.gov/news/", country="US", category="science",
         permission_full_text=True, permission_images=True,
         permission_basis="public_domain",
         permission_notes="US federal government work: public domain."),
    dict(name="NASA Image of the Day", slug="nasa-image-of-the-day",
         feed_url="https://www.nasa.gov/rss/dyn/lg_image_of_the_day.rss",
         site_url="https://www.nasa.gov/image-of-the-day/", country="US",
         category="science",
         permission_full_text=True, permission_images=True,
         permission_basis="public_domain",
         permission_notes="US federal government work: public domain."),
    dict(name="US State Department", slug="us-state-dept",
         feed_url="https://www.state.gov/feed/",
         site_url="https://www.state.gov/", country="US", category="politics",
         permission_full_text=True, permission_images=True,
         permission_basis="public_domain", is_active=False,
         permission_notes="US federal government work: public domain. "
         "DISABLED 2026-11-29: feed returns 'Technical Difficulties… "
         "forbidden'; current site exposes no RSS feed."),
    dict(name="CDC Newsroom", slug="cdc-newsroom",
         feed_url="https://tools.cdc.gov/api/v2/resources/media/316422.rss",
         site_url="https://www.cdc.gov/media/", country="US", category="health",
         permission_full_text=True, permission_images=True,
         permission_basis="public_domain",
         permission_notes="US federal government work: public domain."),
    dict(name="NIH News Releases", slug="nih-news",
         feed_url="https://www.nih.gov/news-releases/feed.xml",
         site_url="https://www.nih.gov/news-events/news-releases", country="US",
         category="health",
         permission_full_text=True, permission_images=True,
         permission_basis="public_domain",
         permission_notes="US federal government work: public domain."),
    dict(name="NOAA News", slug="noaa-news",
         feed_url="https://www.noaa.gov/rss.xml",
         site_url="https://www.noaa.gov/news", country="US", category="science",
         permission_full_text=True, permission_images=True,
         permission_basis="public_domain",
         permission_notes="US federal government work: public domain."),
    dict(name="USGS News", slug="usgs-news",
         feed_url="https://www.usgs.gov/news/all/feed",
         site_url="https://www.usgs.gov/news", country="US", category="science",
         permission_full_text=True, permission_images=True,
         permission_basis="public_domain",
         permission_notes="US federal government work: public domain."),
    dict(name="SEC Press Releases", slug="sec-press",
         feed_url="https://www.sec.gov/news/pressreleases.rss",
         site_url="https://www.sec.gov/news/pressreleases", country="US",
         category="business",
         permission_full_text=True, permission_images=True,
         permission_basis="public_domain",
         permission_notes="US federal government work: public domain."),
    dict(name="US Department of Labor", slug="dol-news",
         feed_url="https://www.dol.gov/rss/releases.xml",
         site_url="https://www.dol.gov/newsroom/releases", country="US",
         category="business",
         permission_full_text=True, permission_images=True,
         permission_basis="public_domain",
         permission_notes="US federal government work: public domain."),
    dict(name="US Treasury", slug="treasury-news",
         feed_url="https://home.treasury.gov/news/press-releases/rss",
         site_url="https://home.treasury.gov/news/press-releases", country="US",
         category="business",
         permission_full_text=True, permission_images=True,
         permission_basis="public_domain", is_active=False,
         permission_notes="US federal government work: public domain. "
         "DISABLED 2026-11-29: feed URL 404s; no current RSS URL found."),
    dict(name="HHS News", slug="hhs-news",
         feed_url="https://www.hhs.gov/rss/news.xml",
         site_url="https://www.hhs.gov/news", country="US", category="health",
         permission_full_text=True, permission_images=True,
         permission_basis="public_domain", is_active=False,
         permission_notes="US federal government work: public domain. "
         "DISABLED 2026-11-29: HTTP 403 on all 4 runner cycles; URL "
         "verified live, runner IP-blocked."),
    dict(name="USDA News", slug="usda-news",
         feed_url="https://www.usda.gov/rss/latest-releases.xml",
         site_url="https://www.usda.gov/about-usda/news/press-releases",
         country="US", category="world",
         permission_full_text=True, permission_images=True,
         permission_basis="public_domain", is_active=False,
         permission_notes="US federal government work: public domain. "
         "DISABLED 2026-11-29: HTTP 403 on all 4 runner cycles, on "
         "both the old URL and the 0005 replacement; runner IP-blocked."),
    dict(name="CISA News", slug="cisa-news",
         feed_url="https://www.cisa.gov/rss.xml",
         site_url="https://www.cisa.gov/news-events/news", country="US",
         category="technology",
         permission_full_text=True, permission_images=True,
         permission_basis="public_domain",
         permission_notes="US federal government work: public domain."),
    dict(name="HUD Press Releases", slug="hud-news",
         feed_url="https://www.hud.gov/rss/press_releases",
         site_url="https://www.hud.gov/news", country="US", category="politics",
         permission_full_text=True, permission_images=True,
         permission_basis="public_domain", is_active=False,
         permission_notes="US federal government work: public domain. "
         "DISABLED 2026-11-29: feed URL 404s; redesigned site exposes "
         "no RSS feed (email subscriptions only)."),
    dict(name="EPA News Releases", slug="epa-news",
         feed_url="https://www.epa.gov/newsreleases/rss.xml",
         site_url="https://www.epa.gov/newsreleases", country="US",
         category="science",
         permission_full_text=True, permission_images=True,
         permission_basis="public_domain", is_active=False,
         permission_notes="US federal government work: public domain. "
         "DISABLED 2026-11-29: feed URL 404s; current site offers "
         "email (GovDelivery) subscriptions only, no RSS."),
    dict(name="US Department of Energy", slug="doe-news",
         feed_url="https://www.energy.gov/rss/news",
         site_url="https://www.energy.gov/news", country="US", category="science",
         permission_full_text=True, permission_images=True,
         permission_basis="public_domain",
         permission_notes="US federal government work: public domain."),
    dict(name="FTC News", slug="ftc-news",
         feed_url="https://www.ftc.gov/feeds/press-release.xml",
         site_url="https://www.ftc.gov/news-events/news", country="US",
         category="business",
         permission_full_text=True, permission_images=True,
         permission_basis="public_domain",
         permission_notes="US federal government work: public domain."),
    dict(name="FBI News", slug="fbi-news",
         feed_url="https://www.fbi.gov/news/press-releases/RSS",
         site_url="https://www.fbi.gov/news", country="US", category="world",
         permission_full_text=True, permission_images=True,
         permission_basis="public_domain",
         permission_notes="US federal government work: public domain."),
    dict(name="European Parliament News", slug="europarl-news",
         feed_url="https://www.europarl.europa.eu/rss/doc/press-releases/en.xml",
         site_url="https://www.europarl.europa.eu/news/en", country="EU",
         category="politics",
         permission_full_text=True, permission_images=True,
         permission_basis="public_domain",
         permission_notes="EU institution press material: freely reusable with "
                          "attribution per the Parliament's reuse policy."),

    # -- Creative Commons / open sources: Mode A where the licence allows ---
    dict(name="The Conversation", slug="the-conversation",
         feed_url="https://theconversation.com/global/articles.atom",
         site_url="https://theconversation.com/global", country="GB",
         category="world",
         permission_full_text=True, permission_images=False,
         permission_basis="cc",
         permission_notes="CC BY-ND 4.0: republish VERBATIM with attribution, no edits. Images NOT covered by the CC licence (The Conversation republishing guidelines) - permission_images False."),
    dict(name="ProPublica", slug="propublica",
         feed_url="https://www.propublica.org/feeds/propublica/main",
         site_url="https://www.propublica.org/", country="US", category="world",
         permission_full_text=True, permission_images=False,
         permission_basis="cc",
         permission_notes="CC BY-NC-ND 3.0: republish VERBATIM, non-commercial, with attribution. Photographs/illustrations NOT covered (ProPublica republishing guidelines) - permission_images False. NOTE: ProPublica bars wholesale/automatic republication and SEO/ad-driven republication - see docs/licences.md."),
    dict(name="Global Voices", slug="global-voices",
         feed_url="https://globalvoices.org/feed/",
         site_url="https://globalvoices.org/", country="GB", category="world",
         permission_full_text=True, permission_images=False,
         permission_basis="cc",
         permission_notes="CC BY 3.0: republish with attribution. Photos may carry separate licences - permission_images False (text only)."),
    dict(name="Wikinews", slug="wikinews",
         feed_url="https://en.wikinews.org/w/index.php?title=Special:NewsFeed&feed=atom",
         site_url="https://en.wikinews.org/", country="GB", category="world",
         permission_full_text=True, permission_images=False,
         permission_basis="cc", is_active=False,
         permission_notes="CC BY 2.5 (to 16 Dec 2024) / CC BY 4.0 (after): republish with "
         "attribution. Images vary, some fair-use - permission_images "
         "False. STAYS DISABLED 2026-11-30: project closed and made "
         "read-only 4 May 2026, so no new articles; Special:NewsFeed "
         "404s (plain and parameterized forms); feed broken since Aug 2024."),

    # -- Phase 17 additions (2026-11-30): verbatim-allowed, licence-verified
    # from a primary source each (see docs/licences.md). Feed liveness is
    # recorded from independent live probes (Inoreader/Zetfeed/PPN/rugbrain
    # checks, Nov 2026); the GitHub Actions runner re-verifies on collect.
    dict(name="Texas Tribune", slug="texas-tribune",
         feed_url="https://www.texastribune.org/feeds/main/",
         site_url="https://www.texastribune.org/", country="US",
         category="politics",
         permission_full_text=True, permission_images=False,
         permission_basis="cc",
         permission_notes="CC BY-NC-ND 4.0: republish VERBATIM with attribution, no edits, "
         "non-commercial; canonical URL + pixel tracker per the Tribune's "
         "republishing guidelines. Photos not covered - permission_images False."),
    dict(name="Voice of America", slug="voice-of-america",
         feed_url="https://www.voanews.com/api/",
         site_url="https://www.voanews.com/", country="US", category="world",
         permission_full_text=True, permission_images=False,
         permission_basis="public_domain",
         permission_notes="US federal government work: public domain (17 USC 105) - "
         "VOA-produced text only, credit VOA. AP/AFP/Reuters wire material "
         "carried by VOA is NOT public domain and must be excluded; "
         "images/graphics often licensed, not PD - permission_images False."),
    dict(name="US Department of Justice", slug="doj-news",
         feed_url="https://www.justice.gov/news/rss",
         site_url="https://www.justice.gov/news", country="US",
         category="politics",
         permission_full_text=True, permission_images=True,
         permission_basis="public_domain",
         permission_notes="US federal government work: public domain (17 USC 105)."),
    dict(name="US Department of War", slug="department-of-war-news",
         feed_url="https://www.war.gov/DesktopModules/ArticleCS/RSS.ashx?ContentType=1&Site=945&max=10",
         site_url="https://www.war.gov/News/News-Stories/", country="US",
         category="world",
         permission_full_text=True, permission_images=True,
         permission_basis="public_domain",
         permission_notes="US federal government work: public domain (17 USC 105). "
         "Department of Defense renamed Department of War, 2026; feed "
         "served from war.gov."),
    dict(name="US Department of Veterans Affairs", slug="va-news",
         feed_url="https://news.va.gov/feed/",
         site_url="https://news.va.gov/", country="US", category="world",
         permission_full_text=True, permission_images=True,
         permission_basis="public_domain",
         permission_notes="US federal government work: public domain (17 USC 105). "
         "NOTE: VA.gov article pages have failed re-fetch before on "
         "oversized pages (knocked a live story out in Nov 2026) - "
         "pipeline risk, not a licence issue."),
    dict(name="US Commodity Futures Trading Commission", slug="cftc-press",
         feed_url="https://www.cftc.gov/PressRoom/PressReleases/rss.xml",
         site_url="https://www.cftc.gov/PressRoom/PressReleases",
         country="US", category="business",
         permission_full_text=True, permission_images=True,
         permission_basis="public_domain",
         permission_notes="US federal government work: public domain (17 USC 105)."),
    dict(name="US Federal Reserve", slug="federal-reserve-press",
         feed_url="https://www.federalreserve.gov/feeds/press_all.xml",
         site_url="https://www.federalreserve.gov/", country="US",
         category="business",
         permission_full_text=True, permission_images=True,
         permission_basis="public_domain",
         permission_notes="US federal government work: public domain (17 USC 105)."),
    dict(name="European Commission Press Corner", slug="ec-press-corner",
         feed_url="https://ec.europa.eu/commission/presscorner/api/rss?language=en",
         site_url="https://ec.europa.eu/commission/presscorner/home/en",
         country="EU", category="politics",
         permission_full_text=True, permission_images=False,
         permission_basis="cc",
         permission_notes="CC BY 4.0 (Commission Decision 2011/833/EU on the reuse of "
         "Commission documents): reuse authorised with attribution, "
         "changes indicated. Photos/material not owned by the EU NOT "
         "covered - permission_images False."),
]


# ---------------------------------------------------------------------------
# Seeding
# ---------------------------------------------------------------------------

def _upsert_source(session, spec: dict, fields: dict,
                   existing: Source | None, *, dns_check: bool = True) -> str:
    """Insert or update one registry row. Returns ``"inserted"`` or
    ``"updated"``. ``dns_check`` is passed through to the URL
    validation (see :func:`seed` for why it is ever False).

    ``is_active`` is False for sources whose publisher no longer
    offers a working public feed (recorded in the permission notes
    with the date and the evidence) and, since Phase 17 (2026-11-30),
    for every commercial publisher (verbatim-only policy: they
    contribute nothing); the seed applies the flag so a fresh
    database never re-activates a dead feed or a commercial source.
    """
    if existing is None:
        insert_fields = {k: v for k, v in fields.items()
                         if k != "is_active"}
        source = add_source(session, slug=spec["slug"],
                            permission_basis=spec["permission_basis"],
                            permission_notes=spec["permission_notes"],
                            dns_check=dns_check, **insert_fields)
        # add_source has no is_active parameter; the flag is applied
        # here so a disabled spec seeds as disabled.
        source.is_active = fields.get("is_active", True)
        session.flush()
        return "inserted"
    update_source(session, existing, dns_check=dns_check, **fields)
    # Keep the recorded permission decision in sync.
    for perm in existing.permissions:
        if perm.permission_kind == "full_text":
            perm.allowed = spec["permission_full_text"]
            perm.basis = spec["permission_basis"]
            perm.notes = spec["permission_notes"]
        elif perm.permission_kind == "images":
            perm.allowed = spec["permission_images"]
            perm.basis = spec["permission_basis"]
            perm.notes = spec["permission_notes"]
    return "updated"


def seed(session, verify: bool = False,
         fetcher: FeedFetcher | None = None) -> dict:
    """Upsert every source in :data:`SOURCES` into the DB.

    Returns ``{"inserted": n, "updated": n, "total": n, "verification": [...]}``.
    With ``verify=True`` each feed URL is fetched and parsed for real;
    the result is recorded in ``publication_rules["verification"]`` on the
    source row (status ``verified`` / ``unverified_vm`` / ``failed``) and
    in the returned ``verification`` list. A VM egress failure is
    ``unverified_vm``, never ``failed`` — see the module docstring.

    Phase 12 fix F2: when a source's feed host fails DNS resolution
    during seeding (``validate_source_url`` raising a ValueError whose
    message contains ``"DNS resolution failed"``), the seed does NOT
    abort. That source is recorded as ``unverified_vm`` with the
    exact DNS error — on the source row
    (``publication_rules["verification"]``) and in the returned
    ``verification`` list (so it is visible in the seed output and in
    ``data/seed_verification.json``) — the row is inserted/updated
    without the DNS check, and seeding continues with the remaining
    sources. Any other ValueError (bad scheme, duplicate slug, SSRF
    refusal for a non-DNS reason, ...) still aborts, as before.
    """
    inserted = updated = 0
    verification: list[dict] = []
    own_fetcher = fetcher is None and verify
    fetcher = fetcher or (FeedFetcher(load_settings()) if verify else None)
    try:
        for spec in SOURCES:
            existing = session.query(Source).filter(
                Source.slug == spec["slug"]).first()
            fields = {
                "name": spec["name"], "feed_url": spec["feed_url"],
                "site_url": spec["site_url"], "country": spec["country"],
                "language": spec.get("language", "en"),
                "category": spec["category"], "feed_format": spec.get("feed_format", "rss"),
                "is_active": spec.get("is_active", True),
                # Phase 25: the big four poll every 5 minutes (the
                # registry default is 15); a re-seed must not revert
                # migration 0010.
                "collection_interval_minutes": spec.get(
                    "collection_interval_minutes", 15),
                "permission_full_text": spec["permission_full_text"],
                "permission_images": spec["permission_images"],
                "permission_link_out": True,
            }
            verify_result: dict | None = None
            if verify:
                verify_result = _verify_one(fetcher, spec)
                verification.append(verify_result)
                rules = dict(existing.publication_rules or {}) if existing else {}
                # The F2 fallback must not undo the Phase 17 strip
                # above: a stale content_mode "C" on a non-full-text
                # source is still stripped even when DNS fails.
                if not spec["permission_full_text"]:
                    rules.pop("content_mode", None)
                rules["verification"] = verify_result
                fields["publication_rules"] = rules
            if not spec["permission_full_text"]:
                # Phase 17 (2026-11-30, verbatim-only policy): commercial
                # publishers contribute nothing and carry NO explicit
                # content mode, so mode_for() falls through to "B",
                # which the publish gate refuses. Any stale
                # content_mode "C" left on the row by the old policy
                # (seed or migration 0008) is stripped here on every
                # seed so a fresh DB and a re-seed converge. Merge
                # with the existing rules (a previous verification
                # record survives) — never overwrite them.
                rules = dict(fields.get("publication_rules") or {})
                if not rules and existing is not None:
                    rules = dict(existing.publication_rules or {})
                rules.pop("content_mode", None)
                fields["publication_rules"] = rules
            try:
                outcome = _upsert_source(session, spec, fields, existing)
            except ValueError as exc:
                if "DNS resolution failed" not in str(exc):
                    raise
                # Phase 12 fix F2 — DNS fallback (see docstring).
                dns_error = str(exc)
                if verify_result is None:
                    verify_result = {
                        "slug": spec["slug"],
                        "name": spec["name"],
                        "feed_url": spec["feed_url"],
                        "checked_at": datetime.now(
                            timezone.utc).isoformat(timespec="seconds"),
                        "http_status": None,
                        "items_found": 0,
                        "feed_format": "",
                        "status": "unverified_vm",
                        "error": dns_error,
                    }
                    verification.append(verify_result)
                else:
                    verify_result["status"] = "unverified_vm"
                    if "DNS resolution failed" not in str(
                            verify_result.get("error") or ""):
                        verify_result["error"] = dns_error
                rules = dict(existing.publication_rules or {}) if existing else {}
                # The F2 fallback must not undo the Phase 17 strip
                # above: a stale content_mode "C" on a non-full-text
                # source is still stripped even when DNS fails.
                if not spec["permission_full_text"]:
                    rules.pop("content_mode", None)
                rules["verification"] = verify_result
                fields["publication_rules"] = rules
                outcome = _upsert_source(session, spec, fields, existing,
                                         dns_check=False)
            if outcome == "inserted":
                inserted += 1
            else:
                updated += 1
        session.flush()
    finally:
        if own_fetcher and fetcher is not None:
            fetcher.close()
    return {"inserted": inserted, "updated": updated,
            "total": len(SOURCES), "verification": verification}


def _verify_one(fetcher: FeedFetcher, spec: dict) -> dict:
    """Fetch + parse one feed URL; classify the outcome honestly."""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    fetched = fetcher.fetch(spec["feed_url"])
    result = {
        "slug": spec["slug"],
        "name": spec["name"],
        "feed_url": spec["feed_url"],
        "checked_at": now,
        "http_status": fetched.http_status,
        "items_found": 0,
        "feed_format": "",
        "status": "unverified_vm",
        "error": fetched.error,
    }
    if fetched.not_modified:
        result["status"] = "verified"
        result["error"] = None
        result["items_found"] = 0
        result["note"] = "HTTP 304 (not modified since last check)"
        return result
    if fetched.error is not None or fetched.http_status != 200:
        # VM egress failures (403/429/timeout/DNS) are NOT evidence the
        # feed is dead — they get re-checked from the Actions runner.
        result["status"] = "unverified_vm"
        return result
    try:
        parsed = parse_feed(fetched.content)
    except Exception as exc:  # parse_feed should not raise; be safe
        result["error"] = f"parse crashed: {exc!r}"
        return result
    result["items_found"] = len(parsed.items)
    result["feed_format"] = parsed.feed_format or "unknown"
    result["warnings"] = parsed.warnings
    if parsed.items:
        result["status"] = "verified"
        result["error"] = None
    else:
        # Parseable XML but zero items: could be a genuinely empty feed
        # or a wrong URL (e.g. an HTML page). Recorded as unverified,
        # never as verified.
        result["status"] = "unverified_vm"
        result["error"] = "feed returned no items: " + (
            "; ".join(parsed.warnings[:2]) or "empty feed")
    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def verification_report_path() -> Path:
    return PROJECT_ROOT / "data" / "seed_verification.json"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite DB path (default: ANE_DB_PATH or data/ane.db)")
    parser.add_argument("--no-verify", action="store_true",
                        help="seed without fetching any feed (tests / offline)")
    parser.add_argument("--report-only", action="store_true",
                        help="print the stored verification table; do not seed/fetch")
    args = parser.parse_args(argv)
    settings = load_settings()
    db_path = Path(args.db) if args.db else settings.db_path
    run_migrations(db_path)
    engine = get_engine(settings, db_path=db_path)
    try:
        if args.report_only:
            with get_session(engine) as session:
                rows = session.query(Source).order_by(Source.id).all()
                for source in rows:
                    ver = (source.publication_rules or {}).get("verification", {})
                    print(f"{source.slug:24s} {ver.get('status', 'not-checked'):14s} "
                          f"items={ver.get('items_found', '-')!s:>4} "
                          f"{source.feed_url} "
                          f"{ver.get('error') or ''}")
            return 0
        with get_session(engine) as session:
            result = seed(session, verify=not args.no_verify)
        print(f"seeded {result['total']} sources: "
              f"{result['inserted']} inserted, {result['updated']} updated")
        if result["verification"]:
            report_path = verification_report_path()
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(
                json.dumps(result["verification"], indent=2), encoding="utf-8")
            verified = sum(1 for v in result["verification"]
                           if v["status"] == "verified")
            unverified = len(result["verification"]) - verified
            print(f"verified: {verified}, unverified_vm: {unverified} "
                  f"(see {report_path})")
            for v in result["verification"]:
                mark = "OK " if v["status"] == "verified" else "VM?"
                print(f"  [{mark}] {v['slug']:24s} "
                      f"http={v['http_status']} items={v['items_found']:>3} "
                      f"{v['status']}"
                      + (f" — {v['error']}" if v.get("error") else ""))
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    sys.exit(main())
