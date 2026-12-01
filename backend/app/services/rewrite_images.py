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
3. **Feed image fallback** — the publisher's remote feed image
   where the feed provides one, without any credit naming the
   source. If none of the three exists, the item stays in excerpt
   form until an image is ready.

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
    # Stored file (commons / openverse): repo-relative path, e.g.
    # "storage/images/rewrite-<hash>.jpg". Feed: None.
    local_path: str | None = None
    # Remote URL (feed fallback only).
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
    error: str = ""


def _plain(text: str | None) -> str:
    if not text:
        return ""
    return _WS_RE.sub(" ", _TAG_RE.sub(" ", text)).strip()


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


def fetch_rewrite_image(*, title: str, source_text: str = "",
                        published_at: datetime | None,
                        feed_image_url: str | None,
                        images_dir: Path, min_width: int,
                        search_commons=None,
                        search_openverse=None) -> RewriteImage:
    """Run the image chain for one article. ``search_commons`` /
    ``search_openverse`` are test seams (defaults: the real Commons
    event lookup and the real Openverse lookup)."""
    keywords = title_keywords(title)
    names = person_topic_names(title, source_text)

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
            stem = "rewrite-" + commons_images.photo_cache_key(photo.image_url)
            stored = _measure_and_store(data, images_dir, stem, min_width)
            if stored is not None:
                stored.kind = "commons"
                stored.credit = photo.credit
                stored.source_url = photo.image_url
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
                    + openverse_images.photo_cache_key(ov_photo.image_url))
            stored = _measure_and_store(data, images_dir, stem, min_width)
            if stored is not None:
                stored.kind = "openverse"
                stored.credit = ov_photo.credit
                stored.source_url = ov_photo.image_url
                return stored

    # (3) Feed image fallback (remote, no credit naming the source).
    if feed_image_url:
        return RewriteImage(kind="feed", url=feed_image_url)

    return RewriteImage(kind="", error="no image available")
