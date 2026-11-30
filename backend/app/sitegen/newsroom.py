"""Newsroom JSON bridge — the React frontend's data file (Phase 15).

``sitegen/build.py`` calls :func:`build_newsroom` on every build and
writes the result to ``data/newsroom.json``. The React app (``frontend/``)
fetches that JSON and renders every story from it; the sample data the
demo shipped with is gone, and nothing in this module invents content.

Every story in the output is a real published engine article:

* ``id`` is the article slug, ``published`` is the article's real
  absolute publication timestamp (ISO-8601 UTC). No ``minsAgo``
  offsets: a static JSON's offset goes stale within hours of the
  deploy, so times are absolute and the frontend formats them
  relative to the reader's clock.
* ``body`` is the article's real shipped text — the Mode A full text,
  or the Mode C independent summary — split into paragraphs, with the
  Mode C writer's section headings as ``{"type": "h"}`` blocks.
  Pull-quote blocks are never emitted: a quote is only ever inline
  in the real text, and inventing a pull quote would misattribute
  emphasis the publisher never gave.
* ``summary`` (key points) is verbatim first sentences lifted from
  the real text — never paraphrased, never synthesized.
* ``author`` is the article's real original publisher (e.g. BBC
  News), credited as "Original publisher". There are no invented
  bylines.
* ``image`` is the article's real stored photo (``/images/<hash>.jpg``)
  and ``imageThumb`` its stored thumbnail variant when one was copied
  (with the thumbnail's MEASURED width — width descriptors are never
  guessed).
* ``reads`` does not exist: the engine keeps no readership data, and
  the frontend's Most Read rail was removed rather than fed invented
  numbers. ``markets`` does not exist either: there is no markets
  data source.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from backend.app.services.classifier import TOPIC_IDS, classify
from backend.app.services.slugify import slugify

#: Engine category -> SPA section. The SPA's sections are
#: world / us / politics / business / tech / science / health /
#: sports / culture / opinion (BBC News order, adapted — see
#: ``frontend/src/data/sections.js``). Politics is its own section
#: and health is its own section: they are no longer folded into
#: U.S. / Science. The per-article section itself is decided by
#: :func:`backend.app.services.classifier.classify` (feed/category
#: metadata first, then content signals); this map is only the
#: metadata step for a bare engine category, used for the legacy
#: ``/category/<slug>/`` redirects.
SECTION_MAP = {
    "world": "world",
    "business": "business",
    "science": "science",
    "technology": "tech",
    "politics": "politics",
    "health": "health",
    "sports": "sports",
    "sport": "sports",
    "us": "us",
    "culture": "culture",
    "opinion": "opinion",
}

#: Section headings the Mode C writer uses (with a trailing period in
#: the stored text). A paragraph that is exactly one of these becomes
#: a ``{"type": "h"}`` block instead of a paragraph.
_MODE_C_HEADINGS = (
    "What happened",
    "Further detail",
    "Background",
    "What happens next",
)

#: How many freshest headlines feed the live-updates list / ticker.
_LIVE_UPDATES_MAX = 7
_TICKER_MAX = 5

#: Key points per story (verbatim first sentences).
_KEY_POINTS_MAX = 3

#: Strings from the demo's sample content. If any ever appears in the
#: generated JSON, the build has leaked fictional content — the gate
#: in :func:`verify_newsroom` fails on them.
_SAMPLE_STRINGS = (
    "gulf-compact",
    "mara lindqvist",
    "lumenfold",
    "ray thibodeaux",
    "sample photo",
)

_TAG_RE = re.compile(r"<[^>]*>")
_WS_RE = re.compile(r"\s+")
_SENT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'“])")


def map_section(category: str | None, source_name: str | None = None) -> str:
    """Map an engine category to a SPA section id. Unknown categories
    fall back to World — the story is still listed, never dropped.
    ``source_name`` is accepted for call compatibility and ignored:
    politics is its own section now, so no source needs rerouting."""
    category = (category or "").strip().lower()
    return SECTION_MAP.get(category, "world")


def _plain(text: str | None) -> str:
    """Tag-stripped, whitespace-collapsed plain text."""
    if not text:
        return ""
    return _WS_RE.sub(" ", _TAG_RE.sub(" ", text)).strip()


def _words(text: str | None) -> int:
    """Words in plain text (same split-based count as the gates)."""
    return len(_plain(text).split())


def _parse_dt(value) -> datetime | None:
    """A datetime, an ISO-8601 string, or anything else -> datetime
    or None. SQLite stores naive datetimes; JSON carries strings."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def _iso_z(value) -> str | None:
    """ISO-8601 UTC timestamp (``...Z``) for the JSON, or None when
    the value carries no usable date."""
    dt = _parse_dt(value)
    if dt is None:
        return None
    aware = dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    return aware.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _truncate(text: str | None, max_chars: int = 160) -> str:
    """Verbatim plain-text truncation, cut at a word boundary.
    Last resort for a dek when no sentence can be lifted: the text
    itself, shortened — never invented, never empty when the source
    text is non-empty."""
    text = _plain(text)
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars - 1].rstrip()
    boundary = cut.rfind(" ")
    if boundary > 0:
        cut = cut[:boundary]
    return cut.rstrip() + "…"


