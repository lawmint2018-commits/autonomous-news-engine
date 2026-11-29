"""Static-site generator implementation (Phase 8).

CLI::

    python -m backend.app.sitegen.build --db <path> --out <dist/>
        [--site-url https://usnews7.com] [--brand USNews7]
        [--images-dir <path>]

Exit 0 on a clean build. Exit 2 when the deploy-time gate fails
(see :func:`verify_published_articles`): a published article that
lacks a full on-site body or a stored HD featured image fails the
build loudly instead of reaching the live site as an excerpt-only
page or a page with no image. The database is migrated first
(idempotent, same pattern as the workers) so a database created
before Phase 8 still builds. Only ``published`` articles are read;
nothing is ever written to the database.

Every build also writes ``404.html`` (a real "article not found"
page in the site's style) so that, once the Cloudflare-side
homepage fallback for unknown paths is removed, unknown article
URLs return a proper 404 page instead of the Cloudflare default.
"""

from __future__ import annotations

import argparse
import html as html_lib
import json
import re
import shutil
import sys
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path

from sqlalchemy.orm import Session

from backend.app.config import PROJECT_ROOT, Settings, load_settings
from backend.app.database import get_engine, get_session
from backend.app.migrate import migrate as run_migrations
from backend.app.models import (
    Article,
    ArticleMetadata,
    ArticleTag,
    Source,
    StoryArticle,
    Tag,
)
from backend.app.services.publishing_engine import featured_image
from backend.app.services.slugify import slugify
from backend.app.security.paths import UnsafePathError, safe_join
from backend.app.security.sanitize import sanitize_html

#: RSS feed size cap (spec section 20).
FEED_MAX_ITEMS = 50

#: Tag-stripping pattern: article bodies are plain text; any markup
#: that slipped in is removed before escaping (never rendered raw).
_TAG_RE = re.compile(r"<[^>]*>")

#: Whitespace collapsing for excerpts / descriptions.
_WS_RE = re.compile(r"\s+")


def esc(value: object) -> str:
    """HTML-escape a value (quotes included)."""
    return html_lib.escape("" if value is None else str(value), quote=True)


def strip_tags(text: str | None) -> str:
    """Remove any HTML tags from text (defensive: bodies are plain
    text, but feed metadata can carry markup)."""
    if not text:
        return ""
    return _TAG_RE.sub("", text)


def clean_text(text: str | None) -> str:
    """Tag-stripped, whitespace-collapsed plain text."""
    return _WS_RE.sub(" ", strip_tags(text)).strip()


def paragraphs_html(text: str | None) -> str:
    """Render plain text as escaped ``<p>`` blocks (blank-line
    separated paragraphs; a single block when no blank lines)."""
    text = strip_tags(text or "")
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    if not blocks:
        return ""
    out = []
    for block in blocks:
        # A block may still contain single newlines: keep them as
        # spaces inside the paragraph (no <br> injection).
        out.append(f"<p>{esc(_WS_RE.sub(' ', block))}</p>")
    return "\n".join(out)


#: A block that is already one allowlisted block element (possibly
#: containing inline elements) — emitted as-is by rich_paragraphs_html.
_BLOCK_ELEMENT_RE = re.compile(
    r"<(p|ul|ol|blockquote|h2|h3)>.*</\1>", re.DOTALL)


def rich_paragraphs_html(text: str | None) -> str:
    """Render feed-origin HTML (excerpts, independent summaries) as
    sanitized HTML (Phase 11).

    The text first goes through :func:`sanitize_html` — only the
    allowlisted tags survive, ``<script>``/``<iframe>``/``<form>``
    and their contents are dropped, ``<a>`` keeps only ``http(s)``
    hrefs — and is then split into paragraphs. A block that is
    already a single allowlisted block element is emitted as-is;
    any other block is wrapped in ``<p>``. Text inside is already
    escaped by the sanitizer, so it is NOT escaped again here
    (double-escaping would corrupt ``&`` and quotes).

    This is used for excerpts/summaries only. Article BODIES keep
    :func:`paragraphs_html` (tag-stripped and escaped, stricter
    than the sanitizer — T8.20 pins the escaped output, including
    ``&lt;script&gt;`` — because bodies are stored plain text).
    """
    cleaned = sanitize_html(text or "")
    blocks = [b.strip() for b in re.split(r"\n\s*\n", cleaned)
              if b.strip()]
    if not blocks:
        return ""
    out = []
    for block in blocks:
        if _BLOCK_ELEMENT_RE.fullmatch(block):
            out.append(block)
        else:
            out.append(f"<p>{block}</p>")
    return "\n".join(out)


