"""Static-site generator (Phase 8, spec sections 19 + 20).

Reads ONLY ``published`` articles from the database and renders a
fully self-contained static site (light theme, one CSS file, no
JavaScript framework, no external fonts or CDN) into ``dist/``:

* ``index.html`` — homepage, newest first; featured = newest Mode A
  full article with an image; honest empty state when nothing is
  published (no fabricated articles);
* ``article/<slug>/index.html`` — one page per published article
  (spec section 19 format);
* ``category/<slug>/index.html`` — one page per category, with its
  articles (categories come from the source registry's ``category``
  field — the ``categories`` table has no article links in this
  schema, so the source category is the honest grouping);
* ``sitemap.xml``, ``feed.xml`` (RSS 2.0, 50 newest),
  ``robots.txt``, ``api/status.json`` (real counts from the DB);
* ``images/<hash>.jpg`` — copies of the stored hero-image files
  actually used (never hot-linked, never remote).

Templates are plain Python string templates (stdlib only) — no
Jinja2, so the generator adds no dependency. Every piece of article
content is tag-stripped and HTML-escaped before rendering; feed or
extracted HTML is never rendered raw, so a ``<script>`` in a body
can only ever appear escaped.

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
