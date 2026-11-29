"""Image discovery (Phase 6, spec section 13).

A thin wrapper around the salvaged worker's image discovery — the
candidate enumeration (:func:`image_candidates`) and the true-pixel
measurement (:func:`measure_image`) are imported from
:mod:`backend.app.services.extraction`, which re-exports them from
the salvaged :mod:`backend.worker.extractor`. Nothing is copied here
and no new discovery logic is added: the wrapper only measures the
worker's candidates and ranks the measurable ones largest-first.

The ranking here is purely by measured size. *Relevance* — preferring
the publisher's declared article photo over a larger decorative body
image — is :mod:`backend.app.services.image_picker`'s job, not this
module's: discovery reports what exists, the picker decides what the
article's photo is.
"""

from __future__ import annotations

from backend.app.services.extraction import image_candidates, measure_image

# The salvaged worker tries at most 8 candidates when picking; the
# same bound is the default here so discovery and picking measure the
# same set unless the caller asks for more.
DEFAULT_MAX_TRIES = 8


def discover_images(html, base_url, feed_image=None, max_tries=DEFAULT_MAX_TRIES,
                    measure=None):
    """Return the measurable image candidates, largest-first.

    ``html`` is the article page markup, ``base_url`` its (final) URL,
    ``feed_image`` the feed's media:content image URL (used as the
    last-resort candidate, exactly as the salvaged worker does).

    Each returned entry is ``{"kind", "url", "width", "height"}`` with
    width/height the TRUE pixels measured by Pillow after download —
    claimed dimensions are never trusted. Candidates that fail to
    download, are not real images, or are SVG are omitted (they have
    no measured dimensions to rank by). ``measure`` is an injectable
    ``(url) -> (width, height, error)`` callable for tests; it
    defaults to the salvaged worker's :func:`measure_image`.
    """
    measure = measure or measure_image
    found = []
    for kind, url in image_candidates(html, base_url, feed_image)[:max_tries]:
        width, height, _error = measure(url)
        if width and height:
            found.append({"kind": kind, "url": url,
                          "width": width, "height": height})
    found.sort(key=lambda entry: entry["width"], reverse=True)
    return found
