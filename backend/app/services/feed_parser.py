"""Feed parsing for the Autonomous News Engine (Phase 3, spec sections 7-9).

Primary parser: the ``feedparser`` library (handles RSS 2.0, Atom, RDF 1.0
and Media RSS out of the box). Fallback: a small native-XML parser built
on ``xml.etree`` for feeds feedparser chokes on (severely malformed XML
that is still salvageable, or a feed whose structure feedparser reports
as bozo with zero entries).

Contract: :func:`parse_feed` NEVER raises on a malformed feed. It always
returns a :class:`ParseResult` with whatever items could be recovered
(possibly none) plus a list of human-readable parse warnings.
"""

from __future__ import annotations

import html
import re
import struct
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

import feedparser

from backend.app.services.url_normalizer import (
    STRIPPED_TRACKING_PARAMS as TRACKING_PARAMS,
)
from backend.app.services.url_normalizer import normalized_url as _canonical_url

# ---------------------------------------------------------------------------
# Output types
# ---------------------------------------------------------------------------

# TRACKING_PARAMS is re-exported from the canonical normaliser
# (imported above): the strip list lives in exactly one place,
# backend/app/services/url_normalizer.py. See the stability rule in
# that module before changing it.


@dataclass
class FeedItem:
    """One normalised feed entry."""

    guid: str
    title: str
    link: str
    description: str = ""
    published_at: datetime | None = None  # UTC, aware
    updated_at: datetime | None = None    # UTC, aware
    author: str = ""
    categories: list[str] = field(default_factory=list)
    image_url: str = ""
    raw_hash_input: str = ""  # stable string the fingerprint is built from


@dataclass
class ParseResult:
    items: list[FeedItem] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    feed_title: str = ""
    feed_format: str = ""  # "rss" | "atom" | "rdf" | "sitemap" | "unknown"
    feed_link: str = ""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_DATE_FORMATS = (
    "%a, %d %b %Y %H:%M:%S %z",      # RFC 822 with numeric zone
    "%a, %d %b %Y %H:%M:%S %Z",      # RFC 822 with named zone
    "%a, %d %b %Y %H:%M %z",
    "%a, %d %b %y %H:%M:%S %z",
    "%d %b %Y %H:%M:%S %z",
    "%Y-%m-%dT%H:%M:%S%z",           # ISO 8601 with zone
    "%Y-%m-%dT%H:%M:%S.%f%z",
    "%Y-%m-%dT%H:%M:%S",             # ISO 8601 naive (assumed UTC)
    "%Y-%m-%dT%H:%M:%S.%f",
    "%Y-%m-%d %H:%M:%S%z",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d",
    "%d %B %Y %H:%M:%S",
    "%B %d, %Y %H:%M:%S",
    "%a %b %d %H:%M:%S %Y",          # asctime
)


def parse_date(value: str | None) -> datetime | None:
    """Parse a date string in any common feed format.

    Returns an aware UTC datetime, or None when the value is missing or
    unparseable. Never raises.
    """
    if not value or not str(value).strip():
        return None
    text = str(value).strip()
    # RFC 2822 / RFC 822 via the stdlib (handles "GMT", "+0000", etc.).
    try:
        dt = parsedate_to_datetime(text)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        pass
    # Normalise a trailing "Z" (UTC) and "+00:00"-style zones for strptime.
    candidate = text
    if candidate.endswith("Z"):
        candidate = candidate[:-1] + "+0000"
    candidate = re.sub(r"([+-]\d{2}):(\d{2})$", r"\1\2", candidate)
    for fmt in _DATE_FORMATS:
        try:
            dt = datetime.strptime(candidate, fmt)
        except (ValueError, OverflowError):
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    return None


