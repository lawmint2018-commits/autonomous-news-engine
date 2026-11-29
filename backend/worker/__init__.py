"""Salvaged extraction worker (Phase 1).

The extraction ladder (trafilatura -> readability -> Jina) and the
largest-measured-image picker, proven on 20 real URLs in the deleted
USNews7 project and restored here. Phase 5 set its identity to
``USNews7-Extractor/1.0 (usnews7.com)`` (see ``extractor.WORKER_UA``)
and made its TLS handling runner-aware (``extractor.CA_BUNDLE``). The new engine imports it
through :mod:`backend.app.services.extraction` — never by copying it.

``worker.py`` / ``prove_20.py`` in this directory are the original
salvaged runner/proof scripts (Catalyst-era, kept for reference);
the engine does not execute them.
"""
