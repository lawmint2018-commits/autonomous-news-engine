"""Meta-description excerpt for sitemap sources (CNN, 2026-11-30).

A Google News sitemap carries headline + URL + publication date +
image, but no excerpt — and the Mode B publish gate requires a
non-empty excerpt. The excerpt comes from the article page's
``<meta name="description">`` (falling back to ``og:description``):
the publisher's own summary, written for search engines and
syndication. Only the ``<head>`` is read; the article body is never
fetched for text, never parsed, never stored — the fetch is a page
load whose body is discarded except for that one head tag.

Anything that fails (fetch error, no meta tag, empty content)
returns ``""`` and the article stays excerpt-less — the publish
gate then refuses it (``mode_b_missing_excerpt``) instead of
publishing without one. The function never raises.
"""

from __future__ import annotations

import html
import re

# The meta description lives in <head>, within the first kilobytes
# of the page. Scanning only the head means body copy is never even
# looked at; the cap also bounds the work on a pathological page.
_HEAD_MAX_CHARS = 32768

# <meta name="description" content="..."> and the same tag with the
# attributes in the other order; og:description as fallback. Both
# orders are matched because publishers write the tag either way.
_META_PATTERNS = (
    re.compile(
        r'<meta\s[^>]*?(?:name|property)\s*=\s*["\']'
        r'(?:description|og:description)["\'][^>]*?'
        r'content\s*=\s*["\']([^"\']*)["\']',
        re.IGNORECASE | re.DOTALL),
    re.compile(
        r'<meta\s[^>]*?content\s*=\s*["\']([^"\']*)["\'][^>]*?'
        r'(?:name|property)\s*=\s*["\']'
        r'(?:description|og:description)["\']',
        re.IGNORECASE | re.DOTALL),
)
_HEAD_END_RE = re.compile(r"</head\s*>", re.IGNORECASE)


def extract_meta_description(page_html: str | bytes) -> str:
    """The meta/og description from a page's ``<head>``, or ``""``.

    Pure function (no network). Only the text before ``</head>`` is
    scanned — everything after it (the article body) is discarded
    unseen. HTML entities are unescaped and whitespace collapsed.
    """
    if isinstance(page_html, bytes):
        text = page_html.decode("utf-8", errors="replace")
    else:
        text = page_html or ""
    if not text:
        return ""
    end = _HEAD_END_RE.search(text)
    head = text[:end.start()] if end else text[:_HEAD_MAX_CHARS]
    for pattern in _META_PATTERNS:
        match = pattern.search(head)
        if match:
            cleaned = " ".join(
                html.unescape(match.group(1)).split())
            if cleaned:
                return cleaned
    return ""


def fetch_meta_description(fetcher, url: str) -> str:
    """Fetch ``url`` through the shared fetcher and return its meta
    description, or ``""`` on any failure. Never raises.

    The fetcher applies the SSRF check, the per-run request budget
    and per-domain pacing, so a meta fetch costs exactly one
    budgeted request. The page body is discarded; only the head's
    meta description is kept.
    """
    if not url:
        return ""
    try:
        fetched = fetcher.fetch(url)
    except Exception:
        return ""
    if fetched is None or getattr(fetched, "error", None):
        return ""
    content = getattr(fetched, "content", None)
    if not content:
        return ""
    try:
        return extract_meta_description(content)
    except Exception:
        return ""
