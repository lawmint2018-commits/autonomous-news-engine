"""Static-site generator (Phase 8, spec sections 19 + 20; React
frontend in Phase 15).

Reads ONLY ``published`` articles from the database and generates
the data + small static files the React frontend (``frontend/``,
built by Vite and merged into the deploy by the deploy workflow)
needs, into ``dist/``:

* ``data/newsroom.json`` — every published article as a story for
  the React app (see :mod:`backend.app.sitegen.newsroom`): real
  absolute publication times, real Mode A full text / Mode C
  independent summary split into paragraphs, real stored photos,
  real original publisher as author. No fictional content, no
  invented read counts, no markets data. This module does NOT write
  a homepage, article pages or a stylesheet — those come from the
  React build;
* ``article/<slug>/index.html`` — a tiny redirect page sending the
  reader of an old ``/article/<slug>/`` URL to ``/#story-<slug>``;
* ``category/<slug>/index.html`` — the same for old
  ``/category/<slug>/`` URLs, to the matching SPA section
  (categories come from the source registry's ``category`` field —
  the ``categories`` table has no article links in this schema, so
  the source category is the honest grouping);
* ``sitemap.xml``, ``feed.xml`` (RSS 2.0, 50 newest),
  ``robots.txt``, ``api/status.json`` (real counts from the DB);
* ``images/<hash>.jpg`` (+ ``<hash>-thumb.jpg`` when one exists) —
  copies of the stored hero-image files actually used (never
  hot-linked, never remote).

The newsroom JSON is plain data (stdlib ``json``) — every piece of
article text in it is tag-stripped plain text, so a ``<script>`` in
a body can never reach the frontend as markup.

Deterministic output: sort orders are fixed and no "now" timestamp
appears anywhere in the output (not even a build stamp), so the same
database always produces byte-identical files.

The public entry points live in :mod:`backend.app.sitegen.build`
and are re-exported lazily (``__getattr__``) so that
``python -m backend.app.sitegen.build`` does not trigger a
double-import warning.
"""

from __future__ import annotations

from typing import Any

__all__ = ["build_site", "main"]


def __getattr__(name: str) -> Any:
    if name in __all__:
        from backend.app.sitegen.build import build_site, main
        return {"build_site": build_site, "main": main}[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