def _struct_time_to_dt(value: struct.StructType | tuple | None) -> datetime | None:
    """Convert a feedparser ``*_parsed`` struct_time to aware UTC."""
    if not value:
        return None
    try:
        return datetime.fromtimestamp(time.mktime(value), tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def clean_text(value: object) -> str:
    """Strip HTML tags, unescape entities, collapse whitespace."""
    if value is None:
        return ""
    text = str(value)
    text = re.sub(r"<[^>]+>", " ", text)  # tags -> space (keeps word gaps)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def normalize_url(url: str) -> str:
    """Normalise a URL for dedup.

    Delegates to the single canonical normaliser
    (:mod:`backend.app.services.url_normalizer`); this wrapper keeps
    the Phase 3 call signature (plain string in, plain string out).
    ``TRACKING_PARAMS`` above is the same module's exact-name strip
    set, re-exported for callers that reference it.
    """
    return _canonical_url(url)


def _is_valid_url(url: str) -> bool:
    if not url:
        return False
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _pick_image(entry: dict) -> str:
    """Best image for an entry: largest media:content, else
    media:thumbnail, else an image enclosure."""
    best_url, best_area = "", 0
    for media in entry.get("media_content") or []:
        url = media.get("url", "")
        if not _is_valid_url(url):
            continue
        try:
            area = int(media.get("width") or 0) * int(media.get("height") or 0)
        except (TypeError, ValueError):
            area = 0
        if area >= best_area:
            best_url, best_area = url, area
    if best_url:
        return best_url
    for thumb in entry.get("media_thumbnail") or []:
        url = thumb.get("url", "")
        if _is_valid_url(url):
            return url
    for link in entry.get("enclosures") or []:
        if str(link.get("type", "")).startswith("image/") and _is_valid_url(link.get("href", "")):
            return link["href"]
    return ""


def _entry_link(entry: dict) -> str:
    """Canonical link for an entry: prefer rel=alternate / canonical."""
    for link in entry.get("links") or []:
        if link.get("rel") in ("alternate", "canonical") and _is_valid_url(link.get("href", "")):
            return link["href"]
    raw = entry.get("link", "")
    if _is_valid_url(raw):
        return raw
    # Malformed link: try to salvage an http(s) URL embedded in the text.
    if raw:
        match = re.search(r"https?://[^\s\"'<>]+", raw)
        if match:
            return match.group(0).rstrip(".,;")
    return ""


def _entry_guid(entry: dict, link: str) -> str:
    guid = str(entry.get("id") or entry.get("guid") or "").strip()
    if guid:
        return guid
    return link or ""


# ---------------------------------------------------------------------------
# feedparser path
# ---------------------------------------------------------------------------

def _parse_with_feedparser(content: bytes) -> ParseResult:
    """Parse with feedparser. Returns items + warnings; never raises."""
    result = ParseResult()
    parsed = feedparser.parse(content)
    if getattr(parsed, "bozo", False):
        exc = getattr(parsed, "bozo_exception", None)
        if exc is not None:
            result.warnings.append(f"feedparser: malformed feed ({exc})")
    feed = parsed.get("feed", {}) or {}
    result.feed_title = clean_text(feed.get("title", ""))
    result.feed_link = _entry_link({"links": feed.get("links", []),
                                    "link": feed.get("link", "")})
    version = str(parsed.get("version", "")).lower()
    if "atom" in version:
        result.feed_format = "atom"
    elif version.replace(" ", "").replace(".", "") in ("rss10", "rdf"):
        # feedparser reports RDF 1.0 feeds as "rss10" / "rss 1.0".
        result.feed_format = "rdf"
    elif "rss" in version:
        result.feed_format = "rss"
    else:
        result.feed_format = "unknown"

    seen: set[str] = set()
    for entry in parsed.get("entries", []) or []:
        link = _entry_link(entry)
        guid = _entry_guid(entry, link)
        dedup_key = guid or link
        if dedup_key and dedup_key in seen:
            result.warnings.append(
                f"duplicate entry skipped: {dedup_key[:120]}")
            continue
        if dedup_key:
            seen.add(dedup_key)
        title = clean_text(entry.get("title", ""))
        description = clean_text(
            entry.get("summary", "") or entry.get("description", ""))
        if not title and not link and not guid:
            # feedparser recovered an empty shell from broken XML; an
            # item with no title, no link and no guid is not an item.
            result.warnings.append("empty entry skipped (no title/link/guid)")
            continue
        published = _struct_time_to_dt(entry.get("published_parsed")) \
            or parse_date(entry.get("published")) \
            or _struct_time_to_dt(entry.get("updated_parsed")) \
            or parse_date(entry.get("updated"))
        # feedparser maps dc:date (RDF) and some Atom dates onto
        # "updated" only, so published falls back to updated here.
        updated = _struct_time_to_dt(entry.get("updated_parsed")) \
            or parse_date(entry.get("updated")) \
            or published
        categories = []
        for tag in entry.get("tags", []) or []:
            term = str(tag.get("term", "")).strip()
            if term:
                categories.append(term)
        author = clean_text(entry.get("author", ""))
        raw_hash_input = f"{title}\n{link}\n{published.isoformat() if published else ''}"
        result.items.append(FeedItem(
            guid=guid,
            title=title,
            link=link,
            description=description,
            published_at=published,
            updated_at=updated,
            author=author,
            categories=categories,
            image_url=_pick_image(entry),
            raw_hash_input=raw_hash_input,
        ))
    return result


# ---------------------------------------------------------------------------
# Native-XML fallback (feedparser found nothing usable)
# ---------------------------------------------------------------------------

_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "media": "http://search.yahoo.com/mrss/",
    "dc": "http://purl.org/dc/elements/1.1/",
    "content": "http://purl.org/rss/1.0/modules/content/",
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "rss1": "http://purl.org/rss/1.0/",
    "sm": "http://www.sitemaps.org/schemas/sitemap/0.9",
    "news": "http://www.google.com/schemas/sitemap-news/0.9",
    "image": "http://www.google.com/schemas/sitemap-image/1.1",
}


