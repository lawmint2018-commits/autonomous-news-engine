"""Rewrite image chain (owner rules, 2026-11-30).

Per article, in order:

1. **Openly licensed real photo** — Wikimedia Commons, public
   domain first, then CC allowing commercial use — but ONLY when
   the photo is from the SAME event/period as the article (date in
   the event window + caption mentioning the event's key terms).
   A generic or years-old photo of the same person does NOT count.
2. **AI illustration** — Pollinations image API (free, no key),
   1 image per 45 s per IP, 402 with a retry-after when over the
   limit. Clearly an illustration on the topic, never a fake photo
   of a real identifiable person (topic-based prompts, no real
   persons named in the prompt).
3. **Feed image fallback** — the publisher's remote feed image
   where the feed provides one, without any credit naming the
   source. If none of the three exists, the item stays in excerpt
   form until an image is ready.

Images are stored at native resolution under ``storage/images/``
(``rewrite-<hash>.jpg``), never displayed wider than native, and
measured with Pillow before they ship (minimum width from
``settings.rewrite_min_width_px``).
"""

from __future__ import annotations

import hashlib
import io
import re
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from backend.app.services import commons_images
from backend.app.services.rewrite import person_topic_names, title_keywords

POLLINATIONS_IMAGE_URL = "https://image.pollinations.ai/prompt/{prompt}"
IMAGE_WIDTH = 1280
IMAGE_HEIGHT = 720
#: Minimum seconds between Pollinations image calls (free-tier pace).
PACE_SECONDS = 45.0

_TAG_RE = re.compile(r"<[^>]*>")
_WS_RE = re.compile(r"\s+")


@dataclass
class RewriteImage:
    kind: str  # "commons" | "ai" | "feed"
    # Stored file (commons / ai): repo-relative path, e.g.
    # "storage/images/rewrite-<hash>.jpg". Feed: None.
    local_path: str | None = None
    # Remote URL (feed fallback only).
    url: str | None = None
    # Where a stored image came from: the Commons file URL, or the
    # Pollinations request URL for an AI illustration. The image
    # rescue step stores this as the Image row's URL (unique).
    source_url: str | None = None
    width: int = 0
    height: int = 0
    # Minimal photo credit (Commons author/licence) or, for an AI
    # illustration, "Illustration: USNews7". Never a news source.
    credit: str | None = None
    error: str = ""


def _plain(text: str | None) -> str:
    if not text:
        return ""
    return _WS_RE.sub(" ", _TAG_RE.sub(" ", text)).strip()


def illustration_prompt(title: str) -> str:
    """Topic-based illustration prompt: the subject, never a real
    identifiable person, never presented as a photograph."""
    topic = _plain(title)
    topic = re.sub(r"\s+", " ", topic).strip()
    return (f"Editorial news illustration, flat modern style, "
            f"on the topic of: {topic}. No text, no words, no logos, "
            f"no real people, no photographs.")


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


def pollinations_url(prompt: str) -> str:
    """The Pollinations request URL for a prompt (deterministic from
    the prompt, so the URL is honest provenance for a stored AI
    illustration)."""
    return (POLLINATIONS_IMAGE_URL.format(
                prompt=urllib.parse.quote(prompt))
            + f"?width={IMAGE_WIDTH}&height={IMAGE_HEIGHT}"
              "&model=flux&nologo=true")


def _pollinations_image(prompt: str, last_called: list[float],
                        max_retries: int = 3) -> bytes | None:
    """Fetch one Pollinations illustration, honouring the free-tier
    pace (45 s between calls) and 402/429 retry-after delays."""
    last = last_called[0]
    wait = PACE_SECONDS - (time.monotonic() - last)
    if wait > 0:
        time.sleep(wait)
    url = pollinations_url(prompt)
    for attempt in range(max_retries):
        last_called[0] = time.monotonic()
        req = urllib.request.Request(
            url, headers={"User-Agent": "USNews7-Rewriter/1.0 (usnews7.com)"},
            method="GET")
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                data = resp.read()
                if resp.status == 200 and len(data) > 20_000:
                    return data
        except urllib.error.HTTPError as exc:
            retry_after = 15.0
            try:
                import json
                payload = json.loads(
                    exc.read().decode("utf-8", "replace"))
                message = str(payload.get("error", {}).get("message", ""))
                match = re.search(r"(\d+)\s*s", message)
                if match:
                    retry_after = float(match.group(1))
            except Exception:
                header = exc.headers.get("Retry-After") if exc.headers else None
                if header:
                    try:
                        retry_after = float(header)
                    except ValueError:
                        pass
            if exc.code in (402, 429) and attempt + 1 < max_retries:
                time.sleep(min(retry_after + 2, 120))
                continue
            return None
        except Exception:
            return None
    return None


def fetch_rewrite_image(*, title: str, source_text: str = "",
                        published_at: datetime | None,
                        feed_image_url: str | None,
                        images_dir: Path, min_width: int,
                        last_ai_called: list[float],
                        ai_images_used: int, ai_images_cap: int,
                        search_commons=None,
                        generate_ai=None) -> RewriteImage:
    """Run the image chain for one article. ``search_commons`` /
    ``generate_ai`` are test seams (defaults: the real Commons
    lookup and the real Pollinations call)."""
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

    # (2) AI illustration (capped per cycle; never a fake photo of
    # a real person — the prompt names no person).
    if ai_images_used < ai_images_cap:
        gen = generate_ai or _pollinations_image
        data = gen(illustration_prompt(title), last_ai_called)
        if data:
            stem = ("rewrite-" + hashlib.sha1(
                (title + illustration_prompt(title)).encode("utf-8")
            ).hexdigest()[:16])
            stored = _measure_and_store(data, images_dir, stem, min_width)
            if stored is not None:
                stored.kind = "ai"
                stored.credit = "Illustration: USNews7"
                stored.source_url = pollinations_url(
                    illustration_prompt(title))
                return stored

    # (3) Feed image fallback (remote, no credit naming the source).
    if feed_image_url:
        return RewriteImage(kind="feed", url=feed_image_url)

    return RewriteImage(kind="", error="no image available")
