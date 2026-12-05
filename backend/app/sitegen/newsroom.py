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
  the Mode C independent summary, the Mode R rewrite (our own
  original wording, never the source's text), or the Mode B feed
  excerpt (one paragraph).
* ``summary`` (key points) is verbatim first sentences lifted from
  the real text — never paraphrased, never synthesized.
* ``author`` is always the USNews7 newsroom. NO-SOURCE-MENTION
  RULE (owner, 2026-11-30): no source name, logo, byline or link
  appears anywhere in this JSON — no "Original publisher", no
  "Originally published by", no link-out, no ``origin`` object.
  The source is used only internally (monitoring, fetching,
  dedup). The one exception is a photo credit naming the photo's
  own author/licence (Wikimedia Commons), which is not a
  news-source mention. Kept headlines are also exempt from the
  scan: the rewrite keeps the source title exactly as published,
  so a headline that itself names a publisher as its subject
  (e.g. "BBC Sound of 2027") keeps that word; it is a headline,
  not attribution. Mode B excerpts are the publisher's own words
  and are cleared by the rewrite backfill, not by failing the
  build (which would halt the live sync).
* ``image`` is the article's real stored photo (``/images/<hash>.jpg``)
  and ``imageThumb`` its stored thumbnail variant when one was copied
  (with the thumbnail's MEASURED width — width descriptors are never
  guessed). Mode R stored images are served from the repo's raw
  file host (``raw.githubusercontent.com``) so a rewrite upgraded
  in a collect cycle renders live without waiting for the next
  batched Pages deploy; the file is also copied into dist/ at
  deploy time.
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
from backend.app.services.major import is_major
from backend.app.services.rewrite import (
    SOURCE_MENTION_PATTERNS,
    split_rewrite,
)
from backend.app.services.source_scrub import (
    split_sentences as _split_sentences,
)

#: Raw file host for Mode R stored images (the collect workflow
#: commits storage/images, so a rewrite image is live on the raw
#: host within one cycle — no deploy wait).
RAW_IMAGES_BASE = (
    "https://raw.githubusercontent.com/lawmint2018-commits/"
    "autonomous-news-engine/main/")

#: The single author every story carries (no-source-mention rule).
NEWSROOM_AUTHOR_KEY = "usnews7-newsroom"
NEWSROOM_AUTHOR = {
    "name": "USNews7 Newsroom",
    "role": "Newsroom",
    "bio": "Written by the USNews7 newsroom.",
}

#: The opinion author (owner order 2026-12-05): the daily opinion
#: pieces are bylined with the owner's name, Nadeem. News stories
#: stay with the newsroom author (no-source-mention rule).
NADEEM_AUTHOR_KEY = "nadeem"
NADEEM_AUTHOR = {
    "name": "Nadeem",
    "role": "Opinion",
    "bio": "Opinion by Nadeem.",
}


def author_key_for(article: dict) -> str:
    """The newsroom author key for one article dict: the Nadeem key
    when the article's stored metadata author is Nadeem (daily
    opinion pieces), else the newsroom key."""
    return (NADEEM_AUTHOR_KEY
            if (article.get("author") or "").strip() == "Nadeem"
            else NEWSROOM_AUTHOR_KEY)


def author_name_for(article: dict) -> str:
    """The display name for one article dict's author."""
    if (article.get("author") or "").strip() == "Nadeem":
        return NADEEM_AUTHOR["name"]
    return NEWSROOM_AUTHOR["name"]

#: Source-mention scan (word-boundary, case-insensitive) for the
#: public-JSON gate. Mode A bodies are verbatim public-domain text
#: and are exempt; every other shipped field is scanned. The list
#: mirrors ``SOURCE_MENTION_PATTERNS`` (see
#: ``backend/app/services/source_scrub.py``) — deliberately no
#: bare "guardian" (common noun), "fox", "sky", "ap", "dw", "the
#: independent" or "the conversation"; a capital-G "Guardian" is
#: caught by the case-sensitive ``_SOURCE_SCAN_GUARDIAN_RE`` below.
_SOURCE_SCAN_RE = re.compile(
    r"\b(?:bbc|cnn|al jazeera|aljazeera|the guardian|guardian news"
    r"|guardian us|guardian view|guardian australia|guardian uk"
    r"|associated press|ap news|ap archive|reuters|fox news"
    r"|al jazeera english|dw news|new york times|washington post"
    r"|nbc|cbs|abc news|sky news|france 24|euronews|npr|bloomberg"
    r"|politico|axios|huffpost|usa today|financial times"
    r"|wall street journal|wsj|the hill|channel 4|cnbc"
    r"|the conversation weekly|the conversation uk)\b"
    r"|originally published|read the full story",
    re.IGNORECASE)

#: Case-sensitive "Guardian" (the newspaper). Lowercase
#: "guardian" is a common noun ("their parent or guardian would
#: refuse") and must not exclude a story.
_SOURCE_SCAN_GUARDIAN_RE = re.compile(r"\bGuardian\b")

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
    "ai": "ai",
    "artificial intelligence": "ai",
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
#: Unguarded sentence boundary (kept for callers that reference
#: it). Splitting must use :func:`_split_sentences` instead —
#: the bare regex cut "Earth planning date: Friday, Dec. 4,
#: 2026" after "Dec." (Phase 8 round 3).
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
    # Guarded split (Phase 8 round 3): the bare _SENT_RE cut
    # "Earth planning date: Friday, Dec. 4, 2026" after "Dec.",
    # so the dek came out as the fragment "…Dec.".
    for part in _split_sentences(text):
        sentence = part.strip()
        if 20 <= len(sentence) <= 300:
            return sentence
    return None


#: A feed date line ("Friday, November 20, 2026"): weekday, month,
#: day, year. Mode A bodies open with one after the title line.
_DATE_LINE_RE = re.compile(
    r"^(Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*,?\s+"
    r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+"
    r"\d{1,2},?\s+\d{4}\s*$", re.IGNORECASE)


def _norm_line(line: str) -> str:
    """Line comparison, insensitive to case, quotes/apostrophes
    and trailing punctuation (mirrors ``rewrite._norm_title_line``:
    the feed echoes the title with straight quotes while the
    stored title uses curly ones)."""
    return "".join(ch for ch in line.lower()
                   if ch.isalnum() or ch.isspace()).strip()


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
    paragraph. Mode R: the rewrite (``rewrite_text``) — blank-line
    separated paragraphs, short lines become subheads (see
    ``rewrite.split_rewrite``). Any other mode has no full body:
    empty blocks (the gate refuses such an article before this is
    ever shipped).
    """
    mode = article.get("mode")
    if mode == "A":
        # Tag-stripped plain text: bodies are stored plain text, but
        # feed metadata can carry markup (the old renderer escaped
        # it at render time; the JSON carries plain text instead).
        paragraphs = [_plain(line) for line in
                      (article.get("body_text") or "").splitlines()]
        paragraphs = [para for para in paragraphs if para]
        # Audit fix (2026-12-03, item 5): Mode A bodies open with
        # feed boilerplate — the title line (sometimes twice), a
        # date line, and the summary/dek repeated as a paragraph.
        # Those lines are NOT body content: they repeat the title,
        # the date and the dek, which already render in their own
        # places above the body, and they poison the Key points
        # (which lift the first sentences of the first paragraphs)
        # and the Fix-4 dedup (which can strip a dek prefix and
        # leave a fragment). Drop them, but ONLY from the leading
        # position — a title or date repeated mid-body is content.
        # A "## " line is an editorial subhead marker (inserted by
        # a repair script, never by a feed): it becomes a subhead
        # dict, which is what makes Q&A/FAQPage fire for Mode A.
        title_norm = _norm_line(article.get("title") or "")
        dek_norm = _norm_line(article.get("summary") or "")
        blocks: list = []
        sections_a: list[tuple[str | None, list[str]]] = []
        current_a: tuple[str | None, list[str]] = (None, [])
        sections_a.append(current_a)
        leading = True
        for para in paragraphs:
            if leading:
                norm = _norm_line(para)
                if (title_norm and norm == title_norm) or \
                        _DATE_LINE_RE.match(para) or \
                        (dek_norm and norm == dek_norm):
                    continue
                leading = False
            if para.startswith("## "):
                heading = para[3:].strip().rstrip(".")
                if heading:
                    blocks.append({"type": "h", "text": heading})
                    current_a = (heading, [])
                    sections_a.append(current_a)
                continue
            blocks.append(para)
            current_a[1].append(para)
        return blocks, sections_a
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
    if mode == "R":
        blocks = split_rewrite(article.get("rewrite_text") or "",
                               title=article.get("title"))
        paras = [b for b in blocks if isinstance(b, str)]
        return blocks, [(None, paras)]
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
    body and a stored HD image, Mode R a rewrite of at least
    ``min_word_count`` words with a stored real photo (Phase 26:
    no hotlink ships, ever). Mode B excerpts never ship (owner
    order 2026-12-01: nothing short stays on the site). This
    function only transforms, it never invents — and it never
    emits a source name, link or byline anywhere.
    """
    thumb_widths = thumb_widths or {}
    # The authors map carries only the authors actually used by a
    # story (the newsroom author always; Nadeem only when an
    # opinion is present) — tests assert the exact map, and the SPA
    # resolves each story's author key against this map.
    authors: dict[str, dict] = {NEWSROOM_AUTHOR_KEY: dict(NEWSROOM_AUTHOR)}
    stories: list[dict] = []
    for article in articles:
        published = _iso_z(article.get("original_published_at")
                           or article.get("published_at")
                           or article.get("discovered_at"))
        if published is None:
            continue
        # Register the story's author in the map (Nadeem only when
        # an opinion is actually present).
        if author_key_for(article) == NADEEM_AUTHOR_KEY:
            authors[NADEEM_AUTHOR_KEY] = dict(NADEEM_AUTHOR)
        mode = article.get("mode")
        blocks, sections = _split_body(article)
        body_words = sum(_words(block) for block in blocks
                         if isinstance(block, str))
        image = article.get("image") or {}
        if mode == "B":
            # Mode B: the image is the publisher's remote feed image
            # (hotlinked, never stored) when the feed supplied one,
            # or there is none. No local file, no thumbnail, no
            # measured width, no credit naming the source.
            image_url = article.get("feed_image_url") or None
            thumb_url = None
            thumb_width = None
            image_width = None
            image_height = None
            image_credits = None
        elif mode == "R":
            # Mode R: stored rewrite image served from the repo's
            # raw host (live within one cycle, no deploy wait).
            # Phase 26 (owner order 2026-12-01): NO hotlink ships,
            # ever — the feed fallback is downloaded and stored,
            # so a remote feed image URL here is a legacy row and
            # is ignored (the gates refuse it before the build).
            # Credit is the photo's own author/licence — never a
            # news source, never an AI illustration.
            image_credits = article.get("rewrite_image_credit")
            local_path = image.get("local_path")
            if local_path:
                image_url = RAW_IMAGES_BASE + local_path
                thumb_url = None
                thumb_width = None
                image_width = image.get("width")
                # Design audit 2026-12-03 (L-19): the measured height
                # travels with the width so static cards can emit
                # width/height attributes (never guessed).
                image_height = image.get("height")
                # Phase 26b (live 2026-12-01): the thumb is served
                # from the repo raw host, like the main image — NOT
                # a relative /images/ URL. The frontend renders the
                # thumb as the 400w srcset candidate for every list
                # (Latest rail, section lists); a relative URL only
                # resolves after the next deploy, so the lists
                # showed grey boxes until the deploy landed while
                # the article page (which picks the raw-host main
                # image) loaded fine. The thumb file is committed
                # with the newsroom, so the raw-host URL resolves
                # the moment the cycle pushes. The copied /
                # thumb_widths gate still applies: a thumb is only
                # listed when it exists on disk and was measured.
                thumb_lp = _thumb_local_path(local_path)
                thumb_rel = copied.get(thumb_lp)
                width = thumb_widths.get(thumb_lp)
                if thumb_rel and width:
                    thumb_url = RAW_IMAGES_BASE + thumb_lp
                    thumb_width = width
            else:
                image_url = None
                thumb_url = None
                thumb_width = None
                image_width = None
                image_height = None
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
            image_height = image.get("height")
            image_credits = image.get("credits")
        # The dek is our own words for a rewrite: the first sentence
        # of the rewrite body. The feed summary is the publisher's
        # own excerpt - using it as a Mode R dek shipped a source
        # mention ('tells CNN...') into the JSON and failed the
        # deploy gate (article 574, 2026-11-30). Mode B keeps the
        # summary as its dek: the excerpt IS its shipped text.
        if mode == "R":
            first = next((b for b in blocks if isinstance(b, str)), None)
            dek = _first_sentence(first) or ""
        else:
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
        # "Major" is the homepage rule (owner order 2026-11-30):
        # a news section and not commerce. The frontend shows only
        # major stories in every homepage slot; section pages keep
        # the full flow (major and minor alike).
        major = is_major(article.get("title"), classified["section"],
                         classified["topics"],
                         article.get("original_url"))
        stories.append({
            "id": article.get("slug"),
            "section": classified["section"],
            "topics": classified["topics"],
            "major": major,
            "title": _plain(article.get("title")),
            "dek": dek,
            "author": author_key_for(article),
            "author_name": author_name_for(article),
            "mode": mode,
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
            "imageHeight": image_height,
            "thumbWidth": thumb_width,
            "imageAlt": (_plain(article.get("image_alt"))
                         or _plain(article.get("title"))),
            "imageCredit": image_credits,
            "live": False,
        })
    # Live updates and the ticker are homepage slots too, so they
    # carry major stories only (owner order 2026-11-30). The
    # fallback to all stories only fires if a cycle somehow shipped
    # zero major stories at all.
    major_stories = [s for s in stories if s["major"]] or stories
    live = [{"text": story["title"], "at": story["published"],
             "story": story["id"], "key": i == 0}
            for i, story in enumerate(major_stories[:_LIVE_UPDATES_MAX])]
    ticker = [{"text": story["title"], "story": story["id"]}
              for story in major_stories[:_TICKER_MAX]]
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
      Mode C summary >= ``min_word_count`` words; Mode B excerpts
      do NOT ship — a Mode B story must carry its rewritten full
      form (owner order 2026-12-01); Mode R a rewrite
      >= ``min_word_count`` words);
    * every story's image meets its mode's bar (Mode A/C a stored HD
      image actually copied into dist/; Mode B the publisher's
      remote feed image when the feed supplied one, or none; Mode R
      a stored rewrite image served from the repo raw host with
      measured width >= 700 — Phase 26: no hotlink ships, ever);
    * every story has a real title, dek and parsable publication
      date;
    * every story's ``topics`` is a list of known war/conflict
      topic ids (possibly empty);
    * no sample/fictional strings anywhere in the JSON, and no
      ``markets`` key or per-story ``reads`` key (invented data must
      never be reintroduced);
    * NO SOURCE MENTION anywhere in the shipped JSON: no publisher
      name in any title, dek, key point, rewrite body or photo
      credit, no ``origin`` object, no per-story ``source`` key.
      (Mode A bodies are verbatim public-domain text and are exempt
      from the body scan; everything else is scanned.)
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
            # An excerpt is not a body (owner order 2026-12-01):
            # a Mode B story ships only as its rewritten full form.
            if body_words < min_words:
                missing.append(
                    f"body (Mode B excerpt: rewrite required, "
                    f"{body_words} words, need {min_words})")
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
        elif mode == "R":
            # Phase 26: no hotlink ships — a Mode R image must be
            # a stored file served from the repo raw host, width
            # >= 700 (700 for the feed fallback — Guardian's
            # signed images are 700x560 and cannot be enlarged;
            # Commons/Openverse are >= 1000). A remote
            # non-raw-host URL is a legacy hotlink: an offender.
            if image_url and image_url.startswith(RAW_IMAGES_BASE):
                if image_width < 700:
                    missing.append(
                        f"image (Mode R stored image width "
                        f"{image_width}, need >= 700)")
            elif image_url and image_url.startswith(
                    ("http://", "https://")):
                missing.append("image (Mode R image is not stored)")
            else:
                missing.append("image (Mode R has no image URL)")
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
        if "origin" in story or "source" in story:
            missing.append("origin/source key (no-source-mention rule)")
        # No-source-mention scan. What we control is scanned hard:
        # the photo credit, and — for Mode R — the rewrite body,
        # key points and dek (our own words). Mode B excerpts no
        # longer ship at all (the deploy-time gate refuses them),
        # so they are not hard-failed here; kept titles are the
        # publisher's own words and are cleared by the source-name
        # scrub at publish (see ``source_scrub``). Mode A bodies
        # are verbatim public-domain text and are exempt from the
        # body scan.
        scanned_parts = [story.get("imageCredit") or ""]
        if mode == "R":
            scanned_parts += [
                story.get("dek") or "",
                *[s for s in (story.get("summary") or [])
                  if isinstance(s, str)],
                *[b for b in (story.get("body") or [])
                  if isinstance(b, str)],
            ]
        hit = (_SOURCE_SCAN_RE.search(" ".join(scanned_parts))
               or _SOURCE_SCAN_GUARDIAN_RE.search(
                   " ".join(scanned_parts)))
        if hit:
            missing.append(
                f"source mention in shipped JSON: {hit.group(0)!r}")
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
    # Authors: scan for a publisher name re-entering through the
    # authors map (the map itself is the single newsroom author).
    authors = newsroom.get("authors") or {}
    authors_dump = json.dumps(authors, ensure_ascii=False)
    if (_SOURCE_SCAN_RE.search(authors_dump)
            or _SOURCE_SCAN_GUARDIAN_RE.search(authors_dump)):
        offenders.append(
            {"slug": "(newsroom)",
             "missing": ["source mention in authors map"]})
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
    * Mode R — always safe. A stored rewrite image is served from
      the repo's raw host (committed by the same cycle that
      upgraded the story); Phase 26: the feed fallback is stored
      too, never hotlinked — nothing it needs waits on a deploy.
    * Mode A — safe only when published before the last deploy
      (``published`` < ``last_deploy_at``). Its stored image was in
      storage/images at deploy time, so it is in the live dist/; a
      Mode A story published after the last deploy is held back
      until the next deploy puts its image on the live site —
      otherwise the live file would point at an image that 404s.
    * Mode C never publishes, so it never appears here.

    ``last_deploy_at`` is the last successful deploy's timestamp
    (aware or naive UTC), or None when no deploy has ever run —
    then only Mode B and Mode R are safe. The input newsroom has already passed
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
        mode = story.get("mode") or (story.get("origin") or {}).get("mode")
        if mode in ("B", "R"):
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
    # Live updates and the ticker are homepage slots too, so they
    # carry major stories only (owner order 2026-11-30) — same rule
    # as build_newsroom; this fast path recomputes them, so the
    # filter has to live here as well. A story from an older JSON
    # without the flag counts as major.
    major_kept = [s for s in kept if s.get("major", True)] or kept
    live = [{"text": story["title"], "at": story["published"],
             "story": story["id"], "key": i == 0}
            for i, story in enumerate(major_kept[:_LIVE_UPDATES_MAX])]
    ticker = [{"text": story["title"], "story": story["id"]}
              for story in major_kept[:_TICKER_MAX]]
    return {
        "authors": {k: v for k, v in authors.items() if k in used_keys},
        "stories": kept,
        "live": live,
        "liveQueued": [],
        "ticker": ticker,
    }