def _first_sentence(text: str | None) -> str | None:
    """First sentence of plain text, 20–300 chars. Returns None when
    the text has no sentence in that range (a key point must be a
    real, readable sentence, not a fragment or a wall of text)."""
    text = _plain(text)
    if not text:
        return None
    for part in _SENT_RE.split(text):
        sentence = part.strip()
        if 20 <= len(sentence) <= 300:
            return sentence
    return None


def _split_body(article: dict) -> tuple[list, list[tuple[str | None, list[str]]]]:
    """Split a published article's shipped text into JSON body blocks
    and the section list key points are drawn from.

    Returns ``(blocks, sections)``. ``blocks`` is the ``body`` list
    for the JSON — plain strings (paragraphs) and
    ``{"type": "h", "text": heading}`` subheads. ``sections`` is a
    list of ``(heading_or_None, [paragraphs])`` in reading order.

    Mode A: ``body_text`` is one paragraph per line (trafilatura
    output); each non-empty line is a paragraph. Mode C: the
    independent summary is blank-line separated; a paragraph that is
    exactly one of the writer's section headings becomes a subhead
    (trailing period dropped — it is a heading, not a sentence).
    Mode B: the shipped text IS the feed excerpt (``summary``) — one
    paragraph. Any other mode has no full body: empty blocks (the
    gate refuses such an article before this is ever shipped).
    """
    mode = article.get("mode")
    if mode == "A":
        # Tag-stripped plain text: bodies are stored plain text, but
        # feed metadata can carry markup (the old renderer escaped
        # it at render time; the JSON carries plain text instead).
        paragraphs = [_plain(line) for line in
                      (article.get("body_text") or "").splitlines()]
        paragraphs = [para for para in paragraphs if para]
        return paragraphs, [(None, paragraphs)]
    if mode == "C":
        text = article.get("independent_summary") or ""
        blocks: list = []
        sections: list[tuple[str | None, list[str]]] = []
        current: tuple[str | None, list[str]] = (None, [])
        sections.append(current)
        for raw in re.split(r"\n\s*\n", text):
            para = _plain(raw)
            if not para:
                continue
            heading = para.rstrip(".")
            if heading in _MODE_C_HEADINGS:
                blocks.append({"type": "h", "text": heading})
                current = (heading, [])
                sections.append(current)
            else:
                blocks.append(para)
                current[1].append(para)
        return blocks, sections
    if mode == "B":
        excerpt = _plain(article.get("summary"))
        if not excerpt:
            return [], []
        return [excerpt], [(None, [excerpt])]
    return [], []