def excerpt_of(text: str | None, max_chars: int = 160) -> str:
    """Short plain-text excerpt, cut at a word boundary."""
    text = clean_text(text)
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars - 1].rstrip()
    boundary = cut.rfind(" ")
    if boundary > 0:
        cut = cut[:boundary]
    return cut.rstrip() + "…"


def _fmt_date(dt: datetime | None) -> str | None:
    """Human date, e.g. ``29 November 2026`` (UTC, naive stored)."""
    if dt is None:
        return None
    return dt.strftime("%d %B %Y")


def _iso_date(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.strftime("%Y-%m-%d")


def _iso_dt(dt: datetime | None) -> str | None:
    """ISO-8601 UTC timestamp (``...Z``) for JSON-LD / status JSON."""
    if dt is None:
        return None
    aware = dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    return aware.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _rfc2822(dt: datetime | None) -> str:
    if dt is None:
        dt = datetime.now(timezone.utc).replace(tzinfo=None)
    aware = dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    return format_datetime(aware)


# ---------------------------------------------------------------------------
# CSS (single file, light theme, no external resources)
# ---------------------------------------------------------------------------

CSS = """/* USNews7 — light theme, single stylesheet, no external resources. */
:root { --ink: #1a1a1a; --muted: #5a5a5a; --accent: #e04d1a; --line: #e3e3e3;
  --bg: #ffffff; --soft: #f7f5f2; --card: #ffffff; }
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--ink);
  font-family: Georgia, 'Times New Roman', serif; line-height: 1.6; }
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; }
header.site { border-bottom: 3px solid var(--accent); padding: 18px 20px 12px; }
header.site .brand { font-size: 34px; font-weight: bold; letter-spacing: 0.5px; }
header.site .brand a { color: var(--ink); }
header.site nav { font-family: Arial, Helvetica, sans-serif; font-size: 14px; }
header.site nav a { color: var(--muted); margin-right: 14px; }
main { max-width: 760px; margin: 0 auto; padding: 20px; }
footer.site { border-top: 1px solid var(--line); color: var(--muted);
  font-family: Arial, Helvetica, sans-serif; font-size: 13px;
  padding: 16px 20px; text-align: center; }
h1 { font-size: 32px; line-height: 1.25; margin: 0 0 8px; }
h2 { font-size: 22px; margin: 28px 0 10px; }
.dek { font-size: 18px; color: var(--muted); margin: 0 0 14px; }
.byline { font-family: Arial, Helvetica, sans-serif; font-size: 13px;
  color: var(--muted); margin: 0 0 16px; }
.byline strong { color: var(--ink); }
figure { margin: 0 0 18px; }
figure img { width: 100%; height: auto; display: block; }
figcaption { font-family: Arial, Helvetica, sans-serif; font-size: 13px;
  color: var(--muted); padding-top: 6px; }
.attribution { background: var(--soft); border-left: 3px solid var(--accent);
  padding: 10px 14px; font-family: Arial, Helvetica, sans-serif;
  font-size: 14px; margin: 18px 0; }
.notice { background: var(--soft); border: 1px solid var(--line);
  padding: 12px 14px; font-family: Arial, Helvetica, sans-serif;
  font-size: 14px; margin: 18px 0; }
.notice strong { display: block; margin-bottom: 4px; }
ul.news { list-style: none; padding: 0; margin: 0; }
ul.news li { border-bottom: 1px solid var(--line); padding: 14px 0; }
ul.news h3 { font-size: 20px; margin: 0 0 4px; line-height: 1.35; }
ul.news h3 a { color: var(--ink); }
ul.news h3 a:hover { color: var(--accent); }
ul.news p { margin: 4px 0; color: var(--muted);
  font-family: Arial, Helvetica, sans-serif; font-size: 14px; }
.meta { font-family: Arial, Helvetica, sans-serif; font-size: 13px;
  color: var(--muted); }
.featured { border-bottom: 1px solid var(--line); padding-bottom: 18px;
  margin-bottom: 8px; }
.featured h2 { font-size: 28px; margin: 10px 0 6px; line-height: 1.3; }
.featured h2 a { color: var(--ink); }
.empty { background: var(--soft); border: 1px solid var(--line);
  padding: 24px; text-align: center; color: var(--muted); }
.tags { font-family: Arial, Helvetica, sans-serif; font-size: 13px;
  margin: 18px 0; }
.tags a { margin-right: 8px; }
.related { border-top: 1px solid var(--line); margin-top: 24px; }
"""

# ---------------------------------------------------------------------------
# Page shell
# ---------------------------------------------------------------------------

def _page(title: str, body: str, *, brand: str, site_url: str,
          description: str | None = None, canonical: str | None = None,
          extra_head: str = "") -> str:
    """Full HTML page. All interpolated values must already be escaped
    (or be trusted constants built by this module)."""
    desc_tag = (f'\n<meta name="description" content="{esc(description)}">'
                if description else "")
    canon_tag = (f'\n<link rel="canonical" href="{esc(canonical)}">'
                 if canonical else "")
    return ("<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
            f"<title>{esc(title)}</title>{desc_tag}{canon_tag}\n"
            "<link rel=\"stylesheet\" href=\"/styles.css\">\n"
            f"{extra_head}</head>\n<body>\n"
            f"<header class=\"site\"><div class=\"brand\">"
            f"<a href=\"/\">{esc(brand)}</a></div>\n"
            f"<nav><a href=\"/\">Latest</a></nav></header>\n"
            f"<main>\n{body}\n</main>\n"
            f"<footer class=\"site\">{esc(brand)} — independent news "
            f"aggregation. Articles are attributed to their original "
            f"publishers.</footer>\n</body>\n</html>\n")


# ---------------------------------------------------------------------------
# Data loading (published articles only)
# ---------------------------------------------------------------------------

def _load_published(session: Session, settings: Settings) -> list[dict]:
    """Published articles as plain dicts (detached from the session),
    newest first (publish time, then id — fixed order, deterministic).
    Each dict carries source, metadata, hero image, tags and related
    coverage, all resolved here so rendering is pure string work."""
    rows = (session.query(Article)
            .filter(Article.processing_status == "published")
            .order_by(Article.published_at.desc().nulls_last(),
                      Article.id.desc()).all())
    articles: list[dict] = []
    for article in rows:
        source = session.get(Source, article.source_id)
        metadata = session.query(ArticleMetadata).filter(
            ArticleMetadata.article_id == article.id).first()
        image = featured_image(article, session, settings)
        tag_rows = (session.query(Tag)
                    .join(ArticleTag, ArticleTag.tag_id == Tag.id)
                    .filter(ArticleTag.article_id == article.id)
                    .order_by(Tag.slug.asc()).all())
        related: list[dict] = []
        story_links = session.query(StoryArticle).filter(
            StoryArticle.article_id == article.id).all()
        seen_ids: set[int] = set()
        for link in story_links:
            others = (session.query(StoryArticle)
                      .filter(StoryArticle.story_id == link.story_id,
                              StoryArticle.article_id != article.id)
                      .order_by(StoryArticle.position.asc(),
                                StoryArticle.article_id.asc()).all())
            for other in others:
                if other.article_id in seen_ids:
                    continue
                seen_ids.add(other.article_id)
                peer = session.get(Article, other.article_id)
                if peer is None or peer.processing_status != "published":
                    continue
                related.append({"title": peer.title, "slug": peer.slug,
                                "url": (peer.published_url
                                        or f"/article/{peer.slug}/")})
        related.sort(key=lambda r: r["slug"])
        original_url = article.original_url or article.canonical_url
        articles.append({
            "id": article.id,
            "title": article.title or "",
            "slug": article.slug,
            "mode": article.content_mode,
            "summary": article.summary,
            "body_text": article.body_text,
            "summary_status": (metadata.extra or {}).get("summary_status")
                              if metadata is not None else None,
            "independent_summary": (
                (metadata.extra or {}).get("independent_summary")
                if metadata is not None else None),
            "author": metadata.author if metadata is not None else None,
            "seo_title": metadata.seo_title if metadata is not None else None,
            "seo_description": (metadata.seo_description
                                if metadata is not None else None),
            "published_at": article.published_at,
            "original_published_at": article.original_published_at,
            "modified_at": article.modified_at,
            "discovered_at": article.discovered_at,
            "published_url": article.published_url,
            "original_url": original_url,
            "category": (source.category or "general") if source else "general",
            "source_name": source.name if source else "Unknown source",
            "source_site_url": source.site_url if source else None,
            "image": image,
            "tags": [{"name": t.name, "slug": t.slug} for t in tag_rows],
            "related": related,
        })
    return articles


def _article_page_url(site_url: str, slug: str) -> str:
    return f"{site_url.rstrip('/')}/article/{slug}/"


# ---------------------------------------------------------------------------
# Deploy-time gate (owner order 2026-11-29: permanent system, not a
# one-time fix). Every published article must be readable in full
# on-site AND carry its stored HD image. A build that would publish
# an excerpt-only or imageless article fails loudly instead.
# ---------------------------------------------------------------------------

class SiteGateError(Exception):
    """A published article fails the deploy-time gate. ``offenders``
    is the list of ``{"slug", "mode", "missing"}`` dicts from
    :func:`verify_published_articles`."""


def _word_count(text: str | None) -> int:
    """Words in a body/summary, tags stripped first (summaries may
    carry HTML). Same split-based count as
    ``backend.worker.extractor.word_count`` on plain text."""
    return len(clean_text(text).split())


def verify_published_articles(articles: list[dict], settings: Settings,
                              copied: dict) -> list[dict]:
    """Check every loaded published article against the gate; return
    the offenders (``[]`` when the site is clean).

    ``articles`` are the dicts from :func:`_load_published` AFTER
    the image-copy step, so ``article["image"]`` is None when the
    stored file was missing on disk, and ``copied`` maps each
    stored ``local_path`` to its dist-relative path — an image only
    counts when it was actually copied into dist/.

    * **Body** — Mode A: ``body_text`` with at least
      ``settings.min_word_count`` words. Mode C: ``independent_summary``
      non-empty with at least ``min_word_count`` words. Mode B (or any
      other mode): fails by definition — an excerpt-only article has
      no full body, and the excerpt branch is NOT rendered as a
      fallback; the build fails instead.
    * **Image** — a featured image with ``local_path`` set, measured
      width >= ``settings.hd_min_width`` (1130), and actually copied
      into dist/.

    Each offender is ``{"slug", "mode", "missing"}`` where
    ``missing`` names what is absent (``"body"`` / ``"image"``,
    with the shortfall in parentheses).
    """
    min_words = settings.min_word_count
    hd_min = settings.hd_min_width
    offenders: list[dict] = []
    for article in articles:
        missing: list[str] = []
        mode = article.get("mode")
        if mode == "A":
            words = _word_count(article.get("body_text"))
            if words < min_words:
                missing.append(
                    f"body ({words} words, need {min_words})")
        elif mode == "C":
            summary = article.get("independent_summary")
            words = _word_count(summary)
            if not summary or words < min_words:
                missing.append(
                    f"body (independent summary {words} words, "
                    f"need {min_words})")
        else:
            missing.append(
                f"body (mode {mode or '?'}: excerpt-only, no full body)")
        image = article.get("image")
        if (image is None or not image.get("local_path")
                or (image.get("width") or 0) < hd_min
                or copied.get(image.get("local_path")) is None):
            missing.append(
                f"image (no stored HD featured image, need width "
                f">= {hd_min})")
        if missing:
            offenders.append({"slug": article.get("slug"),
                              "mode": mode, "missing": missing})
    return offenders


def _gate_or_raise(articles: list[dict], settings: Settings,
                   copied: dict) -> None:
    """Run :func:`verify_published_articles` and raise
    :class:`SiteGateError` listing every offender when the site is
    not clean. Called by :func:`build_site` after the image-copy
    step and before any page is written, so a failing build writes
    no pages at all."""
    offenders = verify_published_articles(articles, settings, copied)
    if not offenders:
        return
    lines = [f"SITE GATE FAILED: {len(offenders)} published article(s) "
             "lack a full on-site body and/or a stored HD image:"]
    for offender in offenders:
        lines.append(f" - {offender['slug']} (mode {offender['mode']}): "
                     + "; ".join(offender["missing"]))
    lines.append("Refusing to build: fix or unpublish the article(s) "
                 "above — excerpt-only and imageless articles must "
                 "never reach the live site.")
    raise SiteGateError("\n".join(lines))


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def _json_ld(article: dict, site_url: str, brand: str,
             image_url: str | None) -> str:
    """NewsArticle JSON-LD. Author/dates come only from stored data —
    never invented. ``<`` / ``>`` / ``&`` are unicode-escaped so the
    JSON can never break out of its <script> block."""
    date_published = _iso_dt(article["original_published_at"]
                             or article["published_at"])
    data: dict = {
        "@context": "https://schema.org",
        "@type": "NewsArticle",
        "headline": clean_text(article["title"]),
        "mainEntityOfPage": _article_page_url(site_url, article["slug"]),
        "publisher": {"@type": "Organization", "name": brand,
                      "url": site_url},
    }
    description = (article["seo_description"]
                   or excerpt_of(article["summary"] or article["body_text"]))
    if description:
        data["description"] = description
    if image_url:
        data["image"] = image_url
    if date_published:
        data["datePublished"] = date_published
    if article["modified_at"]:
        data["dateModified"] = _iso_dt(article["modified_at"])
    if article["author"]:
        data["author"] = {"@type": "Person", "name": article["author"]}
    dumped = json.dumps(data, ensure_ascii=False)
    safe = (dumped.replace("<", "\\u003c").replace(">", "\\u003e")
            .replace("&", "\\u0026"))
    return (f"<script type=\"application/ld+json\">\n{safe}\n</script>")


def _image_html(article: dict, out_dir: Path, copied: dict) -> tuple[str, str | None]:
    """Featured-image <figure> + absolute image URL for JSON-LD.
    ``copied`` maps local_path -> dist-relative path of the copied
    file (populated by the caller). Returns ("", None) when the
    article has no usable featured image."""
    image = article["image"]
    if image is None:
        return "", None
    dist_rel = copied.get(image["local_path"])
    if dist_rel is None:
        return "", None
    caption = image["credits"] or article["source_name"]
    # Empty alt: the figcaption below carries the caption, so the
    # headline is not repeated for screen readers / text extraction.
    figure = (f"<figure><img src=\"/{esc(dist_rel)}\" alt=\"\">"
              f"<figcaption>{esc(caption)}</figcaption></figure>")
    return figure, f"/{dist_rel}"


def _render_article(article: dict, *, site_url: str, brand: str,
                    out_dir: Path, copied: dict) -> str:
    """One article page (spec section 19)."""
    figure, image_url = _image_html(article, out_dir, copied)
    canonical = _article_page_url(site_url, article["slug"])
    title = article["title"]
    body_parts: list[str] = [f"<h1>{esc(title)}</h1>"]
    if article["mode"] == "A" and article["summary"]:
        body_parts.append(f"<p class=\"dek\">{esc(article['summary'])}</p>")
    byline: list[str] = []
    if article["author"]:
        byline.append(f"By <strong>{esc(article['author'])}</strong>")
    original_date = _fmt_date(article["original_published_at"])
    if original_date:
        byline.append(f"Originally published {esc(original_date)}")
    elif article["published_at"]:
        byline.append(f"Published {esc(_fmt_date(article['published_at']))}")
    if article["modified_at"]:
        byline.append(f"Updated {esc(_fmt_date(article['modified_at']))}")
    byline.append(f"Category: {esc(article['category'])}")
    if byline:
        body_parts.append(f"<p class=\"byline\">{' · '.join(byline)}</p>")
    if figure:
        body_parts.append(figure)
    body_parts.append(
        "<div class=\"attribution\">Originally published by "
        f"<strong>{esc(article['source_name'])}</strong>. "
        f"<a href=\"{esc(article['original_url'])}\">Read the original</a>"
        "</div>")
    if article["mode"] == "A":
        body_parts.append(paragraphs_html(article["body_text"]))
    elif article["mode"] == "B":
        body_parts.append("<div class=\"notice\"><strong>Excerpt</strong>")
        # Phase 11: the excerpt is feed-origin HTML — render it
        # through the sanitizer, not as escaped plain text.
        body_parts.append(rich_paragraphs_html(article["summary"]))
        body_parts.append(
            "<p>This is a short excerpt only. "
            f"Read the full story at <a href=\"{esc(article['original_url'])}\">"
            f"{esc(article['source_name'])}</a>.</p></div>")
    else:  # Mode C — independent summary, clearly labelled.
        body_parts.append(
            "<div class=\"notice\"><strong>Independent summary</strong>"
            "<p>This summary was written independently by "
            f"{esc(brand)} from the facts of the story. It is not the "
            "publisher's text.</p></div>")
        # Phase 11: the summary is rendered through the sanitizer
        # (same rule as the Mode B excerpt above).
        body_parts.append(rich_paragraphs_html(article["independent_summary"]))
        body_parts.append(
            "<p>See the original reporting at "
            f"<a href=\"{esc(article['original_url'])}\">"
            f"{esc(article['source_name'])}</a>.</p>")
    if article["tags"]:
        tag_links = " ".join(f"#{esc(t['slug'])}" for t in article["tags"])
        body_parts.append(f"<p class=\"tags\">Tags: {tag_links}</p>")
    if article["related"]:
        items = "".join(
            f"<li><a href=\"{esc(r['url'])}\">{esc(r['title'])}</a></li>"
            for r in article["related"])
        body_parts.append(
            f"<div class=\"related\"><h2>Related coverage</h2><ul>{items}</ul></div>")
    description = (article["seo_description"]
                   or excerpt_of(article["summary"] or article["body_text"]))
    return _page(article["seo_title"] or title, "\n".join(body_parts),
                 brand=brand, site_url=site_url,
                 description=description, canonical=canonical,
                 extra_head=_json_ld(article, site_url, brand,
                                     (f"{site_url.rstrip('/')}{image_url}"
                                      if image_url else None)))


def _render_list_items(articles: list[dict], site_url: str) -> str:
    items = []
    for article in articles:
        date = _fmt_date(article["original_published_at"]
                         or article["published_at"])
        desc = excerpt_of(article["summary"] or article["body_text"])
        items.append(
            f"<li><h3><a href=\"/article/{esc(article['slug'])}/\">{esc(article['title'])}</a></h3>"
            f"<p class=\"meta\">{esc(article['source_name'])}"
            + (f" · {esc(date)}" if date else "")
            + f" · {esc(article['mode'])}"
            + (f"</p><p>{esc(desc)}</p>" if desc else "</p>")
            + "</li>")
    return "<ul class=\"news\">\n" + "\n".join(items) + "\n</ul>"


def _render_homepage(articles: list[dict], *, site_url: str,
                     brand: str, out_dir: Path, copied: dict) -> str:
    if not articles:
        body = ("<h1>Latest news</h1>\n"
                "<div class=\"empty\"><p>No articles published yet.</p>"
                "<p>New stories will appear here as soon as they are "
                "collected, checked and published.</p></div>")
        return _page(f"Latest news — {brand}", body,
                     brand=brand, site_url=site_url, canonical=site_url + "/")
    featured = None
    rest = list(articles)
    for article in articles:
        if article["mode"] == "A" and article["image"] is not None:
            featured = article
            rest = [a for a in articles if a["id"] != article["id"]]
            break
    parts = ["<h1>Latest news</h1>"]
    if featured is not None:
        figure, _ = _image_html(featured, out_dir, copied)
        desc = excerpt_of(featured["summary"] or featured["body_text"])
        parts.append("<section class=\"featured\">")
        if figure:
            parts.append(figure)
        parts.append(
            f"<h2><a href=\"/article/{esc(featured['slug'])}/\">{esc(featured['title'])}</a></h2>")
        if desc:
            parts.append(f"<p>{esc(desc)}</p>")
        parts.append(
            f"<p class=\"meta\">{esc(featured['source_name'])}"
            f" · {esc(_fmt_date(featured['original_published_at'] or featured['published_at']) or '')}</p>")
        parts.append("</section>")
    parts.append(_render_list_items(rest, site_url))
    return _page(f"Latest news — {brand}", "\n".join(parts),
                 brand=brand, site_url=site_url, canonical=site_url + "/")


def _render_category(name: str, articles: list[dict], *, site_url: str,
                     brand: str) -> str:
    slug = slugify(name)
    body = (f"<h1>{esc(name.title())}</h1>\n"
            f"<p class=\"meta\">{len(articles)} article(s)</p>\n"
            + _render_list_items(articles, site_url))
    return _page(f"{name.title()} — {brand}", body,
                 brand=brand, site_url=site_url,
                 canonical=f"{site_url.rstrip('/')}/category/{slug}/")


def _render_not_found(*, site_url: str, brand: str) -> str:
    """The 404 page (``dist/404.html``): an article (or any page)
    that does not exist, in the site's existing style. Cloudflare
    Pages serves this file for unknown paths; it is never linked
    from the site itself."""
    body = ("<h1>Page not found</h1>\n"
            "<div class=\"empty\"><p>The article you were looking for "
            "does not exist or has been removed.</p>"
            "<p><a href=\"/\">Read the latest news</a> instead, or "
            "check the address and try again.</p></div>")
    return _page(f"Page not found — {brand}", body,
                 brand=brand, site_url=site_url)


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------

def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _resolve_image_path(local_path: str,
                        images_dir: str | Path | None = None) -> Path:
    """Resolve a stored image path: absolute paths pass through; a
    bare filename resolves under ``images_dir`` when given and the
    file exists there; otherwise repo-relative paths resolve against
    the project root.

    Phase 11: repo-relative resolution goes through the traversal
    guard (:func:`safe_join`) — a stored ``local_path`` that
    escapes the project root raises instead of being read.
    """
    path = Path(local_path)
    if path.is_absolute():
        return path
    if images_dir is not None:
        candidate = Path(images_dir) / path.name
        if candidate.is_file():
            return candidate
    return safe_join(PROJECT_ROOT, path)


def build_site(db_path: str | Path, out_dir: str | Path,
               site_url: str = "https://usnews7.com",
               brand: str = "USNews7",
               images_dir: str | Path | None = None,
               settings: Settings | None = None,
               with_admin: bool = False) -> dict:
    """Generate the whole site from ``db_path`` into ``out_dir``.

    Returns a stats dict (article/page/sitemap/feed counts). The
    database is migrated first (idempotent); only ``published``
    articles are read. Deterministic: same database, byte-identical
    output. With ``with_admin=True`` the Phase 10 admin dashboard
    is also generated into ``out_dir/admin/`` (its pages carry
    generation times, so they are not part of the byte-identical
    guarantee).
    """
    settings = settings or load_settings()
    site_url = (site_url or settings.site_url).rstrip("/")
    db_path = Path(db_path)
    out_dir = Path(out_dir)
    run_migrations(db_path)
    engine = get_engine(settings, db_path=db_path)
    try:
        with get_session(engine) as session:
            articles = _load_published(session, settings)
            total_sources = session.query(Source).count()
            active_sources = session.query(Source).filter(
                Source.is_active.is_(True)).count()
            last_success = session.query(Source.last_success_at).filter(
                Source.last_success_at.is_not(None)).order_by(
                Source.last_success_at.desc()).first()
    finally:
        engine.dispose()

    # Copy the stored hero images actually used (deterministic order).
    copied: dict[str, str] = {}
    images_out = out_dir / "images"
    for article in articles:
        image = article["image"]
        if image is None or image["local_path"] in copied:
            continue
        try:
            src_path = _resolve_image_path(image["local_path"], images_dir)
        except UnsafePathError:
            # A stored path escaping the project root is refused
            # (Phase 11): render without the image, never fail the
            # whole build over one hostile row.
            article["image"] = None
            continue
        if not src_path.is_file():
            # Stored path but no file on disk: render without the
            # image rather than failing the whole build.
            article["image"] = None
            continue
        dest = images_out / src_path.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src_path, dest)
        copied[image["local_path"]] = f"images/{src_path.name}"

    # Deploy-time gate (owner order 2026-11-29): a published article
    # without a full body or a stored HD image fails the build
    # loudly here, before any page is written — it can never reach
    # the live site. Runs on every build, including the deploy
    # workflow's sitegen step (which then fails the run) and the
    # collect cycle's sitegen step (recorded as a failed step).
    _gate_or_raise(articles, settings, copied)

    # Re-resolve the homepage featured pick after any image drop.
    _write(out_dir / "styles.css", CSS)
    _write(out_dir / "index.html",
           _render_homepage(articles, site_url=site_url, brand=brand,
                            out_dir=out_dir, copied=copied))
    pages = 1  # homepage
    for article in articles:
        _write(out_dir / "article" / article["slug"] / "index.html",
               _render_article(article, site_url=site_url, brand=brand,
                               out_dir=out_dir, copied=copied))
        pages += 1

    categories: dict[str, list[dict]] = {}
    for article in articles:
        categories.setdefault(article["category"], []).append(article)
    for name in sorted(categories, key=slugify):
        slug = slugify(name)
        _write(out_dir / "category" / slug / "index.html",
               _render_category(name, categories[name],
                                site_url=site_url, brand=brand))
        pages += 1

    # sitemap.xml — homepage + categories + articles.
    sitemap_urls: list[tuple[str, str | None]] = [
        (site_url + "/", None)]
    for name in sorted(categories, key=slugify):
        sitemap_urls.append(
            (f"{site_url}/category/{slugify(name)}/", None))
    for article in articles:
        lastmod = _iso_date(article["published_at"]
                            or article["original_published_at"]
                            or article["discovered_at"])
        sitemap_urls.append((_article_page_url(site_url, article["slug"]),
                             lastmod))
    sitemap = ("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
               "<urlset xmlns=\"http://www.sitemaps.org/schemas/sitemap/0.9\">\n")
    for url, lastmod in sitemap_urls:
        sitemap += f"  <url><loc>{esc(url)}</loc>"
        if lastmod:
            sitemap += f"<lastmod>{esc(lastmod)}</lastmod>"
        sitemap += "</url>\n"
    sitemap += "</urlset>\n"
    _write(out_dir / "sitemap.xml", sitemap)

    # feed.xml — RSS 2.0, 50 newest published.
    feed_items = articles[:FEED_MAX_ITEMS]
    feed = ("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
            "<rss version=\"2.0\">\n<channel>\n"
            f"<title>{esc(brand)}</title>\n"
            f"<link>{esc(site_url)}</link>\n"
            f"<description>{esc('Latest news from ' + brand)}</description>\n")
    for article in feed_items:
        pub = _rfc2822(article["published_at"]
                       or article["original_published_at"]
                       or article["discovered_at"])
        desc = excerpt_of(article["summary"] or article["body_text"])
        feed += ("<item>\n"
                 f"<title>{esc(article['title'])}</title>\n"
                 f"<link>{esc(_article_page_url(site_url, article['slug']))}</link>\n"
                 f"<guid>{esc(_article_page_url(site_url, article['slug']))}</guid>\n"
                 f"<pubDate>{esc(pub)}</pubDate>\n"
                 + (f"<description>{esc(desc)}</description>\n" if desc else "")
                 + "</item>\n")
    feed += "</channel>\n</rss>\n"
    _write(out_dir / "feed.xml", feed)

    _write(out_dir / "robots.txt",
           "User-agent: *\nAllow: /\n"
           f"Sitemap: {site_url}/sitemap.xml\n")

    # 404.html — a real "article not found" page in the site's
    # style, written on every build. Cloudflare Pages serves
    # dist/404.html for unknown paths once the dashboard-side
    # homepage fallback is removed; until then this file is the
    # correct page waiting for that fix (see the soft-404 note in
    # the deploy workflow header).
    _write(out_dir / "404.html",
           _render_not_found(brand=brand, site_url=site_url))

    last_collection = None
    if last_success is not None and last_success[0] is not None:
        last_collection = _iso_dt(last_success[0])
    status = {
        "brand": brand,
        "site_url": site_url,
        "total_sources": total_sources,
        "active_sources": active_sources,
        "published_articles": len(articles),
        "last_collection_time": last_collection,
    }
    _write(out_dir / "api" / "status.json",
           json.dumps(status, indent=2, sort_keys=True) + "\n")

    admin_stats = None
    if with_admin:
        # Lazy import: dashboard.py imports this module, so a
        # top-level import would be circular.
        from backend.app.sitegen.dashboard import build_admin
        admin_stats = build_admin(db_path, out_dir, site_url=site_url,
                                  brand=brand, settings=settings)

    return {"articles": len(articles),
            "pages": pages,
            "categories": sorted(categories, key=slugify),
            "sitemap_entries": len(sitemap_urls),
            "feed_items": len(feed_items),
            "images_copied": len(copied),
            "admin_pages": (len(admin_stats["pages"])
                            if admin_stats is not None else 0),
            "out_dir": str(out_dir)}


