"""Wikimedia Commons openly licensed photos (owner image-priority
rule, 2026-11-30): for realistic images of famous persons, the
FIRST priority is an openly licensed real photo — public domain
first, then CC licensed for commercial use — and AI generation is
only the fallback when no such image exists. Never AI-generate a
fake photo of a real identifiable person when a real openly
licensed photo exists.

Uses the Commons API (free, no key). Licence filter: public domain
first, then CC-BY / CC-BY-SA. Anything with NC (non-commercial)
or ND (no derivatives) is excluded, as is anything without a
recognisable free licence. A candidate is accepted only when the
file title contains the full searched name, so an unrelated photo
can never be attached to a person.

EVENT RELEVANCE (owner rule, 2026-11-30): the photo must be from
the SAME news event/period as the article — not a generic or
years-old photo of the same person. Before use, the image's date
and context (caption/description) are checked against the
article's event: the photo must have been taken in the event
window (from 45 days before the article's publication up to 7
days after it) and its caption/description must mention the
event's key terms; when no usable date is recorded, the caption
must mention at least two of the title's key terms. Anything that
fails relevance is rejected and the chain falls through to the AI
illustration.
"""

from __future__ import annotations

import hashlib
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

COMMONS_API = "https://commons.wikimedia.org/w/api.php"
USER_AGENT = "USNews7-ImageBot/1.0 (usnews7.com; contact via usnews7.com)"

#: Licence short names accepted, in priority order. Public domain
#: first; CC licences only when they allow commercial use.
PD_LICENSES = ("public domain", "pd")
CC_LICENSES = ("cc by-sa", "cc by", "cc-by-sa", "cc-by", "cc0")

_TAG_RE = re.compile(r"<[^>]*>")
_WS_RE = re.compile(r"\s+")


@dataclass
class CommonsPhoto:
    file_title: str
    page_url: str
    image_url: str
    thumb_url: str | None
    licence: str
    credit: str
    width: int = 0
    height: int = 0
    # Event-relevance evidence (owner rule): when the photo was
    # taken and what its caption/description says it shows.
    date_taken: datetime | None = None
    description: str = ""


#: Event window for a photo to count as "from that event": taken
#: no more than 45 days before the article was published, and no
#: more than 7 days after it (a photo taken after publication
#: cannot depict the reported event).
EVENT_WINDOW_BEFORE = timedelta(days=45)
EVENT_WINDOW_AFTER = timedelta(days=7)


def _plain(text: str | None) -> str:
    if not text:
        return ""
    return _WS_RE.sub(" ", _TAG_RE.sub(" ", text)).strip()


def licence_rank(licence: str) -> int | None:
    """0 = public domain, 1 = CC allowing commercial use, None =
    not usable (NC / ND / unknown / fair use)."""
    low = (licence or "").lower()
    if "nc" in low or "nd" in low or "fair use" in low:
        return None
    if any(token in low for token in PD_LICENSES):
        return 0
    if any(token in low for token in CC_LICENSES):
        return 1
    return None


def _parse_commons_date(raw: str | None) -> datetime | None:
    """Parse a Commons DateTimeOriginal/DateTime value
    (``YYYY-MM-DD HH:MM:SS`` or ISO-8601). Returns None when the
    value is missing or unparsable — a photo without a usable date
    is judged on its caption alone (see :func:`is_event_relevant`)."""
    if not raw:
        return None
    text = _plain(raw).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S"):
        try:
            dt = datetime.strptime(text[:19], fmt)
            return dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def is_event_relevant(photo: CommonsPhoto, keywords: list[str],
                      published_at: datetime | None) -> bool:
    """True when the photo plausibly shows the SAME event/period as
    the article: its date falls in the event window around the
    article's publication AND its caption/description mentions the
    event (at least one title key term); when no date is recorded,
    the caption must mention at least two key terms. A generic or
    years-old photo of the same person fails here and the chain
    falls through to the AI illustration."""
    context = (photo.description or "").lower()
    hits = [k for k in keywords if k and k.lower() in context]
    if photo.date_taken is not None and published_at is not None:
        pub = published_at
        if pub.tzinfo is None:
            pub = pub.replace(tzinfo=timezone.utc)
        if not (pub - EVENT_WINDOW_BEFORE
                <= photo.date_taken <= pub + EVENT_WINDOW_AFTER):
            return False
        return len(hits) >= 1
    # No usable date: demand stronger caption evidence.
    return len(hits) >= 2