def _key_points(article: dict,
                sections: list[tuple[str | None, list[str]]]) -> list[str]:
    """Up to three verbatim first sentences from the real text.

    Mode C: the first sentence of the first paragraph of each headed
    section, in order (the lead paragraph is meta, not a key point).
    Mode A: the first sentences of the first three paragraphs.
    Duplicates are dropped; a section whose first sentence is not a
    usable sentence contributes nothing."""
    points: list[str] = []
    mode = article.get("mode")
    if mode == "C":
        candidates = [paras[0] for heading, paras in sections
                      if heading is not None and paras]
    else:
        candidates = [para for _heading, paras in sections
                      for para in paras]
    for candidate in candidates:
        sentence = _first_sentence(candidate)
        if sentence and sentence not in points:
            points.append(sentence)
        if len(points) >= _KEY_POINTS_MAX:
            break
    return points


def _thumb_local_path(local_path: str) -> str:
    """Stored thumbnail path for a stored hero path:
    ``storage/images/<hash>.jpg`` -> ``storage/images/<hash>-thumb.jpg``."""
    path = Path(local_path)
    return str(path.with_name(path.stem + "-thumb" + path.suffix))


def _author_key(source_name: str) -> str:
    return slugify(source_name or "unknown-source")


def build_newsroom(articles: list[dict], copied: dict,
                   thumb_widths: dict | None = None) -> dict:
    """Build the newsroom dict from ``_load_published`` article dicts
    (newest first) and the image-copy map (``copied`` maps each stored
    ``local_path`` to its dist-relative path, e.g.
    ``images/<hash>.jpg``).

    ``thumb_widths`` maps a thumbnail's stored ``local_path`` to its
    measured width in pixels; a thumbnail is only listed when its
    width was actually measured. Articles with no usable publication
    date are skipped (the gate in :func:`verify_newsroom` then
    reports them missing — a story must never ship with a null or
    invented date).

    Callers run the deploy-time gate on the articles BEFORE this, so
    every article here already meets its mode's bar: Mode A a full
    body and a stored HD image, Mode B a non-empty feed excerpt
    (with the publisher's remote feed image when the feed supplied
    one, or none). This function only transforms, it never invents.
    """
    thumb_widths = thumb_widths or {}
    authors: dict[str, dict] = {}
    stories: list[dict] = []
    for article in articles:
        published = _iso_z(article.get("original_published_at")
                           or article.get("published_at")
                           or article.get("discovered_at"))
        if published is None:
            continue
        mode = article.get("mode")
        blocks, sections = _split_body(article)
        body_words = sum(_words(block) for block in blocks
                         if isinstance(block, str))
        image = article.get("image") or {}
        if mode == "B":
            # Mode B: the image is the publisher's remote feed image
            # (hotlinked, never stored) when the feed supplied one,
            # or there is none. No local file, no thumbnail, no
            # measured width.
            image_url = article.get("feed_image_url") or None
            thumb_url = None
            thumb_width = None
            image_width = None
            image_credits = None
        else:
            local_path = image.get("local_path")
            dist_rel = copied.get(local_path) if local_path else None
            image_url = f"/{dist_rel}" if dist_rel else None
            thumb_url = None
            thumb_width = None
            if local_path:
                thumb_lp = _thumb_local_path(local_path)
                thumb_rel = copied.get(thumb_lp)
                width = thumb_widths.get(thumb_lp)
                if thumb_rel and width:
                    thumb_url = f"/{thumb_rel}"
                    thumb_width = width
            image_width = image.get("width")
            image_credits = image.get("credits")
        source_name = article.get("source_name") or "Unknown source"
        key = _author_key(source_name)
        if key not in authors:
            authors[key] = {
                "name": source_name,
                "role": "Original publisher",
                "bio": "Original publisher of this story.",
            }
        dek = _plain(article.get("summary"))
        if not dek:
            first = next((b for b in blocks if isinstance(b, str)), None)
            dek = _first_sentence(first) or ""
        if not dek:
            # Last resort: a verbatim truncation of the body text.
            # The gate guarantees a >= 200-word body, so this is
            # never empty for a shippable article.
            dek = _truncate(" ".join(b for b in blocks
                                     if isinstance(b, str)))
        # The menu section and war/conflict topics come from the
        # classifier (feed/category metadata first, then content
        # signals; World when nothing fits; a topic only when both
        # sides are named). See backend/app/services/classifier.py.
        classified = classify(article)
        stories.append({
            "id": article.get("slug"),
            "section": classified["section"],
            "topics": classified["topics"],
            "title": _plain(article.get("title")),
            "dek": dek,
            "author": key,
            "published": published,
            "readMins": max(1, round(body_words / 200)),
            # Mode B has no key points: the excerpt IS the body, and
            # lifting its first sentence as a "key point" would just
            # repeat it above the body.
            "summary": [] if mode == "B" else _key_points(article, sections),
            "body": blocks,
            "image": image_url,
            "imageThumb": thumb_url,
            "imageWidth": image_width,
            "thumbWidth": thumb_width,
            "imageAlt": _plain(article.get("title")),
            "imageCredit": image_credits or source_name,
            "origin": {
                "source": source_name,
                "mode": article.get("mode"),
                "url": article.get("original_url"),
            },
            "live": False,
        })
    live = [{"text": story["title"], "at": story["published"],
             "key": i == 0}
            for i, story in enumerate(stories[:_LIVE_UPDATES_MAX])]
    ticker = [{"text": story["title"], "story": story["id"]}
              for story in stories[:_TICKER_MAX]]
    return {
        "authors": authors,
        "stories": stories,
        "live": live,
        "liveQueued": [],
        "ticker": ticker,
    }


