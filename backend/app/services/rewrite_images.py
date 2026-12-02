"""Rewrite image chain (owner rules, 2026-11-30; revised 2026-12-01).

Per article, in order:

1. **Openly licensed real photo** — Wikimedia Commons, public
   domain first, then CC allowing commercial use — but ONLY when
   the photo is from the SAME event/period as the article (date in
   the event window + caption mentioning the event's key terms).
   A generic or years-old photo of the same person does NOT count.
2. **Openverse real photo** — openly licensed photos (Flickr CC,
   Wikimedia and more) allowing commercial use, topical to the
   article's keywords. Real photographs only.
3. **Feed image fallback** — the publisher's feed image,
   downloaded and stored locally at the best resolution the
   source URL allows (BBC 1024 px, CNN 1200 px, Guardian 700 px
   — its signed URL cannot be enlarged — Al Jazeera 1920 px),
   without any credit naming the source. If the download fails,
   the item stays image-pending and retries next cycle; it never
   ships as a hotlink. Phase 26 (owner order 2026-12-01): no
   hotlink ships, ever. The 67 live Mode R images that were
   hotlinked from publisher CDNs returned 200 from the VM but
   were slow/failing on the owner's phone in Pakistan, so most
   article images showed broken — re-hosting them on our own
   server is the fix. Re-hosting a Mode R feed fallback is an
   explicit, documented exception to image_store's
   "measure-only for commercial publishers" gate, by owner
   order; the gate itself is unchanged for everything else.

NO AI-generated illustrations: the Pollinations AI leg was
REMOVED on 2026-12-01 (owner order — the AI illustrations read
as "childish" and the owner wants real photos). Getty Images is
NOT used either: Getty photos are paid and copyrighted, and using
them without a licence is infringement — the owner asked for
Getty by name and was told it cannot be used; Commons +
Openverse are the free replacement.

Images are stored at native resolution under ``storage/images/``
(``rewrite-<hash>.jpg``), never displayed wider than native, and
measured with Pillow before they ship (minimum width from
``settings.rewrite_min_width_px``).
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from backend.app.services import commons_images, openverse_images
from backend.app.services.rewrite import person_topic_names, title_keywords

IMAGE_WIDTH = 1280
IMAGE_HEIGHT = 720

_TAG_RE = re.compile(r"<[^>]*>")
_WS_RE = re.compile(r"\s+")


@dataclass
class RewriteImage:
    kind: str  # "commons" | "openverse" | "feed"
    # Stored file (commons / openverse / feed): repo-relative
    # path, e.g. "storage/images/rewrite-<hash>.jpg". A feed
    # image is stored too (Phase 26: no hotlink ships, ever);
    # None only when no image could be stored.
    local_path: str | None = None
    # Remote URL — the feed image's source URL, for reference
    # only; never shipped as the image (Phase 26: no hotlinks).
    url: str | None = None
    # Where a stored image came from: the Commons/Openverse file
    # URL. The image rescue step stores this as the Image row's
    # URL (unique).
    source_url: str | None = None
    width: int = 0
    height: int = 0
    # Minimal photo credit (Commons author/licence, or the
    # Openverse photographer attribution). Never a news source.
    credit: str | None = None
    # Descriptive alt text (#56 IMG-ALT): one sentence describing
    # the PHOTO, from the photo's own source record (Commons
    # description / Openverse title) — never the headline, never
    # invented. None when the source record describes nothing
    # (feed images): the caller stores nothing rather than a
    # guessed description.
    alt_text: str | None = None
    error: str = ""


def _plain(text: str | None) -> str:
    if not text:
        return ""
    return _WS_RE.sub(" ", _TAG_RE.sub(" ", text)).strip()


#: Maximum alt-text length (#56: one sentence, not a paragraph).
ALT_MAX_CHARS = 160


def photo_alt_text(description: str | None) -> str | None:
    """Descriptive alt text from a photo's own source record
    (#56 IMG-ALT): the first sentence of the record's
    description/title, plain text, at most 160 chars. Returns
    None when the record says nothing usable — the caller then
    stores no alt text rather than guessing what the photo
    shows. The headline is never used here: alt text describes
    the photo, not the story."""
    text = _plain(description)
    if not text:
        return None
    # First sentence only (a Commons description can run long).
    match = re.search(r"[.!?](?=\s|$)", text)
    first = text[:match.end()] if match else text
    first = first.strip()
    if not first:
        return None
    if len(first) > ALT_MAX_CHARS:
        cut = first[:ALT_MAX_CHARS].rsplit(" ", 1)[0].strip()
        first = (cut + "…") if cut else first[:ALT_MAX_CHARS]
    return first or None


def keyword_filename_slug(title: str) -> str:
    """Keyword slug for a new image filename (#56 IMG-ALT):
    the first two title key terms, slugified
    (``"warren-buffett"``). "" when the title yields no key
    term — the caller then keeps the bare hash stem."""
    words = [w for w in title_keywords(title) if w][:2]
    slug = "-".join(words)
    slug = re.sub(r"[^a-z0-9]+", "-", slug.lower()).strip("-")
    return slug[:40].strip("-")


def _measure_and_store(data: bytes, images_dir: Path, stem: str,
                       min_width: int, jpeg_quality: int = 85) -> RewriteImage | None:
    """Validate image bytes with Pillow and store as JPEG. Resizes
    down to at most 1280 px wide (never upscales); refuses anything
    narrower than ``min_width``. Returns None when unusable."""
    from PIL import Image
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except Exception:
        return None
    if image.mode not in ("RGB", "L"):
        image = image.convert("RGB")
    elif image.mode == "L":
        image = image.convert("RGB")
    if image.width > 1280:
        ratio = 1280 / image.width
        image = image.resize((1280, int(image.height * ratio)),
                             Image.LANCZOS)
    if image.width < min_width:
        return None
    images_dir.mkdir(parents=True, exist_ok=True)
    rel_path = f"storage/images/{stem}.jpg"
    dest = images_dir / f"{stem}.jpg"
    image.save(dest, "JPEG", quality=jpeg_quality)
    return RewriteImage(kind="", local_path=rel_path,
                        width=image.width, height=image.height)


#: Feed-fallback width floor (Phase 26). Guardian's signed images
#: are 700x560 and cannot be enlarged (any param change 401s), so
#: the feed floor is 700, not the 1000 px ``rewrite_min_width_px``.
FEED_MIN_WIDTH_PX = 700

_FEED_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0 Safari/537.36")


def _upgrade_feed_url(url: str) -> str:
    """Best resolution the source URL allows. BBC ichef
    ``/standard/<n>/`` -> ``/standard/1024/``; CNN ``q=w_<n>`` ->
    ``q=w_1200``. Guardian is signed (any param change 401s) and
    Al Jazeera is already large: unchanged."""
    if "ichef.bbci.co.uk" in url:
        return re.sub(r"/standard/\d+/", "/standard/1024/", url)
    if "media.cnn.com" in url:
        return re.sub(r"([?&]q=w_)\d+", r"\g<1>1200", url)
    return url


def _download_feed_image(url: str, timeout: float = 20.0) -> bytes | None:
    """Download one image URL with a browser UA. None on any
    failure (HTTP error, timeout, bad bytes)."""
    import urllib.request
    request = urllib.request.Request(url, headers={"User-Agent": _FEED_UA})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            return resp.read()
    except Exception:
        return None


def _write_thumb(images_dir: Path, stem: str) -> None:
    """Write the ``<stem>-thumb.jpg`` sibling (max 400 px wide,
    JPEG q75), same convention as image_store. Best effort: a
    missing thumb just means no srcset variant."""
    from PIL import Image
    src = images_dir / f"{stem}.jpg"
    dest = images_dir / f"{stem}-thumb.jpg"
    try:
        image = Image.open(src)
        image.load()
        if image.width > 400:
            ratio = 400 / image.width
            image = image.resize((400, int(image.height * ratio)),
                                 Image.LANCZOS)
        image.save(dest, "JPEG", quality=75)
    except Exception:
        pass


def store_feed_image(feed_image_url: str, images_dir: Path,
                     min_width: int = FEED_MIN_WIDTH_PX,
                     download=None, keyword_slug: str | None = None,
                     ) -> RewriteImage | None:
    """Download a publisher feed image and store it locally
    (Phase 26, owner order 2026-12-01: no hotlink ships, ever).

    Tries the upgraded URL first (best resolution the source
    allows), then the original. Validates with Pillow and stores
    at native resolution (never upscales) via
    :func:`_measure_and_store`, plus a ``-thumb`` sibling.
    Returns the stored RewriteImage (kind "feed", local_path set)
    or None when the image cannot be downloaded or is too narrow.
    ``download`` is a test seam (defaults to the real download).
    ``keyword_slug`` (#56) is prepended to the filename
    (``rewrite-feed-<keyword>-<hash>.jpg``); None keeps the
    legacy bare-hash stem.

    Re-hosting a Mode R feed fallback is an explicit, documented
    exception to image_store's "measure-only for commercial
    publishers" gate, by owner order — the gate itself is
    unchanged for everything else.
    """
    import hashlib
    download = download or _download_feed_image
    stem = ("rewrite-feed-"
            + (keyword_slug + "-" if keyword_slug else "")
            + hashlib.sha256(
                feed_image_url.encode("utf-8")).hexdigest()[:16])
    upgraded = _upgrade_feed_url(feed_image_url)
    candidates = ([upgraded] if upgraded == feed_image_url
                  else [upgraded, feed_image_url])
    for url in candidates:
        data = download(url)
        if not data:
            continue
        stored = _measure_and_store(data, images_dir, stem, min_width)
        if stored is None:
            continue
        stored.kind = "feed"
        stored.source_url = feed_image_url
        _write_thumb(images_dir, stem)
        return stored
    return None


def fetch_rewrite_image(*, title: str, source_text: str = "",
                        published_at: datetime | None,
                        feed_image_url: str | None,
                        images_dir: Path, min_width: int,
                        search_commons=None,
                        search_openverse=None,
                        download_feed=None) -> RewriteImage:
    """Run the image chain for one article. ``search_commons`` /
    ``search_openverse`` are test seams (defaults: the real Commons
    event lookup and the real Openverse lookup); ``download_feed``
    is the test seam for the feed-image download (defaults to the
    real download)."""
    keywords = title_keywords(title)
    names = person_topic_names(title, source_text)
    # #56 IMG-ALT: keyword slug for new image filenames.
    filename_kw = keyword_filename_slug(title)

    # (1) Openly licensed real photo — same event/period only.
    commons_search = search_commons or commons_images.find_event_photo
    try:
        photo = commons_search(names, keywords, published_at)
    except Exception:
        photo = None
    if photo is not None:
        download = commons_images.download_photo
        data = download(photo)
        if data:
            stem = ("rewrite-"
                    + (filename_kw + "-" if filename_kw else "")
                    + commons_images.photo_cache_key(photo.image_url))
            stored = _measure_and_store(data, images_dir, stem, min_width)
            if stored is not None:
                stored.kind = "commons"
                stored.credit = photo.credit
                stored.source_url = photo.image_url
                stored.alt_text = photo_alt_text(
                    getattr(photo, "description", None))
                # Phase 26b: the lists pick the 400w thumb variant,
                # so a stored photo without a thumb ships no srcset
                # variant at all.
                _write_thumb(images_dir, stem)
                return stored

    # (2) Openverse real photo — commercial-use licence, topical.
    openverse_search = (search_openverse
                        or openverse_images.find_real_photo)
    try:
        ov_photo = openverse_search(keywords, title, min_width)
    except Exception:
        ov_photo = None
    if ov_photo is not None:
        data = openverse_images.download_photo(ov_photo)
        if data:
            stem = ("rewrite-"
                    + (filename_kw + "-" if filename_kw else "")
                    + openverse_images.photo_cache_key(ov_photo.image_url))
            stored = _measure_and_store(data, images_dir, stem, min_width)
            if stored is not None:
                stored.kind = "openverse"
                stored.credit = ov_photo.credit
                stored.source_url = ov_photo.image_url
                stored.alt_text = photo_alt_text(
                    getattr(ov_photo, "title", None))
                # Phase 26b: the lists pick the 400w thumb variant,
                # so a stored photo without a thumb ships no srcset
                # variant at all.
                _write_thumb(images_dir, stem)
                return stored

    # (3) Feed image fallback — downloaded and stored locally
    # (Phase 26, owner order 2026-12-01: no hotlink ships, ever).
    # If the download fails, the job parks image_pending and
    # retries next cycle; it never publishes with a hotlink.
    # A feed image carries no source description, so alt_text
    # stays None (never guessed) and credit stays None (no
    # photographer record exists for it — #25).
    if feed_image_url:
        stored = store_feed_image(feed_image_url, images_dir,
                                  download=download_feed,
                                  keyword_slug=filename_kw or None)
        if stored is not None:
            return stored
        return RewriteImage(kind="", error="feed image download failed")

    return RewriteImage(kind="", error="no image available")
