"""Image processing (Phase 6, spec section 13).

Pillow processing of already-validated image bytes (see
:mod:`backend.app.services.image_validator` — validate first, process
second). :func:`process_image` produces two JPEG derivatives:

* **standard** — at most ``max_width`` px wide (default 1200, from
  config ``max_image_width_px``), aspect ratio preserved, JPEG
  quality 80 (config ``image_jpeg_quality``). Never upscaled: an
  image narrower than the cap keeps its own width.
* **thumbnail** — at most ``thumb_width`` px wide (default 400),
  JPEG quality 75, also never upscaled.

Processing is resize / EXIF-transpose / quality only:

* EXIF orientation is applied (:func:`PIL.ImageOps.exif_transpose`)
  so a phone photo displays the right way up, and the orientation tag
  is then gone — the output carries no EXIF at all.
* All other metadata is stripped: derivatives are saved with no EXIF,
  no ICC profile, no comments. (Pillow's JPEG encoder writes no
  metadata unless it is passed explicitly; nothing is passed.)
* No copyright notice or watermark is ever added, and none present
  in the file is ever removed — the pixel content is resized, not
  edited. Transparency (PNG/GIF alpha) is composited onto white,
  which is a format conversion, not a content edit.

Deduplication is by SHA-256 of the ORIGINAL bytes: the same image
fetched from two URLs has the same ``original_sha256`` and therefore
stores once (see :mod:`backend.app.services.image_store`). The
derivatives themselves are keyed by that hash, not by URL.

``process_image`` raises :class:`ValueError` on bytes Pillow cannot
open — callers that need a soft failure should validate first.
"""

from __future__ import annotations

import hashlib
import io

from PIL import Image, ImageOps

from backend.app.config import Settings, load_settings

DEFAULT_THUMB_WIDTH = 400
DEFAULT_THUMB_QUALITY = 75


def _to_rgb(img: Image.Image) -> Image.Image:
    """Convert to RGB for JPEG output, compositing transparency on white."""
    if img.mode == "RGB":
        return img
    if img.mode in ("RGBA", "LA", "PA"):
        background = Image.new("RGB", img.size, (255, 255, 255))
        alpha = img.convert("RGBA").split()[-1]
        background.paste(img.convert("RGBA"), mask=alpha)
        return background
    if img.mode == "P":
        # Palette images may carry transparency; go through RGBA so
        # the alpha path above handles it.
        return _to_rgb(img.convert("RGBA"))
    return img.convert("RGB")


def _resize(img: Image.Image, max_width: int) -> Image.Image:
    """Resize to at most ``max_width`` wide, preserving aspect ratio.
    Never upscales: a smaller image is returned unchanged."""
    if img.size[0] <= max_width:
        return img
    ratio = max_width / img.size[0]
    new_size = (max_width, max(1, round(img.size[1] * ratio)))
    return img.resize(new_size, Image.LANCZOS)


def _encode_jpeg(img: Image.Image, quality: int) -> tuple[bytes, int, int]:
    """Encode ``img`` as JPEG (no metadata) and return (bytes, w, h)."""
    buffer = io.BytesIO()
    img.save(buffer, format="JPEG", quality=quality, optimize=True)
    return buffer.getvalue(), img.size[0], img.size[1]


def process_image(raw_bytes, settings: Settings | None = None,
                  max_width: int | None = None,
                  thumb_width: int = DEFAULT_THUMB_WIDTH,
                  jpeg_quality: int | None = None,
                  thumb_quality: int = DEFAULT_THUMB_QUALITY) -> dict:
    """Process validated image bytes into standard + thumbnail JPEGs.

    Returns::

        {"original_sha256": str, "original_size_bytes": int,
         "original_width": int, "original_height": int,
         "original_format": str,   # lower-case Pillow format
         "standard":  {"bytes", "width", "height", "format": "jpeg",
                       "size_bytes": int},
         "thumbnail": {"bytes", "width", "height", "format": "jpeg",
                       "size_bytes": int}}

    Raises :class:`ValueError` when the bytes are not a readable image.
    """
    settings = settings or load_settings()
    max_width = max_width if max_width is not None else settings.max_image_width_px
    jpeg_quality = (jpeg_quality if jpeg_quality is not None
                    else settings.image_jpeg_quality)
    raw = bytes(raw_bytes)
    try:
        with Image.open(io.BytesIO(raw)) as opened:
            # Apply EXIF orientation first (a rotated phone photo
            # reports its stored dimensions until transposed), then
            # work on a detached RGB copy — the context manager closes
            # the original on exit.
            transposed = ImageOps.exif_transpose(opened)
            image = _to_rgb(transposed.copy())
            original_format = (opened.format or "").lower()
    except Exception as exc:  # noqa: BLE001 - invalid bytes -> ValueError
        raise ValueError(
            f"process_image: cannot open image bytes "
            f"({type(exc).__name__}: {exc})") from exc
    if not original_format:
        raise ValueError("process_image: image has no detectable format")

    standard_img = _resize(image, max_width)
    standard_bytes, std_w, std_h = _encode_jpeg(standard_img, jpeg_quality)
    thumb_img = _resize(image, thumb_width)
    thumb_bytes, th_w, th_h = _encode_jpeg(thumb_img, thumb_quality)

    return {
        "original_sha256": hashlib.sha256(raw).hexdigest(),
        "original_size_bytes": len(raw),
        "original_width": image.size[0],
        "original_height": image.size[1],
        "original_format": original_format,
        "standard": {"bytes": standard_bytes, "width": std_w,
                     "height": std_h, "format": "jpeg",
                     "size_bytes": len(standard_bytes)},
        "thumbnail": {"bytes": thumb_bytes, "width": th_w,
                      "height": th_h, "format": "jpeg",
                      "size_bytes": len(thumb_bytes)},
    }
