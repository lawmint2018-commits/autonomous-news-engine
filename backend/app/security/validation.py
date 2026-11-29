"""Input validation (Phase 11, spec section 23).

Two validators, used at the trust boundary where outside data
enters the system:

* :func:`validate_source_url` — a feed URL must be ``http(s)``,
  have a host, and pass the Phase 3 SSRF check (which resolves the
  host and refuses loopback / RFC 1918 / link-local / reserved
  addresses on every hop). Used by ``source_manager.add_source``
  (and ``update_source`` for feed-URL changes).
* :func:`validate_id` — a public ID / slug / integer row id must
  match an allowlist charset. Used by every CLI that takes
  ``--article-id`` / ``--source-id`` / ``--unpublish``, so a
  hostile or mistyped id can never reach a query unexamined.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

from backend.app.services.feed_fetcher import (
    SSRFBlockedError,
    check_url_safe,
)

#: Allowlist charset for public ids and slugs: alphanumerics plus
#: hyphen and underscore, must start with an alphanumeric, at most
#: 128 characters. This covers UUID hex public ids (32 hex chars),
#: article slugs (``a-z0-9-``) and source slugs, and rejects
#: ``/``, ``.``, whitespace, quotes, ``;`` and every other
#: injection character.
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")

#: A bare integer id: digits only (no sign, no whitespace).
_INT_ID_RE = re.compile(r"^[0-9]+$")


def validate_source_url(url: str, *, dns_check: bool = True) -> str:
    """Validate a source feed URL. Returns the URL unchanged.

    Raises ValueError when the URL is not a string, is not
    ``http``/``https``, has no hostname, or fails the SSRF check
    (:func:`feed_fetcher.check_url_safe` — DNS resolution failure
    counts as a refusal, exactly as in Phase 3: a host that cannot
    be resolved to a safe public address is not fetched).

    ``dns_check=False`` skips only the DNS/SSRF resolution step;
    the http(s) scheme and hostname checks still run. It exists
    for ONE caller: the seed fallback (Phase 12 fix F2), which
    records a source whose host does not resolve from this VM as
    ``unverified_vm`` instead of aborting the whole seed. No other
    caller may pass it — a source that cannot be resolved must
    never be treated as verified.
    """
    if not isinstance(url, str) or not url.strip():
        raise ValueError("source URL must be a non-empty string")
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https"):
        raise ValueError(
            f"source URL must be http(s): {url!r}")
    if not parsed.hostname:
        raise ValueError(f"source URL has no hostname: {url!r}")
    if not dns_check:
        return url
    try:
        check_url_safe(url)
    except SSRFBlockedError as exc:
        raise ValueError(f"source URL refused by SSRF check: {exc}") from exc
    return url


def validate_id(value: int | str) -> int | str:
    """Validate a public ID, slug, or integer row id.

    * ``int`` (not ``bool``): must be >= 1; returned unchanged.
    * ``str`` of digits: returned as an ``int`` (``"42"`` -> ``42``).
    * any other ``str``: must match the allowlist charset
      (:data:`_ID_RE`); returned unchanged.
    * anything else (None, float, bool, empty string, strings with
      ``/``, ``.``, whitespace, quotes, …): ValueError.
    """
    if isinstance(value, bool):
        raise ValueError(f"invalid id {value!r}: booleans are not ids")
    if isinstance(value, int):
        if value < 1:
            raise ValueError(f"invalid id {value!r}: must be >= 1")
        return value
    if isinstance(value, str):
        if _INT_ID_RE.match(value):
            number = int(value)
            if number < 1:
                raise ValueError(f"invalid id {value!r}: must be >= 1")
            return number
        if _ID_RE.match(value):
            return value
        raise ValueError(
            f"invalid id {value!r}: must be an integer, a 32-hex "
            "public id, or a slug of [A-Za-z0-9_-]")
    raise ValueError(f"invalid id {value!r}: expected an int or string")