def verify_newsroom(newsroom: dict, articles: list[dict],
                    settings, copied: dict) -> list[dict]:
    """Check the generated newsroom dict against the same bar as the
    deploy-time gate, plus the honesty rules. Returns offenders
    (``[]`` when clean), each ``{"slug", "missing"}``:

    * every published article is present as a story, and no extra
      stories exist (a story for an unpublished article would be a
      leak; a missing story would silently drop a published one);
    * every story's JSON body meets its mode's bar (Mode A body or
      Mode C summary >= ``min_word_count`` words; Mode B a
      non-empty excerpt — an excerpt is not a body);
    * every story's image meets its mode's bar (Mode A/C a stored HD
      image actually copied into dist/; Mode B the publisher's
      remote feed image when the feed supplied one, or none);
    * every story has a real title, dek and parsable publication
      date;
    * every story's ``topics`` is a list of known war/conflict
      topic ids (possibly empty);
    * no sample/fictional strings anywhere in the JSON, and no
      ``markets`` key or per-story ``reads`` key (invented data must
      never be reintroduced).
    """
    min_words = settings.min_word_count
    hd_min = settings.hd_min_width
    copied_values = set(copied.values())
    offenders: list[dict] = []
    stories = newsroom.get("stories") or []
    by_id = {story.get("id"): story for story in stories}
    published_slugs = {article.get("slug") for article in articles}
    for article in articles:
        slug = article.get("slug")
        missing: list[str] = []
        story = by_id.get(slug)
        if story is None:
            offenders.append({"slug": slug,
                              "missing": ["not in newsroom.json"]})
            continue
        mode = article.get("mode")
        body_words = sum(_words(block) for block in story.get("body") or []
                         if isinstance(block, str))
        if mode == "B":
            if body_words < 1:
                missing.append("body (Mode B excerpt missing)")
        elif body_words < min_words:
            missing.append(f"body ({body_words} words, need {min_words})")
        image_url = story.get("image")
        image_width = story.get("imageWidth") or 0
        if mode == "B":
            # Remote feed image or none; when present it must be a
            # remote http(s) URL (never a local /images/ path, which
            # would mean a Mode B story is borrowing a stored file).
            if image_url and not image_url.startswith(
                    ("http://", "https://")):
                missing.append("image (Mode B image is not a remote URL)")
        elif (not image_url or not image_url.startswith("/images/")
                or image_url[1:] not in copied_values
                or image_width < hd_min):
            missing.append(
                f"image (no stored HD image in dist/, need width "
                f">= {hd_min})")
        if not (story.get("title") or "").strip():
            missing.append("title (empty)")
        if not (story.get("dek") or "").strip():
            missing.append("dek (empty)")
        if _parse_dt(story.get("published")) is None:
            missing.append("published (no parsable date)")
        if "reads" in story:
            missing.append("reads (invented readership data)")
        topics = story.get("topics")
        if not isinstance(topics, list) or any(
                t not in TOPIC_IDS for t in topics):
            missing.append("topics (not a list of known topic ids)")
        if missing:
            offenders.append({"slug": slug, "missing": missing})
    for story_id in sorted(by_id, key=str):
        if story_id not in published_slugs:
            offenders.append({"slug": story_id,
                              "missing": ["not a published article"]})
    if "markets" in newsroom:
        offenders.append({"slug": "(newsroom)",
                          "missing": ["markets key (no markets data source)"]})
    if "mostRead" in newsroom:
        offenders.append({"slug": "(newsroom)",
                          "missing": ["mostRead key (no readership data)"]})
    dumped = json.dumps(newsroom, ensure_ascii=False).lower()
    for sample in _SAMPLE_STRINGS:
        if sample in dumped:
            offenders.append(
                {"slug": "(newsroom)",
                 "missing": [f"sample content string {sample!r} present"]})
    return offenders