def _api_get(params: dict, timeout_s: float = 20.0):
    import json
    query = urllib.parse.urlencode({**params, "format": "json"})
    req = urllib.request.Request(
        f"{COMMONS_API}?{query}",
        headers={"User-Agent": USER_AGENT}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:
        return None


def search_commons(name: str, limit: int = 5) -> list[CommonsPhoto]:
    """Search Commons files for ``name``. Returns usable photos
    (PD first, then CC commercial-use), each with minimal credit."""
    data = _api_get({
        "action": "query",
        "generator": "search",
        "gsrsearch": name,
        "gsrnamespace": "6",
        "gsrlimit": str(limit),
        "prop": "imageinfo",
        "iiprop": "url|extmetadata|size",
        "iiurlwidth": "1280",
    })
    if not data or "query" not in data:
        return []
    name_low = name.lower()
    found: list[tuple[int, CommonsPhoto]] = []
    for page in (data["query"].get("pages") or {}).values():
        title = page.get("title", "")
        # The file must actually be about the searched person/topic:
        # its title must contain the full name.
        if name_low not in title.lower():
            continue
        if not title.lower().endswith((".jpg", ".jpeg")):
            continue
        info = (page.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata") or {}
        licence = _plain(
            (meta.get("LicenseShortName") or {}).get("value", ""))
        rank = licence_rank(licence)
        if rank is None:
            continue
        artist = _plain((meta.get("Artist") or {}).get("value", ""))
        description = _plain(
            (meta.get("ImageDescription") or {}).get("value", ""))
        date_raw = ((meta.get("DateTimeOriginal") or {}).get("value")
                    or (meta.get("DateTime") or {}).get("value"))
        if licence_rank(licence) == 0:
            credit = f"Photo: {artist or 'Wikimedia Commons'}, public domain"
        else:
            credit = (f"Photo: {artist or 'Wikimedia Commons'}, "
                      f"{licence or 'CC licence'}")
        found.append((rank, CommonsPhoto(
            file_title=title,
            page_url=info.get("descriptionurl", ""),
            image_url=info.get("url", ""),
            thumb_url=info.get("thumburl"),
            licence=licence,
            credit=credit[:200],
            width=info.get("width", 0) or 0,
            height=info.get("height", 0) or 0,
            date_taken=_parse_commons_date(date_raw),
            description=description[:500],
        )))
    found.sort(key=lambda item: item[0])
    return [photo for _rank, photo in found]


def find_person_photo(names: list[str]) -> CommonsPhoto | None:
    """First usable openly licensed photo for any of the candidate
    names (public domain preferred across all candidates).

    NOTE: this is the name-only lookup. The worker must call
    :func:`find_event_photo` instead: a photo is only usable when
    it also matches the article's event/period (owner rule)."""
    best: CommonsPhoto | None = None
    best_rank: int | None = None
    for name in names:
        for photo in search_commons(name):
            rank = licence_rank(photo.licence)
            if rank is None:
                continue
            if best_rank is None or rank < best_rank:
                best, best_rank = photo, rank
                if rank == 0:
                    return best
    return best


def find_event_photo(names: list[str], keywords: list[str],
                     published_at: datetime | None) -> CommonsPhoto | None:
    """First openly licensed photo that is BOTH about the searched
    person/topic AND from the same event/period as the article
    (date in the event window + caption mentioning the event's key
    terms). Public domain preferred. Returns None when no candidate
    passes relevance — the caller then falls back to the AI
    illustration rather than using a generic or stale photo."""
    best: CommonsPhoto | None = None
    best_rank: int | None = None
    for name in names:
        for photo in search_commons(name):
            rank = licence_rank(photo.licence)
            if rank is None:
                continue
            if not is_event_relevant(photo, keywords, published_at):
                continue
            if best_rank is None or rank < best_rank:
                best, best_rank = photo, rank
                if rank == 0:
                    return best
    return best


def download_photo(photo: CommonsPhoto, timeout_s: float = 30.0) -> bytes | None:
    """Download the photo bytes (1280 px thumbnail when available,
    else the original). Returns None on any failure."""
    for url in (photo.thumb_url, photo.image_url):
        if not url:
            continue
        req = urllib.request.Request(
            url, headers={"User-Agent": USER_AGENT}, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                data = resp.read()
            if len(data) > 20_000 and resp.status == 200:
                return data
        except Exception:
            continue
    return None


def photo_cache_key(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]
