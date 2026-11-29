"""HTML sanitization (Phase 11, spec section 23).

The public site (Phase 8) renders article bodies as tag-stripped,
HTML-escaped plain text — which is STRICTER than this sanitizer.
This module is the canonical cleaner for any content that is ever
rendered as HTML: it strips everything except a small allowlist and
is applied to every excerpt/summary at site-build load time
(see ``backend/app/sitegen/build.py``), so feed-origin markup can
never reach a page even if a future renderer stops escaping.

Stdlib only (``html.parser``): no new dependency. ``bleach`` was
considered and not used — the allowlist is small and the parser
below is fully covered by tests, so there is nothing a dependency
would buy except a larger supply chain.
"""

from __future__ import annotations

import html as _html
from html.parser import HTMLParser

#: Tags that may survive sanitization. Everything else is stripped.
#: ``<script>``, ``<iframe>``, ``<form>``, ``<style>`` and their
#: contents are dropped entirely (see _DROP_CONTENT_TAGS); other
#: disallowed tags are stripped but their inner text is kept.
ALLOWED_TAGS = frozenset(
    {"p", "br", "strong", "em", "a", "ul", "ol", "li", "blockquote",
     "h2", "h3"}
)

#: Tags whose entire subtree is dropped (tag + contents): active
#: content, embeds, forms and style blocks. A ``<script>`` body is
#: code, not text, and must never survive as readable text.
_DROP_CONTENT_TAGS = frozenset({"script", "iframe", "form", "style",
                                "object", "embed", "link", "meta",
                                "title", "noscript", "template"})

#: Void (self-closing) allowed tags.
_VOID_TAGS = frozenset({"br"})


def _clean_href(value: str) -> str | None:
    """Return a safe href, or None when the value must be dropped.

    Only ``http``/``https`` URLs survive. ``javascript:``,
    ``data:``, ``vbscript:`` and protocol-relative tricks are
    refused, as are values that only look safe after entity or
    whitespace decoding (the value is unescaped and stripped
    before the scheme check).
    """
    cleaned = _html.unescape(value or "").strip()
    # Strip control characters (including tab/newline inside the
    # scheme, the classic "java\tscript:" bypass) before checking.
    cleaned = "".join(ch for ch in cleaned if ord(ch) >= 0x20
                      and ch != "\x7f")
    lowered = cleaned.lower()
    if lowered.startswith(("http://", "https://")):
        return cleaned
    return None


class _Sanitizer(HTMLParser):
    """Rebuilds HTML keeping only allowlisted tags/attributes."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._out: list[str] = []
        self._drop_depth = 0      # >0 while inside a drop-content tag
        self._open: list[str] = []  # allowlisted tags currently open

    # -- helpers ------------------------------------------------------
    def _emit_start(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "br":
            self._out.append("<br>")
            return
        if tag == "a":
            href = None
            for name, value in attrs:
                if name == "href" and value is not None:
                    href = _clean_href(value)
            if href is not None:
                self._out.append(
                    f'<a href="{_html.escape(href, quote=True)}">')
            else:
                # An <a> without a safe href becomes plain text: the
                # tag is dropped but its contents are kept.
                self._open.append("\x00a")
                return
            self._open.append("a")
            return
        self._out.append(f"<{tag}>")
        self._open.append(tag)

    # -- parser callbacks ----------------------------------------------
    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if self._drop_depth:
            if tag in _DROP_CONTENT_TAGS:
                self._drop_depth += 1
            return
        if tag in _DROP_CONTENT_TAGS:
            self._drop_depth = 1
            return
        if tag not in ALLOWED_TAGS:
            return  # strip the tag, keep its contents
        # Only <a href> carries an attribute; every other attribute
        # (style, on*, class, id, ...) is dropped unconditionally.
        self._emit_start(tag, attrs)

    def handle_startendtag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if self._drop_depth or tag in _DROP_CONTENT_TAGS:
            return
        if tag == "br":
            self._out.append("<br>")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self._drop_depth:
            if tag in _DROP_CONTENT_TAGS:
                self._drop_depth -= 1
            return
        if tag not in ALLOWED_TAGS:
            return
        if tag == "br":
            return
        # Close the matching open tag; a marker entry means the <a>
        # was emitted as plain text, so there is nothing to close.
        if self._open and self._open[-1] == "\x00a" and tag == "a":
            self._open.pop()
            return
        if tag in self._open:
            while self._open:
                top = self._open.pop()
                if top == tag:
                    self._out.append(f"</{tag}>")
                    break
                if top.startswith("\x00"):
                    continue
                self._out.append(f"</{top}>")

    def handle_data(self, data: str) -> None:
        if self._drop_depth:
            return
        self._out.append(_html.escape(data))

    def handle_comment(self, data: str) -> None:
        # HTML comments are always dropped (they can hide markup and
        # carry conditional-comment attacks in old parsers).
        return

    def handle_decl(self, decl: str) -> None:
        return

    def handle_pi(self, data: str) -> None:
        return

    def close(self) -> None:
        super().close()
        # Close any allowlisted tags left open by malformed input.
        while self._open:
            top = self._open.pop()
            if top.startswith("\x00"):
                continue
            self._out.append(f"</{top}>")


def sanitize_html(value: str | None) -> str:
    """Sanitize ``value`` to safe HTML.

    Keeps only ``p, br, strong, em, a, ul, ol, li, blockquote, h2,
    h3``; ``<a>`` keeps only an ``http(s)`` href. Strips ``<script>``,
    ``<iframe>``, ``<form>``, ``<style>`` (tag + contents), comments,
    and every attribute other than a safe ``href`` — no ``style``,
    no ``on*`` event handlers, no ``javascript:`` URLs. Text is
    HTML-escaped. Returns ``""`` for None/empty input. Never raises
    on malformed input (the parser is fed defensively).
    """
    if not value:
        return ""
    parser = _Sanitizer()
    try:
        parser.feed(str(value))
        parser.close()
    except Exception:
        # HTMLParser is forgiving, but a hostile input must never
        # crash a build: fall back to fully-escaped plain text.
        return _html.escape(str(value))
    return "".join(parser._out)
