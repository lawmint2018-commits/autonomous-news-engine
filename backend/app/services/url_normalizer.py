"""The single canonical URL normaliser for the Autonomous News Engine.

Every part of the system that compares, stores or deduplicates URLs
MUST use this module — the feed parser, the discovery service, the
monitor, and any later phase. There is exactly one definition of
"the same URL" in this codebase, and it lives here.

Why one normaliser, and why it must never change silently
----------------------------------------------------------
Dedup depends on the normalised form being stable. Phase 3 proved
this the painful way: the first collection cycle stored BBC articles
whose canonical URLs still carried ``at_medium=RSS&at_campaign=rss``;
adding BBC's ``at_*`` params to the strip list afterwards changed the
canonical form, so the second cycle saw the same 8 stories as new
(different canonical URL + fingerprint) and inserted 8 duplicates.
The stale rows had to be deleted by hand.

**Stability rule (binding):** any future change to the strip list,
the case rules, the port rules or the trailing-slash rule MUST ship
with a migration that rewrites the stored ``canonical_url`` /
``normalized_url`` / ``fingerprint`` values for every affected row
(see migration ``0002_phase4_discovery.sql`` for the pattern, and
``PHASE4-REPORT.md`` §2). Never change this module without that
migration. A normaliser change without a data migration silently
re-discovers articles.

Rules (applied in order)
------------------------
1. Scheme and host are lowercased. A trailing dot on the host is
   dropped (``example.com.`` is ``example.com``).
2. Default ports are stripped (``:80`` on http, ``:443`` on https);
   any other port is kept.
3. Tracking query parameters are stripped (full list below). Every
   other parameter is kept — in particular the parameters that
   materially identify an article (``id``, ``article``, ``story``,
   ``p`` and friends) are never stripped.
4. A trailing ``/`` is stripped from non-root paths (``/news/`` →
   ``/news``). The root path stays ``/``. Nothing else about the path
   is touched: no case folding, no ``%``-decoding, no collapsing of
   inner slashes — those can change what a URL means.
5. The fragment (``#...``) is dropped.
6. Remaining query parameters are sorted by (name, value), so
   ``?b=2&a=1`` and ``?a=1&b=2`` normalise to the same URL.

The function is deterministic and pure: no network, no clock, no
mutable state. The same input always produces the same output.

Tracking parameters stripped
-----------------------------
Exact names (matched case-insensitively):

* ``utm_source, utm_medium, utm_campaign, utm_term, utm_content,
  utm_id`` — Google Analytics campaign tags.
* ``fbclid, fb_action_ids, fb_source, fb_ref`` — Facebook click IDs.
* ``gclid, gclsrc, gbraid, wbraid`` — Google Ads click IDs.
* ``msclkid`` — Microsoft Ads click ID.
* ``mc_cid, mc_eid`` — Mailchimp.
* ``vero_id, vero_conv`` — Vero.
* ``_ga, _gac, _gl`` — Google Analytics cookies / linker params.
* ``yclid`` — Yandex click ID. ``dclid`` — DoubleClick click ID.
* ``igshid`` — Instagram share ID. ``twclid`` — Twitter/X click ID.
* ``srsltid`` — Google Shopping result ID.
* ``ref`` — generic referrer tag (carries no article identity).
* ``__twitter_impression`` — Twitter impression marker.

Prefixes (any parameter whose name starts with one of these):

* ``utm_`` — any current or future UTM tag.
* ``at_`` — Adobe/BBC tracking (``at_medium``, ``at_campaign``,
  ``at_custom1`` … — the Phase 3 BBC case).
* ``ref_`` — ``ref_source``, ``ref_campaign``, …

Anything not listed here is preserved, including the identifying
parameters ``id``, ``article``, ``story``, ``p``.
"""

from __future__ import annotations

from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

# ---------------------------------------------------------------------------
# Strip lists (the stability rule above applies to these constants)
# ---------------------------------------------------------------------------