def build_live_newsroom(newsroom: dict,
                        last_deploy_at: datetime | None) -> dict:
    """The live (fast-path) newsroom: the subset of stories safe to
    serve from the repo before the next Cloudflare Pages deploy.

    The frontend fetches this file from the repo (raw.githubusercontent,
    5-minute CDN cache) instead of waiting for the next batched
    deploy — the deploy leg is what keeps a fresh story off the site
    for up to 90 minutes (the 500-builds/month Pages cap), so the
    live file is how a Mode B story reaches readers within one or
    two collect cycles. Same shape as :func:`build_newsroom`'s
    output (``authors``, ``stories``, ``live``, ``liveQueued``,
    ``ticker``), with ``live``/``ticker`` recomputed from the
    filtered stories and ``authors`` trimmed to those referenced.

    A story is live-safe when nothing it needs is missing from the
    current live deployment:

    * Mode B — always safe. Its image is the publisher's remote URL
      (or there is no image); nothing is served from dist/, so no
      deploy is needed for it to render.
    * Mode A — safe only when published before the last deploy
      (``published`` < ``last_deploy_at``). Its stored image was in
      storage/images at deploy time, so it is in the live dist/; a
      Mode A story published after the last deploy is held back
      until the next deploy puts its image on the live site —
      otherwise the live file would point at an image that 404s.
    * Mode C never publishes, so it never appears here.

    ``last_deploy_at`` is the last successful deploy's timestamp
    (aware or naive UTC), or None when no deploy has ever run —
    then only Mode B is safe. The input newsroom has already passed
    :func:`verify_newsroom`, and filtering only removes stories, so
    the output is safe by construction; no second gate run is
    needed here.
    """
    stories = newsroom.get("stories") or []
    cutoff = None
    if last_deploy_at is not None:
        cutoff = last_deploy_at
        if cutoff.tzinfo is None:
            cutoff = cutoff.replace(tzinfo=timezone.utc)
    kept: list[dict] = []
    for story in stories:
        mode = (story.get("origin") or {}).get("mode")
        if mode == "B":
            kept.append(story)
            continue
        if mode == "A" and cutoff is not None:
            published = _parse_dt(story.get("published"))
            if published is not None:
                if published.tzinfo is None:
                    published = published.replace(tzinfo=timezone.utc)
                if published < cutoff:
                    kept.append(story)
    authors = newsroom.get("authors") or {}
    used_keys = {story.get("author") for story in kept}
    live = [{"text": story["title"], "at": story["published"],
             "key": i == 0}
            for i, story in enumerate(kept[:_LIVE_UPDATES_MAX])]
    ticker = [{"text": story["title"], "story": story["id"]}
              for story in kept[:_TICKER_MAX]]
    return {
        "authors": {k: v for k, v in authors.items() if k in used_keys},
        "stories": kept,
        "live": live,
        "liveQueued": [],
        "ticker": ticker,
    }
