"""Openverse real-photo lookup (owner order 2026-12-01).

Free real photographs for the rewrite image chain, from
`api.openverse.org <https://api.openverse.org/>`_ — the
openly-licensed-media aggregator (Flickr CC, Wikimedia Commons and
more). No API key, no account, zero budget: anonymous calls are
rate-limited (20/min, 200/day per IP) and every call is paced
here (one search per 3 s, module-level, shared by all callers in
the process).

Only licences that allow COMMERCIAL use are requested
(``license=by,by-sa,cc0,pdm`` — CC BY, CC BY-SA, CC0 public-domain
dedication, Public Domain Mark). NC (non-commercial) and ND
(no-derivatives — the chain resizes) licences are excluded. The
returned credit is the photographer's attribution string
(creator + licence); it never names a news source.

This replaces the Pollinations AI-illustration leg of the image
chain (removed 2026-12-01: the owner called the AI illustrations
"childish" and wants real photos). Getty Images is NOT used:
Getty photos are paid and copyrighted, and using them without a
licence is infringement — the owner asked for Getty by name and
was told it cannot be used; this module is the free replacement.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime

API_URL = "https://api.openverse.org/v1/images/"
USER_AGENT = "USNews7-Rewriter/1.0 (usnews7.com)"
#: Licences allowing commercial use (and derivatives — the chain
#: resizes to 1280 px). NC and ND are excluded.
COMMERCIAL_LICENSES = "by,by-sa,cc0,pdm"
#: Minimum seconds between Openverse searches (anonymous limit
#: 20/min; 3 s keeps a comfortable margin and serialises the
#: parallel rewrite workers behind one clock).
PACE_SECONDS = 3.0

_lock = threading.Lock()
_last_called: list[float] = [0.0]


@dataclass
class OpenversePhoto:
    image_url: str
    width: int = 0
    height: int = 0
    licence: str = ""
    #: Photographer attribution ("… by <creator> is licensed under
    #: CC BY-SA 2.0 …"); never a news-source name.
    credit: str | None = None
    foreign_landing_url: str | None = None
    #: The photo's own title from the API (#56 IMG-ALT): the
    #: source record's description of the photo, used as the
    #: descriptive alt text. Never the article headline.
    title: str = ""


def photo_cache_key(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]


def _pace() -> None:
    """Wait until PACE_SECONDS have passed since the last search."""
    with _lock:
        wait = PACE_SECONDS - (time.monotonic() - _last_called[0])
        if wait > 0:
            time.sleep(wait)
        _last_called[0] = time.monotonic()


def search_openverse(query: str, *, limit: int = 5,
                     min_width: int = 0) -> list[OpenversePhoto]:
    """First openly licensed, commercial-use photos for ``query``.

    Large images only (``size=large``); results are returned in
    API order (relevance) with the width filter applied where the
    API reports one. Returns [] on any failure — the caller falls
    back to the feed image. Never raises.
    """
    query = (query or "").strip()
    if not query:
        return []
    params = {
        "q": query,
        "license": COMMERCIAL_LICENSES,
        "size": "large",
        "page_size": str(max(1, min(limit, 10))),
        "filter_dead": "false",
    }
    url = API_URL + "?" + urllib.parse.urlencode(params)
    try:
        _pace()
        req = urllib.request.Request(
            url, headers={"User-Agent": USER_AGENT}, method="GET")
        with urllib.request.urlopen(req, timeout=30) as resp:
            if resp.status != 200:
                return []
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:
        return []
    photos: list[OpenversePhoto] = []
    for row in payload.get("results", []) or []:
        image_url = row.get("url") or ""
        if not image_url:
            continue
        if row.get("mature"):
            continue
        width = int(row.get("width") or 0)
        if min_width and width and width < min_width:
            continue
        photos.append(OpenversePhoto(
            image_url=image_url,
            width=width,
            height=int(row.get("height") or 0),
            licence=str(row.get("license") or ""),
            credit=(row.get("attribution") or None),
            foreign_landing_url=row.get("foreign_landing_url"),
            title=str(row.get("title") or ""),
        ))
    return photos


def find_real_photo(keywords: list[str], title: str = "",
                   min_width: int = 0) -> OpenversePhoto | None:
    """Best real photo for an article: first usable result for its
    title keywords (falling back to the title itself). Returns None
    when nothing usable is found — the caller then falls back to
    the feed image, never to an AI illustration."""
    queries: list[str] = []
    keys = [k for k in (keywords or []) if k and k.strip()]
    if keys:
        queries.append(" ".join(keys[:4]))
    if title and title.strip():
        queries.append(title.strip())
    for query in queries:
        for photo in search_openverse(query, min_width=min_width):
            return photo
    return None


def download_photo(photo: OpenversePhoto,
                   timeout_s: float = 30.0) -> bytes | None:
    """Download the photo bytes. Returns None on any failure."""
    if not photo.image_url:
        return None
    req = urllib.request.Request(
        photo.image_url, headers={"User-Agent": USER_AGENT}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data = resp.read()
        if len(data) > 20_000 and resp.status == 200:
            return data
    except Exception:
        return None
    return None
