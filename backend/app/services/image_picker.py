"""Article-image picker with the relevance rule (Phase 6, spec 13).

The problem (Phase 5, open point 5): the salvaged worker's
:func:`pick_best_image` takes the single largest MEASURED image on
the page. On the NASA APOD page for 2026-11-29 that picked a
6016x4016 moonrise photograph — a decorative / related image on the
page — over the actual APOD figure (Barnard 68), which is the smaller
image the publisher declared as the article's photo. Largest is not
most relevant.

THE RELEVANCE RULE
------------------
Prefer the article's DECLARED image whenever one exists and meets
the HD bar (width >= ``hd_min_width``, default 1130 px from config):

1. **Declared images first.** A declared image is one the publisher
   itself named as the article's image in the page metadata:
   ``og:image`` / ``og:image:secure_url``, ``twitter:image`` /
   ``twitter:image:src``, or a JSON-LD ``"image"`` value. Among
   declared images that meet the HD bar, take the largest measured.
2. **Generic fallbacks only when no declared image meets the bar.**
   Generic candidates are the page's ``<img src>`` / ``srcset``
   images. Among measured fallbacks take the largest measured
   (regardless of the HD bar — the publisher gate in a later phase
   decides whether a below-HD fallback may publish; the picker's job
   is to report the best available body image, honestly measured).
3. **Feed image only when the page has no measurable image at all.**
   The feed's media:content image is the last resort (the SCMP
   pattern from the salvaged worker: a page with no usable photo
   whose feed carries one).

WHY: a declared image is the publisher's chosen article photo — the
image the article is *about* (or that illustrates it) and the one
its author / editor selected for sharing. Body images may be
decorative (a moonrise banner), related-story thumbnails, author
photos, or gallery extras that happen to be larger. Presenting one
of those as the article's photo would misrepresent the story — the
relevance rule exists so we never present an unrelated image as the
publisher's photo.

Implementation note: candidate enumeration is the salvaged worker's
:func:`image_candidates` (imported, never copied); measurement is its
:func:`measure_image`. When the caller already has measured
dimensions — the extractor passes the ladder's ``image_tried`` list —
no image is downloaded again: ``tried`` is used as the measurement
source. Otherwise each candidate is measured (declared first, then
fallbacks, capped by ``max_measure``).
"""

from __future__ import annotations

from backend.app.services.extraction import image_candidates, measure_image

#: Kinds the salvaged worker assigns to publisher-declared images.
DECLARED_KINDS = ("jsonld-list", "jsonld", "og:image", "twitter:image")

#: Kind of the feed's media:content image in the worker's candidate list.
FEED_KIND = "feed-media"

#: How many candidates are measured at most (declared first, then
#: fallbacks in candidate order). Declared images are few (usually
#: 1-3), so this cap binds on body images only.
DEFAULT_MAX_MEASURE = 12


def _is_declared(kind: str) -> bool:
    return kind in DECLARED_KINDS


def _classify(kind: str) -> str:
    """``"declared"`` / ``"fallback"`` / ``"feed"`` for a worker kind."""
    if kind == FEED_KIND:
        return "feed"
    if _is_declared(kind):
        return "declared"
    return "fallback"


def _largest(entries):
    """Largest measured entry by width, or None. Ties keep first order."""
    best = None
    for entry in entries:
        if entry.get("width") and (best is None or entry["width"] > best["width"]):
            best = entry
    return best


def pick_article_image(html, base_url, feed_image=None, hd_min_width=1130,
                       measure=None, tried=None, max_measure=DEFAULT_MAX_MEASURE):
    """Pick the article's photo under the relevance rule.

    ``html`` is the article page markup, ``base_url`` its (final) URL,
    ``feed_image`` the feed's media:content image URL. ``hd_min_width``
    is the HD bar (default 1130 px). ``measure`` is an injectable
    ``(url) -> (width, height, error)`` callable (defaults to the
    salvaged worker's :func:`measure_image`); ``tried`` is an optional
    already-measured list in the worker's ``image_tried`` shape —
    ``{"kind", "url", "width", "height"}`` for successes and
    ``{"kind", "url", "error"}`` for failures — which is used instead
    of measuring anything (the extractor passes the ladder's tried
    list, so picking costs no extra downloads).

    Returns ``None`` when no candidate measures, else a dict::

        {"url", "width", "height", "kind",
         "source": "declared" | "fallback" | "feed",
         "tried": [ ... full tried list, successes and failures ... ]}

    ``kind`` is the salvaged worker's candidate kind (``"og:image"``,
    ``"img-src"``, ``"feed-media"``, ...); ``source`` is the relevance
    class the pick came from. ``tried`` records every candidate that
    was measured (or supplied), in candidate order, so a caller can
    audit exactly what was considered and what each measured.
    """
    candidates = image_candidates(html, base_url, feed_image) if html else []
    if feed_image and not html:
        # No page markup at all (fetch failed): the only candidate is
        # the feed image itself.
        candidates = [(FEED_KIND, feed_image)]

    tried_list: list[dict] = []
    measured: list[dict] = []
    if tried is not None:
        # Use the supplied measurements verbatim; nothing is fetched.
        # The worker's tried list only covers candidates it measured,
        # so restrict to candidates the worker actually enumerated
        # (by URL) to keep the audit list honest.
        tried_by_url = {}
        for entry in tried:
            url = entry.get("url")
            if url and url not in tried_by_url:
                tried_by_url[url] = entry
        for kind, url in candidates:
            entry = tried_by_url.get(url)
            if entry is None:
                tried_list.append({"kind": kind, "url": url,
                                   "error": "not measured by ladder"})
                continue
            record = {"kind": kind, "url": url}
            if entry.get("width") and entry.get("height"):
                record["width"] = entry["width"]
                record["height"] = entry["height"]
                measured.append(record)
            else:
                record["error"] = entry.get("error") or "measurement failed"
            tried_list.append(record)
    else:
        measure_fn = measure or measure_image
        # Declared candidates first (they decide the pick), then
        # fallbacks, then the feed image — capped at max_measure.
        ordered = sorted(
            enumerate(candidates),
            key=lambda pair: (0 if _is_declared(pair[1][0]) else
                              1 if pair[1][0] != FEED_KIND else 2,
                              pair[0]))
        for _index, (kind, url) in ordered[:max_measure]:
            width, height, error = measure_fn(url)
            if width and height:
                record = {"kind": kind, "url": url,
                          "width": width, "height": height}
                measured.append(record)
            else:
                record = {"kind": kind, "url": url,
                          "error": error or "measurement failed"}
            tried_list.append(record)
        # Keep the tried list in candidate order for auditing.
        order = {url: i for i, (_k, url) in enumerate(candidates)}
        tried_list.sort(key=lambda e: order.get(e["url"], len(order)))

    declared = [e for e in measured if _classify(e["kind"]) == "declared"]
    fallbacks = [e for e in measured if _classify(e["kind"]) == "fallback"]
    feed = [e for e in measured if _classify(e["kind"]) == "feed"]

    declared_hd = [e for e in declared if e["width"] >= hd_min_width]
    pick = _largest(declared_hd)
    source = "declared"
    if pick is None:
        pick = _largest(fallbacks)
        source = "fallback"
    if pick is None:
        pick = _largest(feed)
        source = "feed"
    if pick is None:
        return None
    return {"url": pick["url"], "width": pick["width"],
            "height": pick["height"], "kind": pick["kind"],
            "source": source, "tried": tried_list}