#: Exact parameter names stripped (compared lower-cased).
STRIPPED_TRACKING_PARAMS = frozenset({
    # Google Analytics campaign tags
    "utm_source", "utm_medium", "utm_campaign", "utm_term",
    "utm_content", "utm_id",
    # Facebook / Meta
    "fbclid", "fb_action_ids", "fb_source", "fb_ref",
    # Google Ads
    "gclid", "gclsrc", "gbraid", "wbraid",
    # Microsoft Ads, Mailchimp, Vero
    "msclkid", "mc_cid", "mc_eid", "vero_id", "vero_conv",
    # Google Analytics cookies / linker
    "_ga", "_gac", "_gl",
    # Other ad-network click IDs
    "yclid", "dclid", "srsltid",
    # Social share / click IDs
    "igshid", "twclid", "__twitter_impression",
    # Generic referrer tag (no article identity)
    "ref",
})

#: Parameter-name prefixes stripped (compared lower-cased).
STRIPPED_TRACKING_PREFIXES = ("utm_", "at_", "ref_")

#: Parameters that materially identify an article. Listed here as
#: documentation: they are preserved precisely because they appear in
#: neither strip list above. Do NOT add any of these to a strip list.
PRESERVED_IDENTIFYING_PARAMS = frozenset({
    "id", "article", "story", "p", "page", "slug", "post", "item",
})

_DEFAULT_PORTS = {"http": 80, "https": 443}


def _is_tracking_param(name: str) -> bool:
    lowered = name.lower()
    if lowered in STRIPPED_TRACKING_PARAMS:
        return True
    return any(lowered.startswith(prefix)
               for prefix in STRIPPED_TRACKING_PREFIXES)


def _rebuild_netloc(parsed) -> str:
    """Lower-cased host, default port stripped, userinfo preserved."""
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        return parsed.netloc.lower()
    # IPv6 literals need brackets in the netloc.
    display_host = f"[{host}]" if ":" in host else host
    userinfo = ""
    if parsed.username:
        userinfo = parsed.username
        if parsed.password:
            userinfo += f":{parsed.password}"
        userinfo += "@"
    port = None
    try:
        port = parsed.port  # raises ValueError on a malformed port
    except ValueError:
        port = None
    if port is not None and _DEFAULT_PORTS.get(parsed.scheme) != port:
        display_host = f"{display_host}:{port}"
    return f"{userinfo}{display_host}"


def normalize_url(url: str) -> tuple[str, str]:
    """Normalise ``url`` for dedup.

    Returns ``(normalized_url, fingerprint_input)``. The fingerprint
    input is the normalised URL itself — it is the stable string the
    content fingerprints in :mod:`backend.app.services.fingerprints`
    are built from, so the exact fingerprint changes exactly when the
    normalised URL (or the normalised title) changes.

    A URL with no scheme or no host is returned stripped but otherwise
    unchanged (with itself as the fingerprint input): such a value has
    no stable identity, and inventing one would be worse than keeping
    the raw string.
    """
    if not url or not str(url).strip():
        return "", ""
    raw = str(url).strip()
    try:
        parsed = urlparse(raw)
    except ValueError:
        return raw, raw
    if not parsed.scheme or not parsed.netloc:
        return raw, raw

    scheme = parsed.scheme.lower()
    netloc = _rebuild_netloc(parsed)

    path = parsed.path or "/"
    if len(path) > 1:
        path = path.rstrip("/") or "/"

    query_pairs = [
        (name, value)
        for name, value in parse_qsl(parsed.query, keep_blank_values=True)
        if not _is_tracking_param(name)
    ]
    query_pairs.sort(key=lambda pair: (pair[0], pair[1]))
    query = urlencode(query_pairs, doseq=True)

    normalized = urlunparse((scheme, netloc, path, parsed.params, query, ""))
    return normalized, normalized


def normalized_url(url: str) -> str:
    """Convenience wrapper: just the normalised URL string."""
    return normalize_url(url)[0]