def main(argv: list[str] | None = None) -> int:
    """``python -m backend.app.sitegen.build --db <path> --out <dist/>
    [--site-url ...] [--brand ...] [--images-dir ...]``. Exit 0 on a
    clean build; exit 2 when the deploy-time gate fails (a published
    article lacks a full body or a stored HD image — the error names
    every offender); prints the build stats as JSON."""
    parser = argparse.ArgumentParser(
        description="Generate the USNews7 static site (Phase 8).")
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite DB path (default: ANE_DB_PATH / data/ane.db)")
    parser.add_argument("--out", type=Path, default=None,
                        help="Output directory (default: ANE_DIST_DIR / dist)")
    parser.add_argument("--site-url", default="https://usnews7.com",
                        help="Canonical site URL (default: https://usnews7.com)")
    parser.add_argument("--brand", default="USNews7",
                        help="Brand name (default: USNews7)")
    parser.add_argument("--images-dir", type=Path, default=None,
                        help="Image store dir (default: ANE_IMAGES_DIR / storage/images)")
    parser.add_argument("--with-admin", action="store_true",
                        help="Also generate the admin dashboard into "
                             "<out>/admin/ (Phase 10)")
    args = parser.parse_args(argv)
    settings = load_settings()
    db_path = args.db or settings.db_path
    out_dir = args.out or settings.dist_dir
    try:
        stats = build_site(db_path, out_dir, site_url=args.site_url,
                           brand=args.brand, images_dir=args.images_dir,
                           settings=settings, with_admin=args.with_admin)
    except SiteGateError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(stats, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
