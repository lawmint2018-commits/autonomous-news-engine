"""Image validation (Phase 6, spec section 13).

``validate_image(url, session_bytes=None)`` fetches an image (or
accepts already-downloaded bytes) and checks, in order:

1. The URL is a valid http(s) URL with a hostname.
2. The fetch follows redirects (max 5) with the SSRF guard re-checked
   on every hop — this reuses the Phase 3 fetcher
   (:func:`backend.app.services.feed_fetcher.fetch_feed`, whose
   redirect loop calls :func:`check_url_safe` per hop). No SSRF logic
   is reimplemented here; a refused URL is never fetched.
3. HTTP 200.
4. The Content-Type is a real image type (jpeg / png / webp / gif).
   SVG (``image/svg+xml``) and ``text/html`` masquerading as an image
   are rejected.
5. The magic bytes match the claimed type (JPEG ``FF D8``, PNG
   ``89 50 4E 47``, WebP ``RIFF....WEBP``, GIF ``GIF8``).
6. Pillow opens the bytes and ``verify()`` passes (corrupt images
   are rejected).
7. Dimensions are measured with Pillow — claimed dimensions are
   never trusted.
8. The file size is within limits (originals over 8 MB are rejected).

Returns ``{"ok", "width", "height", "format", "bytes", "sha256",
"error"}`` where ``bytes`` is the original byte count, ``format`` is
the lower-case Pillow format (``"jpeg"`` / ``"png"`` / ``"webp"`` /
``"gif"``), and ``sha256`` is the hex digest of the original bytes.
On failure ``ok`` is False, ``width``/``height`` are None, and
``error`` names the first check that failed.

Unit tests pass ``session_bytes`` (no network) or inject a fake
``fetcher`` object with a ``fetch(url)`` method returning a
``FetchResult``-like object; the only live-network use is the Phase 6
live check, against the same real public URLs Phase 5 used.
"""

from __future__ import annotations

import hashlib
import io
from urllib.parse import urlparse

from PIL import Image

from backend.app.config import Settings, load_settings

#: Maximum original file size accepted (8 MiB).
MAX_IMAGE_BYTES = 8 * 1024 * 1024

#: Content-Type (without parameters) -> Pillow format for the types we
#: accept. Anything else — SVG, HTML, BMP, TIFF, AVIF, ... — is
#: rejected, even when the bytes look like an image.
ALLOWED_CONTENT_TYPES = {
    "image/jpeg": "jpeg",
    "image/jpg": "jpeg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
}


def _magic_format(raw: bytes) -> str | None:
    """Image format from magic bytes, or None when unrecognised."""
    if len(raw) >= 3 and raw[0:2] == b"\xff\xd8":
        return "jpeg"
    if len(raw) >= 8 and raw[0:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if len(raw) >= 12 and raw[0:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "webp"
    if len(raw) >= 6 and raw[0:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    return None


def _fail(error: str, raw: bytes | None = None) -> dict:
    return {"ok": False, "width": None, "height": None, "format": None,
            "bytes": len(raw) if raw else 0,
            "sha256": hashlib.sha256(raw).hexdigest() if raw else None,
            "error": error}


def validate_image(url, session_bytes=None, settings: Settings | None = None,
                   fetcher=None, max_bytes: int = MAX_IMAGE_BYTES) -> dict:
    """Validate one image URL. See the module docstring for the checks
    and the return shape."""
    settings = settings or load_settings()

    # 1. URL valid + http(s) with a hostname.
    if not isinstance(url, str) or not url.strip():
        return _fail("invalid_url: empty URL")
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() not in ("http", "https"):
        return _fail(f"invalid_url: scheme {parsed.scheme!r} is not http/https")
    if not parsed.hostname:
        return _fail("invalid_url: URL has no hostname")

    # 2-3. Fetch (Phase 3 fetcher: redirects max 5, SSRF re-checked
    # per hop) or take the supplied bytes; require HTTP 200.
    content_type = None
    if session_bytes is not None:
        raw = bytes(session_bytes)
    else:
        if fetcher is not None:
            result = fetcher.fetch(url)
        else:
            # Local import: avoids a hard import cycle at module load
            # and keeps this module importable without httpx in tests
            # that always pass session_bytes / a fake fetcher.
            from backend.app.services.feed_fetcher import fetch_feed
            result = fetch_feed(url, settings=settings)
        if getattr(result, "error", None):
            return _fail(f"fetch_failed: {result.error}")
        if getattr(result, "http_status", None) != 200:
            return _fail(f"http_{result.http_status}")
        content_type = getattr(result, "content_type", None)
        raw = bytes(getattr(result, "content", b"") or b"")
        if not raw:
            return _fail("empty_response: HTTP 200 with no body", raw)

    # 8 (early, before parsing). An oversize original is rejected
    # without spending time decoding it; the outcome is the same as
    # checking after Pillow, only cheaper.
    if len(raw) > max_bytes:
        return _fail(
            f"oversize: {len(raw)} bytes exceeds the {max_bytes} byte limit",
            raw)

    # 4. Content-Type must be a real image type, when the server sent
    # one. (A missing Content-Type is not fatal on its own — the magic
    # check below still has to pass.)
    claimed_format = None
    if content_type:
        claimed_format = ALLOWED_CONTENT_TYPES.get(
            content_type.split(";")[0].strip().lower())
        if claimed_format is None:
            return _fail(
                f"unsupported_content_type: {content_type!r} is not a "
                f"supported image type", raw)

    # 5. Magic bytes must be a recognised image format and must match
    # the claimed type.
    magic_format = _magic_format(raw)
    if magic_format is None:
        return _fail("unrecognized_image_data: magic bytes do not match "
                     "any supported image format", raw)
    if claimed_format is not None and magic_format != claimed_format:
        return _fail(
            f"magic_mismatch: Content-Type claims {claimed_format} but "
            f"the bytes are {magic_format}", raw)

    # 6-7. Pillow must open and verify the bytes; dimensions are
    # measured here, never taken from any claim. verify() closes the
    # image, so it is opened a second time to read size/format.
    try:
        with Image.open(io.BytesIO(raw)) as probe:
            probe.verify()
    except Exception as exc:  # noqa: BLE001 - any Pillow failure = corrupt
        return _fail(f"corrupt_image: Pillow cannot verify the bytes "
                     f"({type(exc).__name__}: {exc})", raw)
    try:
        with Image.open(io.BytesIO(raw)) as img:
            width, height = img.size
            pillow_format = (img.format or "").lower()
    except Exception as exc:  # noqa: BLE001
        return _fail(f"corrupt_image: Pillow cannot read the bytes "
                     f"({type(exc).__name__}: {exc})", raw)
    if pillow_format != magic_format:
        return _fail(
            f"format_mismatch: magic bytes say {magic_format} but Pillow "
            f"reads {pillow_format or 'unknown'}", raw)
    if not width or not height:
        return _fail("invalid_dimensions: image has zero width or height", raw)

    return {"ok": True, "width": width, "height": height,
            "format": pillow_format, "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(), "error": None}