def _find_text(elem: ET.Element, names: list[str]) -> str:
    for name in names:
        child = elem.find(name, _NS)
        if child is not None and child.text:
            return child.text.strip()
    return ""


def _parse_native_xml(content: bytes) -> ParseResult:
    """Minimal RSS 2.0 / Atom / RDF 1.0 parser, plus Google News
    sitemaps (``<urlset>``). Raises on bad XML — the caller catches
    it and records a warning instead."""
    result = ParseResult()
    # Strip a leading BOM / junk before the XML declaration.
    text = content.decode("utf-8", errors="replace")
    start = text.find("<")
    if start > 0:
        text = text[start:]
    root = ET.fromstring(text.encode("utf-8", errors="replace"))
    tag = root.tag.split("}")[-1].lower()

    if tag == "sitemapindex":
        # A sitemap index lists sitemaps, not articles — there is
        # nothing to ingest from it.
        result.feed_format = "sitemap"
        result.warnings.append(
            "sitemap index: lists sitemaps, not articles")
        return result

    if tag == "urlset":
        # Google News sitemap (CNN's robots.txt-listed news sitemap,
        # 2026-11-30 — its RSS endpoints are frozen at 2023/2024):
        # <url><loc> + <news:news><news:title> /
        # <news:publication_date> + <image:image><image:loc>. A
        # sitemap carries no excerpt — description stays empty and
        # the monitor fills it from the article page's meta
        # description (head metadata only, never the body) for new
        # Mode B items. Newest first, so the per-source cap takes
        # the freshest stories.
        result.feed_format = "sitemap"
        entries = root.findall("sm:url", _NS) or root.findall("url")
        seen: set[str] = set()
        for elem in entries:
            loc = (elem.findtext("sm:loc", default="", namespaces=_NS)
                   or elem.findtext("loc", default="") or "").strip()
            if not _is_valid_url(loc):
                match = re.search(r"https?://[^\s\"'<>]+", loc)
                loc = match.group(0) if match else ""
            news = elem.find("news:news", _NS)
            title = ""
            pub = None
            if news is not None:
                title = (news.findtext("news:title", default="",
                                       namespaces=_NS) or "").strip()
                pub = parse_date(news.findtext(
                    "news:publication_date", default="",
                    namespaces=_NS))
            if pub is None:
                # A sitemap item without news:publication_date still
                # carries <lastmod>: use it rather than leaving the
                # item dateless — a dateless item is stamped with
                # the ingest time at publish and jumps to the top of
                # the homepage ahead of today's major news.
                pub = parse_date(
                    elem.findtext("sm:lastmod", default="",
                                  namespaces=_NS)
                    or elem.findtext("lastmod", default=""))
            image = ""
            img_loc = elem.find("image:image/image:loc", _NS)
            if img_loc is not None and img_loc.text:
                candidate = img_loc.text.strip()
                if _is_valid_url(candidate):
                    image = candidate
            if not loc:
                continue
            key = loc
            if key in seen:
                result.warnings.append(
                    f"duplicate entry skipped: {key[:120]}")
                continue
            seen.add(key)
            raw = (f"{clean_text(title)}\n{loc}\n"
                   f"{pub.isoformat() if pub else ''}")
            result.items.append(FeedItem(
                guid=loc, title=clean_text(title), link=loc,
                description="", published_at=pub, updated_at=pub,
                author="", categories=[], image_url=image,
                raw_hash_input=raw,
            ))
        result.items.sort(
            key=lambda i: i.published_at or datetime.min.replace(
                tzinfo=timezone.utc), reverse=True)
        return result

    def item_from(elem: ET.Element, is_atom: bool) -> FeedItem:
        if is_atom:
            title = _find_text(elem, ["atom:title"])
            link = ""
            for l in elem.findall("atom:link", _NS):
                if l.get("rel") in (None, "alternate", "canonical"):
                    link = l.get("href", "")
                    break
            desc = _find_text(elem, ["atom:summary", "atom:content"])
            pub = parse_date(_find_text(elem, ["atom:published"]))
            upd = parse_date(_find_text(elem, ["atom:updated"]))
            guid = _find_text(elem, ["atom:id"])
            author_el = elem.find("atom:author/atom:name", _NS)
            author = author_el.text.strip() if author_el is not None and author_el.text else ""
            cats = [c.get("term", "") for c in elem.findall("atom:category", _NS)
                    if c.get("term")]
        else:
            title = _find_text(elem, ["title", "dc:title"])
            link = _find_text(elem, ["link"])
            desc = _find_text(elem, ["description", "content:encoded", "dc:description"])
            pub = parse_date(_find_text(
                elem, ["pubDate", "dc:date", "dc:created"]))
            upd = pub
            guid = _find_text(elem, ["guid", "dc:identifier"])
            author = _find_text(elem, ["author", "dc:creator"])
            cats = [c.text.strip() for c in elem.findall("category", _NS)
                    if c.text and c.text.strip()]
        image = ""
        for m in elem.findall("media:content", _NS):
            url = m.get("url", "")
            if _is_valid_url(url):
                image = url
                break
        if not image:
            for t in elem.findall("media:thumbnail", _NS):
                if _is_valid_url(t.get("url", "")):
                    image = t.get("url")
                    break
        if not _is_valid_url(link):
            match = re.search(r"https?://[^\s\"'<>]+", link or "")
            link = match.group(0) if match else ""
        if not guid:
            guid = link
        raw = f"{clean_text(title)}\n{link}\n{pub.isoformat() if pub else ''}"
        return FeedItem(
            guid=guid, title=clean_text(title), link=link,
            description=clean_text(desc), published_at=pub, updated_at=upd,
            author=clean_text(author), categories=cats, image_url=image,
            raw_hash_input=raw,
        )

    seen: set[str] = set()
    if tag == "feed":  # Atom
        result.feed_format = "atom"
        result.feed_title = clean_text(_find_text(root, ["atom:title"]))
        entries = root.findall("atom:entry", _NS)
        for elem in entries:
            item = item_from(elem, is_atom=True)
            key = item.guid or item.link
            if key and key in seen:
                result.warnings.append(f"duplicate entry skipped: {key[:120]}")
                continue
            if key:
                seen.add(key)
            result.items.append(item)
    elif tag == "rdf":  # RDF 1.0
        result.feed_format = "rdf"
        result.feed_title = clean_text(
            _find_text(root, ["rss1:channel/rss1:title"]))
        entries = root.findall("rss1:item", _NS)
        for elem in entries:
            item = item_from(elem, is_atom=False)
            key = item.guid or item.link
            if key and key in seen:
                result.warnings.append(f"duplicate entry skipped: {key[:120]}")
                continue
            if key:
                seen.add(key)
            result.items.append(item)
    else:  # RSS 2.0 (rss/channel/item)
        result.feed_format = "rss"
        channel = root.find("channel")
        if channel is not None:
            result.feed_title = clean_text(
                channel.findtext("title", default=""))
            entries = channel.findall("item")
        else:
            entries = root.findall("item")
        for elem in entries:
            item = item_from(elem, is_atom=False)
            key = item.guid or item.link
            if key and key in seen:
                result.warnings.append(f"duplicate entry skipped: {key[:120]}")
                continue
            if key:
                seen.add(key)
            result.items.append(item)
    return result


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def parse_feed(content: bytes | str,
               source_url: str | None = None) -> ParseResult:
    """Parse feed ``content`` (bytes or str) into normalised items.

    Never raises: every failure mode is reported as warnings with
    whatever items could be recovered (possibly an empty list).
    """
    if isinstance(content, str):
        raw = content.encode("utf-8", errors="replace")
    else:
        raw = content or b""
    if not raw.strip():
        return ParseResult(warnings=["empty feed: no content received"])
    result = ParseResult()
    try:
        result = _parse_with_feedparser(raw)
    except Exception as exc:  # feedparser should not raise; be safe anyway
        result.warnings.append(f"feedparser crashed: {exc!r}")
    if result.items:
        result.items = _drop_empty_items(result)
        return result
    # feedparser found nothing: try the native-XML fallback before giving up.
    try:
        fallback = _parse_native_xml(raw)
        if fallback.items:
            fallback.items = _drop_empty_items(fallback)
            fallback.warnings = result.warnings + [
                "feedparser found no entries; native-XML fallback recovered "
                f"{len(fallback.items)} item(s)"]
            return fallback
        if fallback.feed_format == "sitemap":
            # A sitemap with no entries (an empty urlset, or a sitemap
            # index listing sitemaps rather than articles) is a real,
            # identified format — report it as such rather than the
            # feedparser "unknown".
            fallback.warnings = result.warnings + [
                "sitemap parsed: no entries"]
            return fallback
        result.warnings.append(
            "no entries found (feedparser + native-XML fallback agree)")
    except Exception as exc:
        result.warnings.append(f"native-XML fallback failed: {exc!r}")
    return result


def _drop_empty_items(result: ParseResult) -> list[FeedItem]:
    """Drop items with no title, no link and no guid (empty shells
    recovered from broken XML)."""
    kept = [i for i in result.items if i.title or i.link or i.guid]
    if len(kept) != len(result.items):
        result.warnings.append(
            f"dropped {len(result.items) - len(kept)} empty item(s) "
            "(no title/link/guid)")
    return kept


def fingerprint_for(item: FeedItem) -> str:
    """SHA-256 dedup key for a parsed item.

    Delegates to the canonical exact fingerprint
    (:func:`backend.app.services.fingerprints.exact_fingerprint`):
    normalised URL + normalised title. Note this no longer includes
    the publication date (the Phase 3 form did) — a re-published item
    with a corrected date is the same article.
    """
    from backend.app.services.fingerprints import exact_fingerprint

    return exact_fingerprint(_canonical_url(item.link), item.title)
