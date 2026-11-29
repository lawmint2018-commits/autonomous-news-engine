"""Extraction package (Phase 5).

The single sanctioned import path for the salvaged worker
(:mod:`backend.worker.extractor`). This package does NOT copy the
ladder: it imports ``extract_url``, ``pick_best_image`` and
``word_count`` from the salvaged module and re-exports them, and it
owns the two Phase 5 identity/configuration fixes:

* **Worker identity.** The salvaged module's ``WORKER_UA`` was
  ``USNews7-extraction-worker/1.0 (usnews7.com)``; it is now
  ``USNews7-Extractor/1.0 (usnews7.com)`` in the module itself, and
  :func:`configure` (re-)applies the configured agent
  (``Settings.worker_user_agent``, env ``ANE_WORKER_USER_AGENT``,
  default ``USNews7-Extractor/1.0 (usnews7.com)``) so a deployment can override
  it without editing the worker.
* **Runner-aware TLS.** The salvaged module reads ``SSL_CA_BUNDLE``
  at import time into ``CA_BUNDLE``; :func:`configure` refreshes
  that from the current environment. When the variable is unset —
  the normal case on a GitHub Actions runner, where there is no
  egress proxy — ``CA_BUNDLE`` is ``None`` and ``requests`` verifies
  TLS against the system CA bundle (``_verify()`` returns ``True``).
  When it is set (this VM's egress-proxy CA), verification uses that
  bundle. Verification is never disabled: the value is a bundle path
  or ``True``, never ``False``.

Usage::

    from backend.app.services import extraction
    extraction.configure()  # once, at process start
    result = extraction.extract_url(url, feed_image=feed_image)
"""

from __future__ import annotations

import os

from backend.app.config import Settings, load_settings
from backend.worker import extractor as _worker

# Re-exported verbatim from the salvaged worker — the ladder itself
# lives there and is imported, never copied.
extract_url = _worker.extract_url
pick_best_image = _worker.pick_best_image
word_count = _worker.word_count
fetch_html = _worker.fetch_html
rung_trafilatura = _worker.rung_trafilatura
rung_readability = _worker.rung_readability
rung_jina = _worker.rung_jina
clean_jina_markdown = _worker.clean_jina_markdown
measure_image = _worker.measure_image
image_candidates = _worker.image_candidates

__all__ = [
    "configure",
    "worker_user_agent",
    "ca_bundle_in_use",
    "extract_url",
    "pick_best_image",
    "word_count",
    "fetch_html",
    "rung_trafilatura",
    "rung_readability",
    "rung_jina",
    "clean_jina_markdown",
    "measure_image",
    "image_candidates",
]


def worker_user_agent() -> str:
    """The User-Agent the salvaged worker currently sends."""
    return _worker.WORKER_UA


def ca_bundle_in_use() -> str | None:
    """The custom CA bundle path in use, or ``None`` (system CAs)."""
    return _worker.CA_BUNDLE


def configure(settings: Settings | None = None) -> Settings:
    """Apply identity + TLS configuration to the salvaged worker.

    * Sets ``extractor.WORKER_UA`` from
      ``settings.worker_user_agent`` (default ``USNews7-Extractor/1.0 (usnews7.com)``).
    * Sets ``extractor.CA_BUNDLE`` from the ``SSL_CA_BUNDLE``
      environment variable when it is set; clears it (``None``) when
      it is not, so a runner verifies TLS normally against the system
      bundle. Returns the settings used.
    """
    settings = settings or load_settings()
    _worker.WORKER_UA = settings.worker_user_agent
    _worker.CA_BUNDLE = os.environ.get("SSL_CA_BUNDLE") or None
    return settings
