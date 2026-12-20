"""Static-site generator implementation (Phase 8; React frontend in
Phase 15).

CLI::

    python -m backend.app.sitegen.build --db <path> --out <dist/>
        [--site-url https://usnews7.com] [--brand USNews7]
        [--images-dir <path>]

Exit 0 on a clean build. Exit 2 when a gate fails (see
:func:`verify_published_articles` and
:func:`backend.app.sitegen.newsroom.verify_newsroom`): a published
article that lacks a full on-site body or a stored HD featured image
fails the build loudly instead of reaching the live site as an
excerpt-only page or a page with no image. The database is migrated
first (idempotent, same pattern as the workers) so a database created
before Phase 8 still builds. Only ``published`` articles are read;
nothing is ever written to the database.

What a build writes (Phase 15 — the site's frontend is the React
app in ``frontend/``; this module generates only the data and the
small static files the app cannot):

* ``index.html`` — a real pre-rendered homepage (Phase 40, E3):
  the shared masthead (two-line menu), the lead story as a feature
  card and the latest major stories as a card grid, every title
  linked to its static article page, and the shared footer — so a
  no-JS fetch (or a crawler) sees the stories and links in the raw
  HTML instead of the empty Vite shell. The page still carries the
  SPA bundle (see ``--vite-dist``): with JS, React's ``createRoot``
  clears ``#root`` on first render (React docs) and the app takes
  over from the same ``newsroom.json`` data. The deploy workflow
  re-generates this file AFTER merging the Vite build (which
  overwrites ``index.html`` with the shell) — see
  ``--homepage-only``.
* ``data/newsroom.json`` — every published article as a story for the
  React app (see :mod:`backend.app.sitegen.newsroom`). The app's
  assets are built by Vite and merged into the deploy by the deploy
  workflow; this module does NOT write a stylesheet (static pages
  are self-contained, inline styles only).
* ``article/<slug>/index.html`` — a real static article page
  (Phase 8, restored 2026-12-01 as the P0 indexing fix): the full
  on-site body, hero image, publish date, self-canonical,
  NewsArticle JSON-LD and Open Graph tags, so crawlers can index
  the article at its own URL. It also links back to the homepage
  and to the SPA story route (``/#story-<slug>``) for readers.
  Phase 30 (E4/E5/W2): the ``<title>`` carries the FULL headline
  (never truncated), the page links 3–5 related stories plus its
  section page, carries a breadcrumb, and adds Twitter Card tags.
* ``<section>/index.html`` and ``topic/<slug>/index.html`` —
  real static section / war-topic pages (Phase 30, E6): the plain
  ``/world``, ``/us``, ... and ``/topic/iran-vs-america`` ...
  URLs were 404s (SPA hash anchors) and Google refused to index
  them (2026-12-02). Each page lists its section's / topic's
  stories with links to the static article pages, self-canonical,
  title + meta description, and is listed in ``sitemap.xml``.
* ``category/<slug>/index.html`` and ``topic/<id>/index.html`` —
  tiny redirect pages sending the reader of an old
  ``/category/<slug>/`` / ``/topic/<id>/`` URL to the matching SPA
  section / topic.
* ``images/<hash>.jpg`` (+ ``<hash>-thumb.jpg`` when one exists) —
  the stored hero photos actually used.
* ``sitemap.xml`` (homepage + article URLs), ``news-sitemap.xml``
  (Google News sitemap: full articles from the last 2 days only,
  max 1000 URLs, no commerce stories), ``feed.xml`` (RSS 2.0,
  50 newest), ``robots.txt``, ``api/status.json``.
* ``404.html`` — a real "page not found" page in the site's style,
  self-contained (no stylesheet dependency). Cloudflare Pages serves
  it for unknown paths once the dashboard-side homepage fallback is
  removed; until then this file is the correct page waiting for that
  fix (see the soft-404 note in the deploy workflow header).
"""

from __future__ import annotations

import argparse
import html as html_lib
import json
import re
import shutil
import sys
import zlib
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path

from sqlalchemy import func
from sqlalchemy.orm import Session

from PIL import Image as PILImage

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
from backend.app.services.major import is_commerce
from backend.app.services.publishing_engine import featured_image
from backend.app.services.slugify import slugify
from backend.app.security.paths import UnsafePathError, safe_join
from backend.app.security.sanitize import sanitize_html
from backend.app.sitegen.newsroom import (
    RAW_IMAGES_BASE,
    author_name_for,
    build_live_newsroom,
    build_newsroom,
    map_section,
    verify_newsroom,
)

#: RSS feed size cap (spec section 20).
FEED_MAX_ITEMS = 50

#: Google News sitemap size cap (Google News sitemap spec: at most
#: 1,000 URLs per news sitemap).
NEWS_SITEMAP_MAX_URLS = 1000

#: Google News sitemaps carry only articles published in the last
#: two days (Google News sitemap spec) — older URLs are dropped.
NEWS_SITEMAP_MAX_AGE_DAYS = 2

#: Tag-stripping pattern: article bodies are plain text; any markup
#: that slipped in is removed before escaping (never rendered raw).
_TAG_RE = re.compile(r"<[^>]*>")

#: Whitespace collapsing for excerpts / descriptions.
_WS_RE = re.compile(r"\s+")


#: Owner/editor identity (owner order 2026-12-07). One named
#: person only; do not invent other editors or staff.
SITE_OWNER_NAME = "Nadeem Tanwari"
SITE_CONTACT_EMAIL = "lawmint2018@gmail.com"
#: Cloudflare Email Obfuscation rewrites mailto links to
#: /cdn-cgi/l/email-protection, which crawlers (Ahrefs, 2026-12-09:
#: 2,786 pages) report as a broken internal link. The email_off
#: comments tell Cloudflare to leave our contact link alone.
CONTACT_EMAIL_LINK = (
    "<!--email_off-->"
    f'<a href="mailto:{SITE_CONTACT_EMAIL}">{SITE_CONTACT_EMAIL}</a>'
    "<!--/email_off-->"
)

#: Section id -> (display label, blurb), mirroring
#: ``frontend/src/data/sections.js`` (BBC menu order). Used for the
#: static section pages (Phase 30, E6) and the article-page
#: breadcrumb / kicker link (Phase 30, E5). The blurbs are the
#: site's own words, reused verbatim for the section pages' meta
#: descriptions — never invented.
SECTION_INFO: dict[str, tuple[str, str]] = {
    "world": ("World",
              "Borders, journeys and news from every continent."),
    "us": ("U.S.", "Cities, states and the people shaping them."),
    "politics": ("Politics",
                 "Power, elections and the people who hold it."),
    "business": ("Business",
                 "Money, work and the companies changing both."),
    "tech": ("Tech", "The machines we build, and what they do back."),
    "ai": ("AI", "Artificial intelligence — the models, the makers "
           "and what comes next."),
    "science": ("Science", "Discoveries, measured carefully."),
    "health": ("Health", "Medicine, bodies and how we stay well."),
    "sports": ("Sports", "Games, players and the scores that matter."),
    "culture": ("Culture",
                "Books, buildings, museums and how we spend our time."),
    "opinion": ("Opinion", "Arguments worth having."),
}

#: Section ids in menu order (same order as SECTION_INFO above).
SECTION_ORDER = tuple(SECTION_INFO)

#: Language switcher (owner order, Dec 5 ~10:47 PKT): the top 30
#: languages by total speakers worldwide (Ethnologue 2026) — the
#: same list as ``frontend/src/lib/languages.ts`` (keep the two in
#: sync). (code, English name, native name). Ordered by total
#: speakers: the owner's 25 named languages plus the next 5 by
#: count (Hausa, Punjabi, Tagalog, Korean, Persian).
LANGUAGES = [
    ("en", "English", "English"),
    ("zh-CN", "Mandarin Chinese", "中文"),
    ("hi", "Hindi", "हिन्दी"),
    ("es", "Spanish", "Español"),
    ("ar", "Arabic", "العربية"),
    ("fr", "French", "Français"),
    ("bn", "Bengali", "বাংলা"),
    ("pt", "Portuguese", "Português"),
    ("id", "Indonesian", "Bahasa Indonesia"),
    ("ur", "Urdu", "اردو"),
    ("ru", "Russian", "Русский"),
    ("de", "German", "Deutsch"),
    ("ja", "Japanese", "日本語"),
    ("mr", "Marathi", "मराठी"),
    ("te", "Telugu", "తెలుగు"),
    ("ha", "Hausa", "Hausa"),
    ("tr", "Turkish", "Türkçe"),
    ("pa", "Punjabi", "ਪੰਜਾਬੀ"),
    ("tl", "Tagalog", "Tagalog"),
    ("ta", "Tamil", "தமிழ்"),
    ("vi", "Vietnamese", "Tiếng Việt"),
    ("ko", "Korean", "한국어"),
    ("fa", "Persian", "فارسی"),
    ("th", "Thai", "ไทย"),
    ("it", "Italian", "Italiano"),
    ("gu", "Gujarati", "ગુજરાતી"),
    ("kn", "Kannada", "ಕನ್ನಡ"),
    ("pl", "Polish", "Polski"),
    ("uk", "Ukrainian", "Українська"),
    ("ml", "Malayalam", "മലയാളം"),
]


def _lang_select_html(compact: bool = False) -> str:
    """The language-switcher <select> (top 30 languages) for the
    static header. A native <select>: it works on desktop and
    mobile, is keyboard-accessible, and cannot clip or overlap
    anything. The value is set on load by the ``usn7Lang`` script
    (below) from the URL's ``_x_tr_tl`` param, or 'en'. On change
    it navigates to Google Translate's proxy for the current page
    (see ``frontend/src/lib/languages.ts`` for why the proxy, not
    the dead Google widget or GTranslate free). ``compact`` is the
    topbar variant: the select has a fixed narrow width (the closed
    display shows the current language's native name; the opened
    list shows all 30), so it fits the topbar's tight right cell
    without squeezing the war nav row off the page."""
    opts = "".join(
        f"<option value=\"{code}\">{esc(native)}</option>"
        for code, _name, native in LANGUAGES)
    globe = ("<svg width=\"16\" height=\"16\" viewBox=\"0 0 24 24\" "
             "fill=\"none\" stroke=\"currentColor\" stroke-width=\"2\" "
             "stroke-linecap=\"round\" stroke-linejoin=\"round\" "
             "aria-hidden=\"true\"><circle cx=\"12\" cy=\"12\" r=\"10\"/>"
             "<path d=\"M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20\"/>"
             "<path d=\"M2 12h20\"/></svg>")
    cls = "lang-select compact" if compact else "lang-select"
    # The onchange builds the target URL from the current
    # location: English -> usnews7.com, anything else -> Google's
    # translate.goog proxy for the same path (and hash, so an SPA
    # route survives). ``&amp;`` is the HTML-escaped ``&`` the
    # browser decodes before the handler runs.
    nav = ("var c=this.value,u=new URL(location.href);"
           "location.href=c==='en'"
           "?('https://usnews7.com'+u.pathname+u.hash)"
           ":('https://usnews7-com.translate.goog'+u.pathname"
           "+'?_x_tr_sl=en&amp;_x_tr_tl='+c"
           "+'&amp;_x_tr_hl='+c+u.hash)")
    return (f"<label class=\"{cls}\" aria-label=\"Language\">"
            f"{globe}"
            f"<select aria-label=\"Language\" "
            f"onchange=\"{nav}\">{opts}</select></label>")


#: No <script> tag for the switcher (owner order, Dec 5): the
#: static pages pin exact <script> counts (self-contained 404,
#: no-JS article pages, script-free pre-rendered homepage), so the
#: select navigates via a tiny inline onchange that builds the
#: proxy URL from the current location — the same logic as
#: ``frontend/src/lib/languages.ts``. Option values stay language
#: codes; the handler redirects to usnews7.com for English and to
#: Google's translate.goog proxy otherwise. The select defaults
#: to English (the pre-rendered page's language); it does not
#: reflect the current language on a translated page (that would
#: need a script).

#: CWV: story photos are served from GitHub raw / Wikimedia;
#: preconnecting saves DNS+TLS time on the LCP image.
IMAGE_PRECONNECT = (
    '<link rel="preconnect" href="https://raw.githubusercontent.com" crossorigin>'
    '<link rel="preconnect" href="https://upload.wikimedia.org" crossorigin>')

#: Static topic-page URL slug -> (classifier topic id, display
#: label, blurb), mirroring ``frontend/src/data/sections.js``
#: TOPICS. The URL slug is the LABEL slugified
#: (``iran-vs-america``), NOT the classifier id (``iran-us``) —
#: the plain ``/topic/iran-vs-america/`` URL is the one Google
#: tried to index (2026-12-02) and refused as a 404. The old
#: ``/topic/<id>/`` redirect pages (``iran-us`` etc.) are kept
#: for legacy links; the real pages live at these slugs.
TOPIC_PAGES: dict[str, tuple[str, str, str]] = {
    "iran-vs-america": (
        "iran-us", "Iran vs America",
        "Tensions and talks between Iran and the United States."),
    "iran-israel": (
        "iran-israel", "Iran vs Israel",
        "The conflict between Iran and Israel."),
    "ukraine-vs-russia": (
        "ukraine-russia", "Ukraine vs Russia", "The war in Ukraine."),
    "israel-vs-gaza": (
        "israel-gaza", "Israel vs Gaza", "The war in Gaza."),
    "sudan-vs-rsf": (
        "sudan-rsf", "Sudan vs RSF",
        "The war in Sudan between the Sudanese army and the RSF."),
    "myanmar-vs-rebels": (
        "myanmar-rebels", "Myanmar vs Rebels",
        "The conflict in Myanmar between the military and rebel forces."),
    "yemen-vs-houthis": (
        "yemen-houthis", "Yemen vs Houthis",
        "The conflict in Yemen with the Houthis."),
    "syria-vs-rebels": (
        "syria-rebels", "Syria vs Rebels", "The civil war in Syria."),
}

#: Stories listed on one static section / topic page (newest
#: first). A section can hold hundreds of stories; 50 keeps the
#: page fast while giving crawlers the section's freshest links.
SECTION_PAGE_MAX_STORIES = 50

#: Stories on the pre-rendered homepage (Phase 40, E3): the lead
#: story as a feature card plus this many more as a card grid
#: (lead + 20). Same major-only rule as the SPA homepage (owner
#: order 2026-11-30): major stories only, falling back to all
#: stories when a build somehow ships zero major ones.
#: One page of the homepage holds this many stories; a larger
#: pool spills onto /page/2/ … (design/layout L-07).
HOMEPAGE_MAX_STORIES = 21

#: Homepage sections (design/layout L-13, owner order
#: 2026-11-30): the homepage carries major news only from
#: Politics, US and War. "War" is a story filed to one of the
#: war-topic ids in :data:`TOPIC_PAGES` — the only machine-readable
#: war signal the generator has. (War stories filed to no topic
#: — the QA-02 classifier gap — do not qualify until the
#: classifier files them; see the design/layout handover.)
HOMEPAGE_SECTIONS = ("politics", "us")
WAR_TOPIC_IDS = frozenset(tid for tid, _, _ in TOPIC_PAGES.values())


def _is_homepage_story(entry: dict) -> bool:
    """Homepage rule (L-13): major AND (Politics or US section,
    or filed to a war topic). Anything else — AI, Tech, Business,
    Science, Sports, non-war World — belongs on its section page,
    not the front page."""
    if not entry.get("major", True):
        return False
    if entry.get("section") in HOMEPAGE_SECTIONS:
        return True
    return bool(set(entry.get("topics") or []) & WAR_TOPIC_IDS)

#: Related-story links on one static article page (Phase 30, E5).
RELATED_MAX_LINKS = 8


def esc(value: object) -> str:
    """HTML-escape a value (quotes included)."""
    return html_lib.escape("" if value is None else str(value), quote=True)


#: Google Analytics 4 measurement ID (property "US News 7",
#: created 2026-12-03 in the Law Mint GA account). The gtag.js
#: snippet goes in the <head> of every rendered page (article,
#: section/topic, trust, homepage, 404, redirect) plus the SPA
#: shell (``frontend/index.html``) so Analytics records sessions.
#: It is the only GA on the site; no consent banner, no extra
#: config. The snippet is two tags: the async loader (which
#: carries the id in its URL) and the inline config call — both
#: must appear exactly once per page.
GA4_MEASUREMENT_ID = "G-L5SN3RPDP7"
GA4_TAG = (
    "<script async src=\"https://www.googletagmanager.com/gtag/js"
    "?id=G-L5SN3RPDP7\"></script>"
    "<script>window.dataLayer = window.dataLayer || [];"
    "function gtag(){dataLayer.push(arguments);}"
    "gtag('js', new Date());"
    "gtag('config', 'G-L5SN3RPDP7');</script>"
)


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


def _fmt_datetime(dt: datetime | None) -> str | None:
    """Human date + time, e.g. ``1 December 2026, 11:07`` (UTC,
    naive stored). The day is NOT zero-padded — this is the SEO
    spec's visible-date format (experts #6); unlike
    :func:`_fmt_date`, which keeps ``%d`` (``01 December``). Shown
    on static article pages so the publish time is visible to
    readers and crawlers alike."""
    if dt is None:
        return None
    return f"{dt.day} {dt.strftime('%B %Y, %H:%M')}"


def _short_credit(credit: str) -> str:
    """Shorten a photo credit to work + photographer only, mirroring
    the SPA's ``shortCredit()`` (``frontend/src/pages/Article.jsx``,
    Phase 27): credits arrive as a licence dump (up to ~280 chars,
    e.g. ``"... is licensed under CC BY 2.0. To view a copy of this
    license, visit https://..."``) — cut at ``is licensed under`` /
    ``is marked with`` and drop the licence boilerplate. The
    attribution itself (work + photographer) is kept: CC licences
    require it. A bare Commons filename is not a readable work
    title ("File:Sarcophage de Judith de Bretagne.jpg" by
    Stanzilla): the "File:" prefix and the image extension are
    dropped, keeping the work name and the photographer."""
    cut = re.search(r"\s+is (licensed under|marked with)\b", credit,
                    re.IGNORECASE)
    out = (credit[:cut.start()] if cut else credit).strip()
    out = re.sub(r'^"?(?:File|Image):', "", out, flags=re.IGNORECASE)
    out = re.sub(r"\.(jpe?g|png|webp|svg|gif|tiff?)\"?$", "", out,
                 flags=re.IGNORECASE).strip()
    # No leading-quote strip: a quoted work title ("Test photo" by
    # Jane Doe) keeps its opening quote — the "File:" regex above
    # already consumes the quote when one precedes "File:", so there
    # is no stray quote to remove.
    return out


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
# Data loading (published articles only)
# ---------------------------------------------------------------------------

def _load_published(session: Session, settings: Settings) -> list[dict]:
    """Published articles as plain dicts (detached from the session),
    newest first by the SOURCE's publication date, then id — fixed
    order, deterministic. The date is the source-stated date
    (``original_published_at``), falling back to the ingest time
    only when the feed carried no date at all: ordering by the
    ingest/publish time let old items re-discovered late (a 2025
    Guardian newsletter sign-up, days-old CNN deals pages still in
    the sitemap) jump to the top of the homepage ahead of today's
    major news (2026-11-30).
    Each dict carries source, metadata, hero image, tags and related
    coverage, all resolved here so rendering is pure string work."""
    rows = (session.query(Article)
            .filter(Article.processing_status == "published")
            .order_by(func.coalesce(Article.original_published_at,
                                    Article.published_at,
                                    Article.discovered_at).desc(),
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
        # Mode R: a published Mode B article whose rewrite + image are
        # ready ships as its rewritten full form (effective mode "R").
        # Until then it stays Mode B — and the deploy-time gate
        # refuses Mode B excerpts outright (owner order 2026-12-01:
        # nothing short stays on the site), so an unrewritten
        # article simply does not ship until its rewrite is done.
        effective_mode = article.content_mode
        rewrite_image = None
        if (article.content_mode == "B"
                and (article.rewrite_status or "none") == "done"
                and (article.rewrite_text or "").strip()):
            effective_mode = "R"
            if article.rewrite_image_local_path:
                rewrite_image = {
                    "local_path": article.rewrite_image_local_path,
                    "width": None, "height": None,
                    "credits": article.rewrite_image_credit,
                }
                # Measured width is filled in below from the file.
                try:
                    from PIL import Image as _PILImage
                    _path = _resolve_image_path(
                        article.rewrite_image_local_path)
                    if _path.is_file():
                        with _PILImage.open(_path) as _im:
                            rewrite_image["width"] = _im.width
                            rewrite_image["height"] = _im.height
                except Exception:
                    pass
        articles.append({
            "id": article.id,
            "title": article.title or "",
            "slug": article.slug,
            "mode": effective_mode,
            "rewrite_text": article.rewrite_text,
            "rewrite_image_kind": article.rewrite_image_kind,
            "rewrite_image_url": article.rewrite_image_url,
            "rewrite_image_credit": article.rewrite_image_credit,
            # Descriptive alt text (#56 IMG-ALT, site-ingest): stored
            # on the metadata row by the rewrite worker (Commons
            # description / Openverse title — never the headline,
            # never invented). None for feed images (no source
            # description exists); the sitegen falls back to the
            # title there.
            "image_alt": ((metadata.extra or {}).get("image_alt")
                          if metadata is not None else None),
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
            "feed_categories": (
                (metadata.extra or {}).get("categories") or []
                if metadata is not None else []),
            # Manual section override (Phase 38): a human-set
            # ``section_override`` in metadata.extra, honoured by
            # the classifier before any signal. Set by a repair
            # script when a story is misfiled and no rule change
            # is warranted.
            "section_override": (
                (metadata.extra or {}).get("section_override")
                if metadata is not None else None),
            # Manual topics override (Phase 8 round 3): same
            # mechanism as section_override — a human-set list of
            # topic ids in metadata.extra, honoured by the
            # classifier before any signal. An empty list clears
            # all topics for the article.
            "topics_override": (
                (metadata.extra or {}).get("topics_override")
                if metadata is not None else None),
            "source_name": source.name if source else "Unknown source",
            "source_site_url": source.site_url if source else None,
            # Mode R ships its own image (Commons photo / AI
            # illustration); the featured-image copy loop below
            # copies it into dist/ like any stored hero image.
            "image": rewrite_image if rewrite_image is not None else image,
            # The feed-provided image URL (media:content /
            # media:thumbnail / enclosure), captured into
            # metadata.extra at discovery. Only Mode B uses it (the
            # publisher's remote image, hotlinked); Mode A uses the
            # stored image above.
            "feed_image_url": (
                (metadata.extra or {}).get("image_url")
                if metadata is not None else None),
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
      non-empty with at least ``min_word_count`` words. Mode B: an
      excerpt is NOT enough — a published Mode B article ships only
      as its rewritten full form (effective mode "R", ``rewrite_text``
      with at least ``min_word_count`` words); a Mode B dict here
      means the rewrite is not done, so it fails the gate (owner
      order 2026-12-01: nothing short stays on the site). Mode R:
      ``rewrite_text`` with at least ``min_word_count`` words
      (our own original wording — never the source's text).
      Any other mode fails by definition.
    * **Image** — Mode A/C: a featured image with ``local_path``
      set, measured width >= ``settings.hd_min_width`` (1130), and
      actually copied into dist/. Mode R: a stored rewrite image
      (measured width >= 1000 for Commons/Openverse, >= 700 for
      the feed fallback — Guardian's signed images are 700x560
      and cannot be enlarged) actually copied into dist/. Phase
      26 (owner order 2026-12-01): NO hotlink ships, ever — a
      remote-only Mode R image is an offender. Mode B: no image
      requirement — the feed supplies a remote image or it does
      not.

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
        elif mode == "B":
            # An excerpt is not a body (owner order 2026-12-01):
            # a published Mode B article ships only as its rewritten
            # full form (effective mode "R"). A "B" dict here means
            # the rewrite is not done, so it never ships.
            missing.append("body (Mode B excerpt: rewrite required)")
        elif mode == "C":
            summary = article.get("independent_summary")
            words = _word_count(summary)
            if not summary or words < min_words:
                missing.append(
                    f"body (independent summary {words} words, "
                    f"need {min_words})")
        elif mode == "R":
            rewrite = article.get("rewrite_text")
            words = _word_count(rewrite)
            if not rewrite or words < min_words:
                missing.append(
                    f"body (rewrite {words} words, need {min_words})")
        else:
            missing.append(
                f"body (mode {mode or '?'}: excerpt-only, no full body)")
        if mode == "R":
            # Phase 26 (owner order 2026-12-01): no hotlink ships,
            # ever. A stored rewrite image is required, actually
            # copied into dist/. Width floor is 1000 for
            # Commons/Openverse, 700 for the feed fallback
            # (Guardian's signed images are 700x560 and cannot be
            # enlarged). A remote-only Mode R image is an offender.
            image = article.get("image")
            remote = article.get("rewrite_image_url")
            kind = article.get("rewrite_image_kind") or ""
            min_width = (700 if kind == "feed"
                         else settings.rewrite_min_width_px)
            if remote and not (image and image.get("local_path")):
                missing.append("image (Mode R image is not stored)")
            elif (image is None or not image.get("local_path")
                    or (image.get("width") or 0) < min_width
                    or copied.get(image.get("local_path")) is None):
                missing.append(
                    f"image (no stored rewrite image, need width "
                    f">= {min_width})")
        elif mode != "B":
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


def _log_gate_excluded(offender: dict) -> None:
    """One structured JSON ERROR line on stderr for an article the
    gate excluded from this build (loud, like every other refusal
    in this codebase — the exclusion must be visible in the cycle
    logs, not silent)."""
    record = {"ts": datetime.now(timezone.utc).isoformat(),
              "level": "ERROR", "component": "sitegen",
              "event": "gate_excluded",
              "slug": offender.get("slug"),
              "mode": offender.get("mode"),
              "missing": offender.get("missing")}
    print(json.dumps(record), file=sys.stderr)


def _exclude_gate_offenders(articles: list[dict], settings: Settings,
                            copied: dict
                            ) -> tuple[list[dict], list[str]]:
    """Drop gate-failing published articles from this build (logged
    loudly) instead of failing the whole build.

    One short or imageless article used to freeze the entire site:
    the newsroom was never rebuilt, the live file went stale for
    hours, and every deploy failed (2026-11-30: three Mode R
    rewrites of 184/191/196 shipped words held 369 stories
    hostage). The bar itself is unchanged — a failing article still
    never ships (no page, no newsroom story, no sitemap/feed
    entry) — it is simply left out of THIS build while the rest of
    the site rebuilds. The article stays ``published`` in the DB and
    is re-checked every cycle, so a later repair (a longer rewrite,
    a stored image) brings it back automatically.
    Returns ``(kept_articles, excluded_slugs)``.
    """
    offenders = verify_published_articles(articles, settings, copied)
    if not offenders:
        return articles, []
    bad = {o["slug"] for o in offenders}
    for offender in offenders:
        _log_gate_excluded(offender)
    kept = [a for a in articles if a.get("slug") not in bad]
    return kept, sorted(bad)


def _render_redirect(*, target: str, title: str, note: str) -> str:
    """Tiny static redirect page for a retired URL (an old
    ``/article/<slug>/`` or ``/category/<slug>/``) sending the
    reader to the matching SPA route. Meta refresh + canonical +
    a visible link — no stylesheet — so it works even when
    nothing else loads. The GA4 tag rides along (async, so it
    never blocks the refresh). All values are escaped; the
    target is a site-relative route built by this module."""
    return ("<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
            f"{GA4_TAG}\n"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1, viewport-fit=cover\">\n"
            f"<title>{esc(title)}</title>\n"
            f"<link rel=\"canonical\" href=\"{esc(target)}\">\n"
            f"<meta http-equiv=\"refresh\" content=\"0; url={esc(target)}\">\n"
            "</head>\n<body>\n"
            f"<p>{esc(note)} <a href=\"{esc(target)}\">Continue</a>.</p>\n"
            "</body>\n</html>\n")


def _render_not_found(*, site_url: str, brand: str) -> str:
    """The 404 page (``dist/404.html``): an article (or any page)
    that does not exist. Rebuilt from the shared chrome (design
    audit 2026-12-03, S-02): the old page was a bare standalone
    document with no masthead, nav or footer and an orange
    (#e04d1a) home link — the superseded accent. This version is
    a real site page: the shared masthead (two-line menu), the
    shared four-column footer with the trust links, and the red
    #e0182d home link. Still self-contained — the chrome CSS is
    inlined in a ``<style>`` block, no external stylesheet,
    script or link, so it renders correctly even though the old
    ``styles.css`` is gone. No ``<link>`` tag (T15.7 pins that:
    the 404 carries no canonical — a 404 has nothing to
    canonicalise to). ``site_url`` is retained for interface
    parity with the other renderers; the page needs no absolute
    URL. Cloudflare Pages serves this file for unknown paths; it
    is never linked from the site itself."""
    # Phase 8 (A11.1): the 404 was a sparse centred message with
    # half a viewport of empty white below it. It now fills the
    # viewport (min-height) and offers the way back: the latest
    # news, every section, and the war topics — so a lost reader
    # has somewhere to go instead of an empty page.
    sections = [("World", "/world/"), ("U.S.", "/us/"),
                ("Politics", "/politics/"), ("Business", "/business/"),
                ("Tech", "/tech/"), ("AI", "/ai/"),
                ("Science", "/science/"), ("Health", "/health/"),
                ("Sports", "/sports/"), ("Culture", "/culture/"),
                ("Opinion", "/opinion/")]
    topics = [("Iran vs America", "/topic/iran-vs-america/"),
              ("Iran vs Israel", "/topic/iran-israel/"),
              ("Ukraine vs Russia", "/topic/ukraine-vs-russia/"),
              ("Israel vs Gaza", "/topic/israel-vs-gaza/"),
              ("Sudan vs RSF", "/topic/sudan-vs-rsf/"),
              ("Myanmar vs Rebels", "/topic/myanmar-vs-rebels/"),
              ("Yemen vs Houthis", "/topic/yemen-vs-houthis/"),
              ("Syria vs Rebels", "/topic/syria-vs-rebels/")]
    sec_links = "".join(
        f"<a href=\"{u}\" style=\"display:inline-block;margin:4px 6px;"
        f"padding:8px 14px;border:1px solid #dde3ec;border-radius:999px;"
        f"color:#0b1a33;text-decoration:none;font-size:14px;"
        f"font-weight:600;\">{n}</a>" for n, u in sections)
    top_links = "".join(
        f"<a href=\"{u}\" style=\"display:inline-block;margin:4px 6px;"
        f"padding:8px 14px;border:1px solid #dde3ec;border-radius:999px;"
        f"color:#0b1a33;text-decoration:none;font-size:14px;"
        f"font-weight:600;\">{n}</a>" for n, u in topics)
    return ("<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
            f"{GA4_TAG}\n"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1, viewport-fit=cover\">\n"
            f"<title>Page not found — {esc(brand)}</title>\n"
            f"<style>{_CHROME_CSS}</style>\n"
            "</head>\n<body>\n"
            f"{_static_masthead()}\n"
            "<main class=\"section-main\" style=\"min-height:60vh;\">\n"
            "<div style=\"max-width:720px;margin:0 auto;padding:64px 20px;"
            "text-align:center;\">\n"
            "<h1 style=\"font-family:'Libre Caslon Display','Times New Roman',"
            "Georgia,serif;font-size:32px;line-height:1.25;margin:24px 0 8px;\">"
            "Page not found</h1>\n"
            "<p style=\"color:#5a5a5a;\">The article you were looking for "
            "does not exist or has been removed.</p>\n"
            "<p><a href=\"/\" style=\"color:#e0182d;\">Read the latest "
            "news</a> instead, or check the address and try again.</p>\n"
            "<p style=\"font-size:13px;font-weight:600;color:#e0182d;"
            "text-transform:uppercase;letter-spacing:.06em;margin:32px 0 8px;\">"
            "Browse a section</p>\n"
            f"<p>{sec_links}</p>\n"
            "<p style=\"font-size:13px;font-weight:600;color:#e0182d;"
            "text-transform:uppercase;letter-spacing:.06em;margin:24px 0 8px;\">"
            "War &amp; Conflicts</p>\n"
            f"<p>{top_links}</p>\n"
            "</div>\n</main>\n"
            f"{_static_footer()}\n"
            "</body>\n</html>\n")


def _absolute_url(site_url: str, url: str | None) -> str | None:
    """Make a stored image URL absolute: an ``http(s)`` URL (Mode R
    raw-host images) passes through; a site-relative ``/images/...``
    URL (Mode A) is prefixed with the site URL. Returns None when
    there is no URL."""
    if not url:
        return None
    if url.startswith("http://usnews7.com/") or url == "http://usnews7.com":
        return "https://usnews7.com" + url[len("http://usnews7.com"):]
    if url.startswith("http://www.usnews7.com/") or url == "http://www.usnews7.com":
        return "https://usnews7.com" + url[len("http://www.usnews7.com"):]
    if url.startswith(("http://", "https://")):
        return url
    return f"{site_url.rstrip('/')}/{url.lstrip('/')}"


#: Lead-ins for in-body link paragraphs (BODY-LINK #11). The anchor
#: itself is always descriptive — never "click here" or any other
#: generic text — so the lead-in is only a sentence starter.
_BODY_LINK_LEAD_INS = ("Further coverage:", "More on this story:",
                       "Also:", "See also:")

#: Anchor-kind rotation (ANCHOR-MIX #21): a 20-link cycle weighted
#: exact 9 / partial 3 / short 8 — full headlines are the primary
#: anchor form, keyword-phrase partials are used sparingly — so the
#: site-wide mix lands near the map split (30–40 exact / 10–15
#: partial / 10 brand / <5 generic) on a 100-link sample. Brand is
#: structurally ~20% (one hub link per 4–5 in-body links) and
#: generic is zero by construction (no generic anchor exists).
_ANCHOR_KIND_CYCLE = ("exact", "short", "exact", "partial",
                      "short", "exact", "short", "exact", "short",
                      "partial", "exact", "short", "exact", "short",
                      "exact", "partial", "short", "exact", "short",
                      "exact")

#: Stopwords trimmed from the end of a shortened headline anchor.
_ANCHOR_STOPWORDS = frozenset(
    "a an the and or of to in on at for with as by from is are was were "
    "be been has have had it its this that these those".split())

_CLAUSE_SPLIT_RE = re.compile(r"[,;:—–]")


def _anchor_partial(title: str) -> str:
    """Descriptive keyword phrase drawn from a headline (ANCHOR-MIX
    #21, "partial"): the headline's first clause (up to a comma,
    colon, semicolon or dash) when it is 2–4 words and a strict
    prefix, else the first three words. Always 2–4 words and
    always shorter than the headline — never the whole headline."""
    text = clean_text(title)
    words_all = text.split()
    if len(words_all) <= 2:
        return text
    first = _CLAUSE_SPLIT_RE.split(text, maxsplit=1)[0].strip()
    words = first.split()
    if 2 <= len(words) <= 4 and len(words) < len(words_all):
        return first
    if len(words_all) > 3:
        return " ".join(words_all[:3])
    return " ".join(words_all[:2])


def _anchor_short(title: str) -> str:
    """Shortened headline (ANCHOR-MIX #21, "short"): the first
    eight words for long headlines, five for 6–8-word headlines,
    four for a 5-word headline, three for a 4-word one — always a
    strict prefix in the 5–8-word band (3–4 words for the shortest
    headlines), longer than the partial phrase, with trailing
    stopwords trimmed so the anchor never ends on "the" / "as" /
    "of"."""
    words = clean_text(title).split()
    if len(words) > 8:
        short = words[:8]
    elif len(words) >= 6:
        short = words[:5]
    elif len(words) == 5:
        short = words[:4]
    elif len(words) == 4:
        short = words[:3]
    else:
        short = words[:2]
    while (len(short) > 5
           and short[-1].lower().rstrip(",.") in _ANCHOR_STOPWORDS):
        short.pop()
    return " ".join(short)


def _body_link_anchor(title: str, kind: str) -> str:
    """Anchor text for an in-body link to an article (ANCHOR-MIX
    #21): ``exact`` is the full headline, ``partial`` a 2–4-word
    keyword phrase from it, ``short`` the headline cut to 5–8
    words. The three kinds are disjoint by construction (exact ==
    headline, partial 2–4 words, short 5–8 words) so the site-wide
    anchor mix is measurable."""
    text = clean_text(title) or ""
    if kind == "exact" or not text:
        return text
    if kind == "partial":
        return _anchor_partial(text)
    return _anchor_short(text)


def _body_links(article: dict, story: dict, site_url: str,
                section_label: str) -> list:
    """In-body links for one article page (BODY-LINK #11, ANCHOR-MIX
    #21): 3–5 links inside the body — the section hub (brand
    anchor) plus the article's related stories (descriptive anchors
    drawn from their headlines). Anchor kinds rotate
    deterministically by slug hash so the site-wide mix lands near
    the ANCHOR-MIX split (exact / partial / short / brand, zero
    generic). The hub link goes last. Targets are real article/hub
    URLs only — never the article itself. Returns a list of
    ``(url, anchor, kind)`` tuples."""
    related = [rel for rel in (article.get("related") or [])
               if rel.get("slug") != article.get("slug")]
    # Three article links normally; a fourth when the rotation
    # filled more (RELATED_MAX_LINKS is 5, cards render three).
    targets = related[:6] if len(related) >= 6 else related[:3] if len(related) < 4 else related[:4]
    # Phase 8 (A6.13): a "Further coverage" / "More on this
    # story" link carries the FULL title. The ANCHOR-MIX rotation
    # (exact / partial / short) cut these anchors to 2–8 words,
    # and a cut headline reads as a broken link ("Pilot rescued
    # after" with no complete title). A further-reading link exists
    # so the reader can judge the story from its title — a
    # truncated anchor defeats it. The rotation is dropped for
    # these lead-in links (the mix target is a soft SEO goal, not
    # a test; the anchors stay descriptive and non-generic).
    # The targets are the most-related available (_fill_related
    # orders them cluster peers → same topic → same section);
    # unrelated fill-ins only occur when a section is too small
    # to supply three related stories (a coverage gap, not a
    # frontend choice).
    links = []
    for rel in targets:
        links.append((rel["url"],
                      _body_link_anchor(rel.get("title") or rel["slug"],
                                        "exact"),
                      "exact"))
    section = story.get("section") or "world"
    links.append((f"/{section}/",
                  f"More {section_label} news from USNews7", "brand"))
    return links


def _article_body_html(blocks: list, links: list | None = None) -> str:
    """Render newsroom body blocks as HTML. Blocks are plain text
    (the newsroom already tag-stripped them): a string is a
    paragraph, a ``{"type": "h", "text": ...}`` dict is a subhead.
    Everything is escaped — nothing here is trusted HTML.

    ``links`` (BODY-LINK #11) is the article's in-body links from
    :func:`_body_links` — ``(url, anchor, kind)`` tuples, rendered
    as their own ``<p class="body-link">`` paragraphs inserted
    after body paragraphs spread evenly through the body. They are
    never appended inside an existing paragraph (Fix 4 tests pin
    exact paragraph text) and never wrap body text (the anchors
    are the descriptive phrases themselves). No links are inserted
    when the body has no paragraphs."""
    out: list[str] = []
    for block in blocks or []:
        if isinstance(block, dict) and block.get("type") == "h":
            text = clean_text(block.get("text"))
            if text:
                out.append(f"<h2>{esc(text)}</h2>")
        elif isinstance(block, str):
            text = clean_text(block)
            if text:
                out.append(f"<p>{esc(text)}</p>")
    if links:
        para_idx = [i for i, item in enumerate(out)
                    if item.startswith("<p>")]
        if para_idx:
            total = len(para_idx)
            slots: list[int] = []
            for pos in range(len(links)):
                slot = para_idx[min(
                    total - 1, int((pos + 0.5) * total / len(links)))]
                if slot not in slots:
                    slots.append(slot)
            inserts: dict[int, list[str]] = {}
            for j, (url, anchor, kind) in enumerate(links):
                # Each link goes after its own spread-out paragraph;
                # links left over when slots deduped (a very short
                # body) follow the last paragraph instead.
                slot = slots[j] if j < len(slots) else para_idx[-1]
                if kind == "brand":
                    item = (f"<p class=\"body-link\"><a href=\"{esc(url)}\">"
                            f"{esc(anchor)}</a></p>")
                else:
                    lead = _BODY_LINK_LEAD_INS[
                        j % len(_BODY_LINK_LEAD_INS)]
                    item = (f"<p class=\"body-link\">{esc(lead)} "
                            f"<a href=\"{esc(url)}\">{esc(anchor)}</a></p>")
                inserts.setdefault(slot, []).append(item)
            rebuilt: list[str] = []
            for i, item in enumerate(out):
                rebuilt.append(item)
                rebuilt.extend(inserts.get(i, []))
            out = rebuilt
    return "\n".join(out)


#: Minimum first-paragraph length (chars) for the drop cap
#: (Phase 41, T-09): 155 chars is ~3 lines at 19px body text in
#: the 640px column — the 4.2em float is ~2 lines tall, so anything
#: shorter lets it intrude into paragraph 2.
_DROPCAP_MIN_CHARS = 155


def _dropcap_class(body: list) -> str:
    """``" has-dropcap"`` when the rendered first paragraph can
    carry the 4.2em drop cap (Phase 41, T-09), else ``""``.

    The float is ~64px tall (~2 lines at 19px/1.7), so a 2-line
    opener lets it intrude into paragraph 2. Measured on the 20
    sampled articles (body text 19px, 640px column), 2-line
    openers run 89–150 chars and 3-line openers 158+ chars, so
    155 chars is the cut. The first character must be a letter:
    a numeral opener (``"9 ..."``) renders as a stray large
    figure, not a designed initial. Leading quote marks are
    skipped before the letter check. The input is the RENDERED
    body (deduped by the caller), so the paragraph measured is
    the paragraph the reader sees."""
    first = next((clean_text(b) for b in (body or [])
                  if isinstance(b, str) and clean_text(b)), "")
    if len(first) < _DROPCAP_MIN_CHARS:
        return ""
    stripped = first.lstrip(" \t\"'\u201c\u201d\u2018\u2019\u00ab\u00bb(")
    if not stripped or not stripped[0].isalpha():
        return ""
    return " has-dropcap"


def _story_body_text(story: dict) -> str:
    """Shipped body as plain text: the newsroom story's string
    blocks joined (``{"type": "h"}`` subheads excluded — they are
    headings, not body text). The blocks ARE the ``_split_body()``
    selection per effective mode (A: ``body_text``, C:
    ``independent_summary``, R: ``rewrite_text``), so this is the
    per-mode shipped body the SEO spec's §4 maps — used for the
    description fallback, JSON-LD ``articleBody`` and
    ``wordCount``."""
    return " ".join(b for b in (story.get("body") or [])
                    if isinstance(b, str))


def _strip_leading_sentence(block: str, sentence: str) -> str | None:
    """Remove ``sentence`` from the start of ``block`` when it is
    the block's leading sentence. The match is
    whitespace/case-insensitive (the dek / Key point is lifted
    from the same text, but punctuation and spacing can drift
    between the summary and the body). Returns the remainder, or
    None when the block was exactly the sentence, or the block
    unchanged when it does not open with the sentence — including
    when the sentence is only a prefix of a longer word (the
    character after the match must be whitespace or end of text),
    so a real sentence is never cut mid-word."""
    words = (sentence or "").split()
    if not words:
        return block
    pattern = r"^\s*" + r"\s+".join(re.escape(word) for word in words)
    match = re.match(pattern, block, flags=re.IGNORECASE)
    if not match:
        return block
    rest = block[match.end():]
    if rest and not rest[0].isspace():
        return block
    rest = rest.strip()
    return rest if rest else None


def _dedup_body_blocks(story: dict) -> list:
    """Body blocks with the dek and Key points stripped from the
    body text (Fix 4, 2026-12-03): the newsroom builds the dek as
    the body's first sentence (Mode R: first sentence of the
    rewrite; Mode A: the feed summary, which opens the body) and
    each Key point as the first sentence of a body paragraph
    (``newsroom._key_points``), so rendering the dek + Key points
    panel above the full body repeats them verbatim — Semrush
    confirmed this site-wide. The dek and Key points still render
    in their own places; only the repetition inside the body goes
    away, at render time. The stored body is untouched: this
    returns a new list. A block that IS the dek / a Key point is
    dropped; a paragraph that merely OPENS with one keeps its
    remaining sentences. Subheads are never touched, and each
    sentence is stripped at most once, from the first block that
    opens with it. A story whose body does not open with its dek
    (e.g. a truncated-fallback dek) is left alone."""
    blocks = story.get("body") or []
    dek = (story.get("dek") or "").strip()
    remaining = list(_key_points(story))
    out: list = []
    first_text_seen = False
    for block in blocks:
        if not isinstance(block, str):
            out.append(block)
            continue
        text: str | None = block
        if not first_text_seen:
            first_text_seen = True
            if dek:
                stripped = _strip_leading_sentence(text, dek)
                if stripped is None:
                    continue
                text = stripped
        for point in list(remaining):
            stripped = _strip_leading_sentence(text, point)
            if stripped is text:
                continue
            remaining.remove(point)
            if stripped is None:
                text = None
                break
            text = stripped
        if text:
            out.append(text)
    return out


def _seo_title(article: dict, brand: str) -> str:
    """``<title>`` (Phase 30, E4): the FULL headline + brand suffix
    — never truncated. The old 60-char cut (``excerpt_of``) dropped
    the key name from 308 of 332 live titles (e.g. the Fort Hood
    title lost "Nidal Hasan"); Google truncates in the SERP itself,
    so the HTML title must not be pre-cut. The stored
    ``seo_title`` is deliberately NOT used: it was itself
    truncated to 60 chars at publish time (``build_seo``), so
    preferring it would keep the cut on every already-published
    article. The headline is the source of truth (keep-the-same-
    title rule, owner law). Never empty."""
    title = clean_text(article.get("title"))
    if title:
        return title + " | USNews7"
    return brand


#: Meta descriptions that must never ship (Fix #54): a stub dek
#: ("This is a breaking news story.") or a feed-footer leak
#: ("... Continue reading...") describes the feed, not the story.
_STUB_DESCRIPTIONS = frozenset({
    "this is a breaking news story",
})
_FEED_FOOTER_MARKER = "continue reading"

#: Sentence splitter for description fallbacks: a sentence ends
#: at . ! ? followed by whitespace.
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")

#: A sentence fragment produced when the splitter cuts on a
#: person's initial ("President Donald J." from "Donald J. Trump"):
#: ends in a single capital letter + period. Such a fragment is
#: never a Q&A answer (see _qa_pairs).
_INITIAL_FRAGMENT_RE = re.compile(r"\b[A-Z]\.$")

#: An attribution fragment produced when the splitter cuts on an
#: abbreviated title ("Idaho Gov." from "Idaho Gov. Brad Little:
#: ..."): a name + abbreviated title, not a sentence. The 10-char
#: answer floor lets "Idaho Gov." (exactly 10 chars) through, so
#: it needs its own guard — without it the Governors Q&A answer
#: for the bipartisan article (id 2681) shipped as the fragment
#: "Idaho Gov." (QA-04, 2026-12-03). Never a Q&A answer.
_TITLE_FRAGMENT_RE = re.compile(
    r"\b(?:Gov|Sen|Rep|Dr|Mr|Mrs|Ms|St|Jr|Sr|Lt|Col|Gen|Sgt|Capt|"
    r"Prof|Amb|Sec)\.$")


def _is_stub_description(text: str | None) -> bool:
    """True when ``text`` is only a generic stub (a placeholder
    dek such as "This is a breaking news story."), never a
    description of a real story."""
    norm = clean_text(text).rstrip(".").strip().lower()
    return norm in _STUB_DESCRIPTIONS


def _description_sentences(body_text: str | None) -> list[str]:
    """Body sentences usable in a meta description: stub
    sentences and feed-footer sentences ("... Continue
    reading...") are dropped — they describe the feed, not the
    story."""
    out: list[str] = []
    for sent in _SENTENCE_RE.split(clean_text(body_text)):
        text = sent.strip()
        if not text:
            continue
        if _is_stub_description(text):
            continue
        if _FEED_FOOTER_MARKER in text.lower():
            continue
        out.append(text)
    return out


def _seo_description(article: dict, story: dict,
                     seen: dict | None = None) -> str:
    """Meta / OG / JSON-LD description (SEO spec §1–2): the stored
    ``seo_description`` when present, truncated to 155 chars at a
    word boundary when longer; else the shipped body text (155).
    Empty only when there is no body at all (the gate prevents
    that for a shipped article).

    Fix #54 (META-160, 2026-12-03): two kinds of stored
    description must never ship — a stub dek ("This is a breaking
    news story.") and a feed-footer leak ("... Continue
    reading...") — so both fall back to the first real body
    sentence. With ``seen`` given (a ``description -> slug`` map
    shared across the build), the description is also UNIQUE
    across the build: on a collision the excerpt slides forward
    one body sentence at a time, so same-event rewrites whose
    openings match (the Kim trio) still get their own
    description. When every body window collides, the
    description is built from the article's title (titles
    differ even when bodies do not); and when even the title
    matches — a true duplicate — the slug is appended, which is
    unique by construction. The chain never fails the build:
    stopping the whole newsroom over one description would
    freeze every deploy the way one bad article used to (see
    the gate philosophy in :func:`build_site`); a true
    duplicate is ingest dedup's problem (#51), not a reason to
    stop publishing. A description is registered in ``seen``
    on return."""
    slug = article.get("slug") or ""
    title = clean_text(article.get("title"))
    section = story.get("section") or ""
    section_label = (SECTION_INFO.get(section, (None, ""))[0]
                     or (section or "").replace("-", " ").title())
    body = _story_body_text(story)
    sentences = _description_sentences(body)

    def _usable(text: str | None) -> str | None:
        text = clean_text(text)
        if not text or _is_stub_description(text):
            return None
        # A stored description carrying feed-footer leakage
        # ("... Continue reading...") is feed boilerplate, not a
        # description of this story — the whole value is dropped
        # in favour of the first real body sentence.
        if _FEED_FOOTER_MARKER in text.lower():
            return None
        return text

    candidates: list[str] = []
    seo = _usable(article.get("seo_description"))
    if seo:
        candidates.append(excerpt_of(seo, 155))
    for start in range(len(sentences)):
        candidates.append(excerpt_of(" ".join(sentences[start:]), 155))
    if section_label:
        for start in range(len(sentences)):
            candidates.append(excerpt_of(
                " ".join(sentences[start:])
                + f" — {section_label} news", 155))
    if title:
        candidates.append(excerpt_of(
            title + ". " + " ".join(sentences), 155))
        candidates.append(excerpt_of(title + f" — {slug}", 155))
    if not candidates:
        return ""
    for cand in candidates:
        if not cand:
            continue
        if seen is None or cand not in seen:
            if seen is not None:
                seen[cand] = slug
            return cand
    # Unreachable in practice (the slug candidate is unique by
    # construction), but never fail the build over a description:
    # ship the first candidate rather than stop the newsroom.
    if seen is not None:
        seen[candidates[0]] = slug
    return candidates[0]


def _article_json_ld(article: dict, story: dict, site_url: str,
                     brand: str, image_abs: str | None,
                     description: str | None = None) -> str:
    """NewsArticle JSON-LD (SEO spec §1; Phase 8 approach restored
    for the P0 indexing fix), plus a BreadcrumbList (Fix #64 /
    #53). Dates and the headline come only from stored data —
    never invented. The author is the USNews7 newsroom
    (no-source-mention rule, owner 2026-11-30) — except for daily
    opinion pieces, which are bylined with the owner's name,
    Nadeem (owner order 2026-12-05), as a Person. The stored
    metadata author is a source byline and is never used for news.
    The publisher carries the true USNews7 mark as its logo
    (``/usnews7-logo.png`` — the red 7 tile on white, shipped in
    ``frontend/public/`` and copied into dist/ by the build).
    ``dateModified`` falls back to ``datePublished`` when
    ``modified_at`` is NULL. The image is an ``ImageObject``
    with its Pillow-measured width/height when both are known
    ints, else the plain absolute URL. The breadcrumb trail is
    Home › Section › [Topic] — the topic crumb only when the
    story carries a topic that maps to a topic page. ``</``
    sequences are escaped as ``<\\/`` so the JSON can never break
    out of its ``<script>`` block. ``description`` is the
    already-computed meta description when given (the caller
    computed it with the build-wide uniqueness map, so the
    JSON-LD description always matches the meta description);
    otherwise it is computed here without uniqueness."""
    canonical = _article_page_url(site_url, article["slug"])
    headline = (clean_text(article["title"])
                or article["slug"].replace("-", " "))
    date_published = _iso_dt(article["original_published_at"]
                             or article["published_at"]
                             or article["discovered_at"])
    date_modified = _iso_dt(article["modified_at"]) or date_published
    logo_url = f"{site_url.rstrip('/')}{_LOGO_URL_PATH}"
    # Author (owner order 2026-12-05): daily opinion pieces are
    # bylined with the owner's name, Nadeem (a Person); news
    # stories keep the USNews7 Newsroom Organization author.
    if (article.get("author") or "").strip() == "Nadeem":
        author_ld = {"@type": "Person", "name": "Nadeem",
                     "url": site_url.rstrip("/") + "/author/nadeem/"}
    else:
        author_ld = {"@type": "Organization", "name": "USNews7 Newsroom",
                     "url": site_url}
    data: dict = {
        "@context": "https://schema.org",
        "@type": "NewsArticle",
        "headline": headline,
        "mainEntityOfPage": {"@type": "WebPage", "@id": canonical},
        "author": author_ld,
        "publisher": _publisher_json_ld(site_url, brand),
        "inLanguage": "en",
        "@id": canonical,
        "url": canonical,
        "isAccessibleForFree": True,
        "speakable": {"@type": "SpeakableSpecification",
                      "cssSelector": ["h1", ".dek", ".summary"]},
    }
    if description is None:
        description = _seo_description(article, story)
    if description:
        data["description"] = description
    image = article.get("image") or {}
    width, height = image.get("width"), image.get("height")
    if image_abs:
        if isinstance(width, int) and isinstance(height, int):
            data["image"] = {"@type": "ImageObject", "url": image_abs,
                             "width": width, "height": height}
        else:
            data["image"] = image_abs
    if date_published:
        data["datePublished"] = date_published
    if date_modified:
        data["dateModified"] = date_modified
    section = story.get("section")
    if section:
        data["articleSection"] = section
    tag_names = [t.get("name") for t in (article.get("tags") or [])
                 if t.get("name")]
    if tag_names:
        data["keywords"] = ", ".join(tag_names)
        data["mentions"] = [{"@type": "Thing", "name": t}
                            for t in tag_names[:10]]
    about = []
    if section:
        about.append({"@type": "Thing", "name":
                      SECTION_INFO.get(section, (section, ""))[0],
                      "url": f"{site_url.rstrip('/')}/{section}/"})
    for topic_id in (story.get("topics") or []):
        mapped = _TOPIC_BY_ID.get(topic_id)
        if mapped:
            about.append({"@type": "Thing", "name": mapped[1],
                          "url": f"{site_url.rstrip('/')}/topic/{mapped[0]}/"})
    if about:
        data["about"] = about
    if image_abs:
        data["thumbnailUrl"] = image_abs
    body_text = clean_text(_story_body_text(story))
    if body_text:
        data["articleBody"] = body_text
        data["wordCount"] = _word_count(body_text)
    scripts = [_json_ld_script(data)]
    crumbs = _article_breadcrumbs(article, story, site_url)
    if crumbs:
        scripts.append(_json_ld_script({
            "@context": "https://schema.org",
            "@type": "BreadcrumbList",
            "itemListElement": crumbs,
        }))
    return "\n".join(scripts)


def _json_ld_script(data: dict) -> str:
    """One ``<script type="application/ld+json">`` block. ``</``
    sequences are escaped as ``<\\/`` so the JSON can never break
    out of its ``<script>`` block."""
    dumped = json.dumps(data, ensure_ascii=False)
    # Escape @ so Cloudflare obfuscation cannot rewrite emails
    # inside articleBody into email-protection anchors and break
    # the JSON (Semrush structured-data error, 2026-12-14).
    # \u0040 is valid JSON and parses back to @.
    safe = dumped.replace("</", "<\\/").replace("@", "\\u0040")
    return f"<script type=\"application/ld+json\">\n{safe}\n</script>"


#: The true USNews7 mark (red 7 tile on white), published at this
#: stable path: ``frontend/public/usnews7-logo.png`` ships in the
#: Vite build, and :func:`build_site` also copies it into dist/
#: (Fix #64 — the publisher logo for JSON-LD).
_LOGO_URL_PATH = "/usnews7-logo.png"


#: Webfont files shipped into dist/fonts/ (Phase 41, T-08;
#: Phase 3 React redesign: the old font files are gone — the
#: new design's Libre Caslon Display / Text, Libre Franklin and logo faces live under
#: ``frontend/src/assets/fonts/`` (the same files the SPA bundles).
#: Copied by :func:`build_site` next to the logo; the @font-face
#: rules at the top of :data:`_CHROME_CSS` point at
#: ``/fonts/<name>``.
_FONT_FILES: tuple[str, ...] = (
    "caslon-display-400.woff2",
    "caslon-text-400.woff2",
    "caslon-text-400-italic.woff2",
    "caslon-text-700.woff2",
    "franklin-wght.woff2",
    "logo-us.woff2",
    "logo-news.woff2",
)


#: Classifier topic id -> (topic-page slug, display label), the
#: reverse of :data:`TOPIC_PAGES`, for article breadcrumbs.
_TOPIC_BY_ID: dict[str, tuple[str, str]] = {
    tid: (slug, label)
    for slug, (tid, label, _blurb) in TOPIC_PAGES.items()
}


def _article_breadcrumbs(article: dict, story: dict,
                         site_url: str) -> list[dict]:
    """Breadcrumb trail for an article page (Fix #64 / #53):
    Home › Section › [Topic]. The topic crumb uses the story's
    first topic that maps to a topic page; a story with no mapped
    topic gets the two-crumb trail. All values come from stored
    data — nothing invented."""
    base = site_url.rstrip("/")
    crumbs = [{
        "@type": "ListItem", "position": 1,
        "name": "Home", "item": base + "/",
    }]
    section = story.get("section")
    if section:
        label = (SECTION_INFO.get(section, (None, ""))[0]
                 or (section or "").replace("-", " ").title())
        crumbs.append({
            "@type": "ListItem", "position": len(crumbs) + 1,
            "name": label, "item": f"{base}/{section}/",
        })
    for topic_id in (story.get("topics") or []):
        mapped = _TOPIC_BY_ID.get(topic_id)
        if mapped:
            slug, label = mapped
            crumbs.append({
                "@type": "ListItem", "position": len(crumbs) + 1,
                "name": label, "item": f"{base}/topic/{slug}/",
            })
            break
    return crumbs


def _publisher_json_ld(site_url: str, brand: str) -> dict:
    """The shared publisher block for JSON-LD: organisation,
    true-mark logo, named owner/editor and contact email."""
    # No plain email in JSON-LD: Cloudflare obfuscation rewrites
    # bare addresses in served HTML into /cdn-cgi/l/email-protection
    # links (Semrush broken-link). Visible contact link stays
    # email_off-wrapped in footer/trust pages.
    person = {"@type": "Person", "name": SITE_OWNER_NAME,
              "jobTitle": "Owner and editor"}
    return {"@type": "Organization", "name": brand,
            "alternateName": "US News 7",
            "slogan": "News from around the world, as it happens.",
            "sameAs": ["https://x.com/USnews7official"],
            "knowsAbout": [label for label, _ in SECTION_INFO.values()]
            + [label for _, label, _ in TOPIC_PAGES.values()],
            "url": site_url,
            "founder": person,
            "employee": person,
            "contactPoint": {
                "@type": "ContactPoint",
                "contactType": "editorial",
                "url": f"{site_url.rstrip('/')}/contact/",
            },
            "logo": {"@type": "ImageObject",
                     "url": f"{site_url.rstrip('/')}{_LOGO_URL_PATH}"}}


def _hub_json_ld(*, kind: str, page_slug: str, label: str,
                 blurb: str, site_url: str, brand: str) -> str:
    """CollectionPage + BreadcrumbList JSON-LD for a section /
    topic hub page (Fix #64). The description is the same
    blurb-based text as the hub's meta description; the
    breadcrumb is Home › Section (or Home › War & Conflicts ›
    Topic for topic hubs)."""
    base = site_url.rstrip("/")
    if kind == "topic":
        path = f"/topic/{page_slug}/"
    else:
        path = f"/{page_slug}/"
    # The trail mirrors the visible breadcrumb on the hub page
    # (Home › Label) — no invented middle level: there is no
    # /war/ page to point a "War & Conflicts" crumb at.
    crumbs: list[dict] = [
        {"@type": "ListItem", "position": 1,
         "name": "Home", "item": base + "/"},
        {"@type": "ListItem", "position": 2,
         "name": label, "item": base + path},
    ]
    page = {
        "@context": "https://schema.org",
        "@type": "CollectionPage",
        "name": f"{label} — {brand}",
        "description": f"{blurb} Latest {label} news from {brand}.",
        "url": base + path,
        "isPartOf": {"@type": "WebSite", "name": brand,
                     "url": base + "/"},
        "publisher": _publisher_json_ld(site_url, brand),
        "inLanguage": "en",
        "about": {"@type": "Thing", "name": label, "url": base + path},
    }
    return "\n".join([
        _json_ld_script(page),
        _json_ld_script({
            "@context": "https://schema.org",
            "@type": "BreadcrumbList",
            "itemListElement": crumbs,
        }),
    ])


def _website_json_ld(*, site_url: str, brand: str,
                     description: str) -> str:
    """WebSite JSON-LD for the pre-rendered homepage (Fix #64).
    No SearchAction: the site has no search function, so none is
    claimed."""
    return _json_ld_script({
        "@context": "https://schema.org",
        "@type": "WebSite",
        "name": brand,
        "alternateName": "US News 7",
        "description": description,
        "url": f"{site_url.rstrip('/')}/",
        "publisher": _publisher_json_ld(site_url, brand),
        "inLanguage": "en",
    })


#: The homepage's meta description, mirroring
#: :func:`_render_homepage` (not this worker's region): the
#: WebSite JSON-LD description must match it.
_HOMEPAGE_DESCRIPTION = ("{brand} — News from around the world, as it "
                         "happens. Full stories, updated as they publish.")


def _inject_json_ld(html: str, script: str) -> str:
    """Insert a JSON-LD ``<script>`` block into a rendered page's
    ``<head>``, just before ``</head>``. Used by the build to add
    hub/homepage schema without touching the page renderers
    themselves (another worker owns them). Raises when the page
    has no single ``</head>`` — a page without a head must not
    ship silently schema-less."""
    if html.count("</head>") != 1:
        raise SiteGateError(
            "cannot inject JSON-LD: page has no single </head>")
    return html.replace("</head>", script + "\n</head>", 1)


#: Shared inline stylesheet for every static page (Phase 33;
#: Phase 3 React redesign): the section/topic pages shipped in
#: Phase 30 as bare documents (a text brand link, a plain-text
#: story list, one footer link) and the owner rightly called them
#: messed up. Every static page now carries the site's own chrome
#: — the masthead (big USNews7 wordmark + red 7 tile, the two-line
#: menu: sections on line 1, War & Conflicts on line 2), story
#: cards with photos, and the four-column footer — mirroring the
#: SPA's Header/Footer (frontend/src/components/Chrome.tsx).
#: Self-contained: no stylesheet dependency, no SPA bundle.
#: Design tokens match the new frontend/src/index.css (:root):
#: Libre Caslon Display headlines, Libre Caslon Text reading
#: serif, Libre Franklin interface, red #e0182d, dark navy chrome
#: (#060d1c masthead/topbar, #040a16 footer) over a white reading
#: surface, 1320px grid.
#: Nav rows use `justify-content: safe center`, NOT plain
#: `center` (Phase 35): a centred row that overflows its box
#: clips BOTH ends — the left overflow is unreachable, because
#: scrollLeft cannot go negative. `safe center` falls back to
#: left-aligned (scrollable right) when the row overflows.
_CHROME_CSS = (
    # Webfonts on static pages (Phase 41, T-08; Phase 3 React
    # redesign): the seven woff2 files are copied into dist/fonts/
    # by build_site (see _FONT_FILES) — small local files with
    # font-display:swap, NOT the SPA's base64 bundle inlined per
    # page. Same family names/weights as the new frontend's
    # index.css @font-face rules, so the static pages finally
    # render in the designed type instead of Times/Arial
    # fallbacks.
    "@font-face{font-family:'Libre Caslon Display';font-style:normal;"
    "font-weight:400;font-display:swap;"
    "src:url('/fonts/caslon-display-400.woff2') format('woff2');}"
    "@font-face{font-family:'Libre Caslon Text';font-style:normal;"
    "font-weight:400;font-display:swap;"
    "src:url('/fonts/caslon-text-400.woff2') format('woff2');}"
    "@font-face{font-family:'Libre Caslon Text';font-style:italic;"
    "font-weight:400;font-display:swap;"
    "src:url('/fonts/caslon-text-400-italic.woff2') format('woff2');}"
    "@font-face{font-family:'Libre Caslon Text';font-style:normal;"
    "font-weight:700;font-display:swap;"
    "src:url('/fonts/caslon-text-700.woff2') format('woff2');}"
    "@font-face{font-family:'Libre Franklin';font-style:normal;"
    "font-weight:100 900;font-display:swap;"
    "src:url('/fonts/franklin-wght.woff2') format('woff2-variations');}"
    "@font-face{font-family:'LogoUS';font-style:normal;"
    "font-weight:800;font-display:swap;"
    "src:url('/fonts/logo-us.woff2') format('woff2');}"
    "@font-face{font-family:'LogoNews';font-style:italic;"
    "font-weight:400;font-display:swap;"
    "src:url('/fonts/logo-news.woff2') format('woff2');}"
    # Design audit 2026-12-03 (R-07): global border-box so every
    # max-width + padding box renders at its nominal width, and an
    # overflow-x guard so a future overflowing element cannot drag
    # the whole page sideways on a phone. `clip` (not `hidden`) so
    # sticky headers keep working; `hidden` first is the fallback
    # for browsers without `clip` support.
    "*,*::before,*::after{box-sizing:border-box}"
    "html,body{overflow-x:hidden;overflow-x:clip;}"
    "body{margin:0;background:#fff;color:#0b1a33;"
    "font-family:'Libre Franklin','Helvetica Neue',Arial,system-ui,sans-serif;"
    "font-size:16px;line-height:1.55;-webkit-font-smoothing:antialiased;}"
    # Phase 8 (A6.1): the bare link colour is scoped off once the
    # SPA boots — the SPA's own link colours live in @layer rules,
    # and unlayered beats layered, so this rule was turning every
    # SPA link red (nav, Live pill, buttons, LIVE tag), including
    # red-on-red on the Live pill. main.tsx adds `spa-booted` to
    # <html> on boot; static-only pages never get the class, so
    # their links stay red. The pre-render keeps red links until
    # the SPA boots.
    # Colour fix (Dec 5, owner report): the scope MUST NOT raise
    # the rule's specificity — `html:not(.spa-booted) a` is (0,1,2)
    # and beat the masthead/topbar nav (#c9d2e3) and footer (#fff)
    # rules, turning them red on navy. `:where()` carries zero
    # specificity, so this stays a bare-`a` (0,0,1) rule and the
    # explicit nav/footer colours win again.
    ":where(html:not(.spa-booted)) a{color:#e0182d;}"
    "img{display:block;max-width:100%;}"
    ".masthead{background:#060d1c;position:relative;}"
    # Language switcher (owner order, Dec 5): the select sits in
    # the masthead's top-right corner, beside the centred logo —
    # the logo is centred, so the corner is free on desktop and on
    # phones (the logo is ~200px wide at 390px, leaving ~95px a
    # side). Dark navy, light text, red focus ring, matching the
    # header. The options list is the browser's native one.
    ".masthead .lang-select{position:absolute;top:16px;right:20px;z-index:2;}"
    ".masthead-logo{display:flex;justify-content:center;padding:26px 20px 22px;"
    "text-decoration:none;}"
    # Phase 8 (logo, Dec 5, owner report): the masthead logo size
    # MUST NOT live on the bare `.logo` rule. The bare rule is
    # unlayered, so its clamp(40px,6vw,70px) beat the SPA's layered
    # `.nav-mini .logo{font-size:23px}` and the stuck sticky header
    # showed a huge clipped "US" overlapping the red 7 badge.
    # The size belongs to the masthead logo only.
    ".logo{display:inline-flex;align-items:center;gap:.08em;color:#fff;"
    "line-height:1;}"
    ".masthead-logo .logo{font-size:clamp(40px,6vw,70px);}"
    ".logo-us{font-family:'LogoUS','Helvetica Neue',Arial,sans-serif;font-weight:800;font-size:1em;letter-spacing:-.05em;}"
    ".logo-news{font-family:'LogoNews',Georgia,serif;"
    "font-style:italic;font-size:1.14em;letter-spacing:-.01em;margin-left:.04em;}"
    ".logo-mark{width:1.08em;height:1.08em;margin-left:.12em;}"
    ".masthead-nav,.masthead-nav-war{display:flex;justify-content:safe center;"
    "gap:4px clamp(10px,1.3vw,22px);overflow-x:auto;scrollbar-width:none;"
    "width:100%;max-width:1360px;margin:0 auto;padding:0 max(4vw,18px);}"
    ".masthead-nav::-webkit-scrollbar,.masthead-nav-war::-webkit-scrollbar{display:none;}"
    ".masthead-nav{border-top:1px solid rgb(255 255 255/.13);}"
    ".masthead-nav-war{border-bottom:1px solid rgb(255 255 255/.13);}"
    ".masthead-nav a,.masthead-nav-war a{position:relative;flex:none;"
    "padding:13px 2px;font-size:13.5px;font-weight:500;color:#c9d2e3;"
    "text-decoration:none;white-space:nowrap;min-width:24px;text-align:center;}"
    # Design audit 2026-12-03 (R-09): nav links were ~14px wide for
    # short labels ("AI") — below even the 24px WCAG 2.2 AA minimum.
    ".masthead-nav a:hover,.masthead-nav-war a:hover{color:#fff;}"
    ".masthead-nav a[aria-current='page'],"
    ".masthead-nav-war a[aria-current='page']{color:#fff;font-weight:600;}"
    ".masthead-nav a[aria-current='page']::after,"
    ".masthead-nav-war a[aria-current='page']::after{content:'';position:absolute;"
    "left:0;right:0;bottom:-1px;height:2px;background:#e0182d;}"
    ".nav-row-label{flex:none;align-self:center;font-size:12px;font-weight:600;"
    "line-height:1;color:#8f9cb5;text-transform:uppercase;letter-spacing:.06em;}"
    # Compact top bar (Phase 34): static article pages use the SPA
    # TopBar (small logo + two-line menu), not the big homepage
    # masthead — the old article layout the owner screenshotted is
    # the SPA article page, and its header is the TopBar. Sticky,
    # white, solid — never translucent.
    ".topbar{position:sticky;top:0;z-index:60;background:#060d1c;"
    "border-bottom:1px solid rgb(255 255 255/.13);}"
    ".topbar-inner{display:grid;grid-template-columns:auto minmax(0,1fr) auto auto;"
    "align-items:center;gap:16px;max-width:1360px;margin:0 auto;"
    "padding:0 max(4vw,18px);min-height:78px;}"
    ".topbar-logo{display:inline-flex;}"
    ".topbar-logo .logo{font-size:23px;}"
    ".topbar-navs{display:flex;flex-direction:column;min-width:0;}"
    # TopBar nav rows are shrink-to-fit and centred with auto
    # margins (Phase 35): the war row is ~1054px wide in Inter
    # Tight at a 1919px viewport but the nav column between the
    # logo and the Latest pill is only ~990px, so it OVERFLOWS
    # even on desktop — with plain `justify-content: center`
    # that clipped both ends ("& CONFLICTS" … "Syria vs Re",
    # visual check 2026-12-02). `width: max-content` +
    # `margin-inline: auto` centres the row when it fits and
    # left-aligns it (scrollable right) when it overflows;
    # `safe center` is the same guard inside the row.
    ".topbar-nav,.topbar-nav-war{display:flex;justify-content:safe center;"
    "width:max-content;max-width:100%;min-width:0;margin-inline:auto;"
    "gap:4px clamp(10px,1.2vw,20px);overflow-x:auto;scrollbar-width:none;}"
    ".topbar-nav::-webkit-scrollbar,.topbar-nav-war::-webkit-scrollbar{display:none;}"
    ".topbar-nav a,.topbar-nav-war a{position:relative;flex:none;"
    "padding:11px 2px;font-size:13.5px;font-weight:500;color:#c9d2e3;"
    "text-decoration:none;white-space:nowrap;min-width:24px;text-align:center;}"
    # Phase 8 (topbar war row, Dec 5, owner report): the war row
    # measured 1017px in the live font (Libre Franklin, wider than
    # the Inter Tight the Phase 36 test measures) against a 1010px
    # nav column at 1502px, so "Syria vs Rebels" lost its final
    # "s" ("Syria vs Rebel") on every article/trust page. The
    # 12px gaps are cut to 10px (row ~1001px, fits with room).
    # The row stays scrollable below that width.
    ".topbar-nav-war{gap:4px clamp(6px,0.8vw,8px);}"
    ".topbar-nav-war a{font-size:13px;}"
    ".topbar-nav a:hover,.topbar-nav-war a:hover{color:#fff;}"
    ".topbar-nav a[aria-current='page'],"
    ".topbar-nav-war a[aria-current='page']{color:#fff;font-weight:600;}"
    ".topbar-nav a[aria-current='page']::after,"
    ".topbar-nav-war a[aria-current='page']::after{content:'';position:absolute;"
    "left:0;right:0;bottom:-1px;height:2px;background:#e0182d;}"
    ".topbar-latest{flex:none;font-size:13.5px;font-weight:600;color:#fff;"
    "text-decoration:none;padding:12px 16px;border:1px solid rgb(255 255 255/.22);border-radius:999px;}"
    # Design audit 2026-12-03 (R-09): was padding 8px 14px (~37px
    # tall); 12px 16px brings the pill to ~45px.
    ".topbar-latest:hover{border-color:#fff;}"
    # Language switcher (owner order, Dec 5): the select is the
    # topbar-inner grid's fourth column (logo, navs, Latest,
    # select), so it sits in the sticky topbar on article pages
    # without moving Latest off the grid the R-01 test pins.
    # The shared language-select styling (static mirror of the SPA's
    # .lang-select): dark navy surface, light text, red focus ring.
    ".lang-select{display:inline-flex;align-items:center;gap:7px;"
    "height:42px;padding-inline:12px;border:1px solid rgb(255 255 255/.22);"
    "border-radius:999px;color:#fff;font-size:14px;font-weight:600;cursor:pointer;}"
    ".lang-select:hover{border-color:#fff;}"
    ".lang-select:focus-within{outline:2px solid #e0182d;outline-offset:2px;}"
    ".lang-select select{appearance:none;-webkit-appearance:none;background:transparent;"
    "border:0;outline:0;color:inherit;font:inherit;max-width:132px;cursor:pointer;}"
    ".lang-select select option{color:#0b1a33;}"
    # appearance:none removes the native dropdown arrow — a small
    # chevron on the label keeps it obvious this is a picker.
    ".lang-select::after{content:'';width:7px;height:7px;border-right:1.6px solid currentColor;"
    "border-bottom:1.6px solid currentColor;transform:rotate(45deg);margin-top:-3px;flex:none;}"
    # Topbar variant (owner order, Dec 5): the article topbar's
    # right cell is tight (Latest pill + select beside the war nav
    # row, which was already at the edge before the switcher). The
    # compact select has a fixed narrow width — the closed display
    # shows the current language's native name ("English" fits);
    # the opened list still shows all 30 native names. The war
    # row's column gap is tightened 10px -> 8px to give the nav
    # room (the 4px row gap and 13px links the Phase 36 test pins
    # are untouched).
    ".topbar .lang-select{padding-inline:10px;}"
    ".lang-select.compact select{width:64px;max-width:64px;}"
    # The compact topbar select is narrow — no chevron there (the
    # globe + pill already reads as a picker; the chevron would
    # cost width the war nav row does not have).
    ".lang-select.compact::after{display:none;}"
    "main.section-main{width:100%;max-width:1360px;margin:0 auto;"
    "padding:0 max(4vw,18px) 48px;}"
    # Article head (Phase 34; Phase 3 React redesign): mirrors
    # the SPA article head — centred 940px head, giant Libre Caslon
    # Display title, centred italic Libre Caslon Text dek, monogram
    # byline.
    ".story-head{max-width:940px;margin:0 auto;padding:48px 20px 8px;text-align:center;}"
    ".crumbs{display:flex;justify-content:center;gap:10px;font-size:13px;"
    "color:#5d697f;margin:0 0 26px;}"
    ".crumbs a{color:#5d697f;text-decoration:none;}"
    ".crumbs a:hover{color:#0b1a33;text-decoration:underline;}"
    ".story-tags{display:flex;flex-wrap:wrap;justify-content:center;gap:10px 16px;"
    "align-items:center;margin:0 0 18px;}"
    # Colour fix (Dec 5, owner report): the article title is a
    # story headline, so it is RED serif like every other story
    # headline (was dark ink while the homepage showed red).
    ".story-title{font-family:'Libre Caslon Display','Times New Roman',Georgia,serif;"
    "font-size:clamp(40px,5.6vw,78px);line-height:1.05;font-weight:400;color:#e0182d;"
    "letter-spacing:-.015em;margin:0;text-wrap:balance;overflow-wrap:break-word;}"
    ".story-dek{margin:22px auto 0;max-width:44ch;"
    "font-family:'Libre Caslon Text','Iowan Old Style',Georgia,serif;font-style:italic;"
    "font-size:clamp(19px,1.7vw,23px);line-height:1.45;color:#34425b;"
    "text-wrap:pretty;overflow-wrap:break-word;}"
    ".byline{display:inline-flex;align-items:center;gap:12px;margin-top:28px;text-align:left;}"
    ".monogram{display:inline-grid;place-items:center;width:44px;height:44px;flex:none;"
    "border-radius:50%;background:#0b1a33;color:#fff;"
    "font-family:'Libre Caslon Display','Times New Roman',Georgia,serif;font-size:19px;}"
    ".byline-name{font-weight:600;font-size:14.5px;margin:0;}"
    ".byline-role{display:flex;flex-wrap:wrap;gap:2px 12px;font-size:13px;color:#5d697f;margin:0;}"
    ".story-figure{max-width:1320px;margin:0 auto;padding:36px 20px 0;}"
    # Phase 8 (hero images, Dec 5, owner order): hero/lead images
    # must FIT — the whole image visible, the subject never cut
    # off. The 16/9 cover crop was slicing faces and subjects
    # (a square photo lost ~44% of its height). The image now
    # renders at its natural ratio, capped at 640px tall so a
    # portrait never pushes the body below the fold; `contain`
    # fits it whole inside that cap.
    ".story-figure img{display:block;width:100%;height:auto;max-height:640px;"
    "object-fit:contain;margin:0 auto;}"
    ".story-figure figcaption{margin-top:10px;font-size:13px;color:#5d697f;}"
    # Article body (Phase 34; Phase 3 React redesign): Libre
    # Caslon Text 19px/1.7, drop cap, 34px subheads — the SPA's
    # reading text, NOT the sans Phase 33 put here. The
    # 680px column is the reading measure.
    # Bottom padding is 16px (Phase 36, was 32px in Phase 35):
    # the dock clearance comes from the "More in" / Up next /
    # footer runway below the body, not this padding — the old
    # 32px plus the 72px "More in" top padding left a ~135px
    # dead gap before "More in" (visual check 2026-12-02). The
    # "More in" top padding is now 28px, so the heading sits
    # ~100px below the last body line. Mirrors the SPA
    # (`body:has(.dock)` rule).
    ".story-layout{max-width:680px;margin:0 auto;padding:40px 20px 16px;}"
    ".story-body{font-family:'Libre Caslon Text','Iowan Old Style',Georgia,serif;"
    "font-size:19px;line-height:1.7;color:#0b1a33;overflow-wrap:break-word;}"
    ".story-body>p{margin:0 0 1.15em;}"
    # Drop cap (Phase 41, T-09): gated by the .has-dropcap class
    # the renderers add only when the first paragraph is long
    # enough to contain the ~2-line float and opens with a letter
    # (see _dropcap_class) — a 2-line opener or a numeral opener
    # ("9 ...") used to let the float intrude into paragraph 2.
    ".story-body.has-dropcap>p:first-of-type::first-letter{float:left;"
    "font-family:'Libre Caslon Display','Times New Roman',Georgia,serif;"
    "font-size:4.2em;line-height:.8;margin:.06em .18em 0 0;color:#0b1a33;}"
    # End-mark (Phase 5): the SPA appends its red-7 end-mark after
    # the last body paragraph; the static page draws the same small
    # red mark in pure CSS. Scoped to a plain last paragraph, so a
    # trailing in-body link paragraph never carries it.
    # Phase 8 (A4.6/A4.10): a hyphenated compound in a headline
    # must not break after its hyphen — the break reads as a
    # mid-word split. Headlines wrap such compounds in .nb (see
    # _headline_html); the token text itself is unchanged (the
    # title stays verbatim), only the wrapping is constrained.
    ".nb{white-space:nowrap;}"
    ".story-body>p:not(.body-link):last-of-type::after{content:\"\";display:inline-block;"
    "width:.78em;height:.78em;margin-left:.35em;background:#e0182d;border-radius:2px;"
    "vertical-align:-.04em;}"
    ".story-body>h2{font-family:'Libre Caslon Display','Times New Roman',Georgia,serif;"
    "font-size:34px;line-height:1.1;font-weight:400;margin:1.5em 0 .5em;}"
    ".keypoints{margin:0 0 40px;padding:26px 30px;background:#f4f6f9;"
    "border:1px solid #dde3ec;border-radius:12px;font-family:'Libre Franklin','Helvetica Neue',Arial,"
    "system-ui,sans-serif;}"
    ".qa{max-width:680px;margin:28px auto 0;padding:20px 0 0;border-top:1px solid #dde3ec;}"
    ".qa h2{font-size:20px;margin:0 0 12px;}"
    ".qa h3{font-size:16px;margin:14px 0 4px;}"
    ".qa p{margin:0 0 10px;overflow-wrap:break-word;}"
    ".keypoints h2{font-size:13px;font-weight:600;color:#e0182d;margin:0 0 8px;}"
    ".keypoints ul{margin:0;padding:0;list-style:none;}"
    ".keypoints li{display:grid;grid-template-columns:24px minmax(0,1fr);gap:8px;"
    "padding:8px 0;font-size:16px;line-height:1.5;overflow-wrap:break-word;}"
    ".keypoints li::before{content:'✓';color:#0a7a52;font-weight:700;}"
    # More in section + Up next (Phase 34): the SPA's card rows,
    # replacing the Phase 30 text "Related coverage" list.
    ".more{max-width:1320px;margin:0 auto;padding:28px 20px 0;}"
    ".band-head{display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;"
    "gap:8px 16px;padding-top:14px;border-top:2px solid #0b1a33;margin-bottom:26px;}"
    ".band-head h2{font-family:'Libre Caslon Display','Times New Roman',Georgia,serif;"
    "font-size:clamp(30px,3vw,40px);line-height:1;font-weight:400;margin:0;}"
    ".band-head a{font-size:14px;font-weight:600;color:#0b1a33;text-decoration:none;}"
    ".band-head a:hover{color:#e0182d;}"
    ".more-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));"
    "gap:clamp(24px,3vw,40px);}"
    ".more-card img{width:100%;aspect-ratio:16/9;object-fit:cover;"
    "object-position:center 25%;border-radius:4px;}"
    # Phase 8 (A6.15): related cards are equal height — the
    # headline clamps to 3 lines over a 3-line min-height (the
    # section cards already do this), so the meta/dek align across
    # the row instead of the middle card's text sitting lower.
    # The image aspect is already fixed at 16/9 (above).
    ".more-card h3{font-family:'Libre Caslon Display','Times New Roman',Georgia,serif;"
    "font-size:22px;line-height:1.35;font-weight:400;margin:12px 0 6px;"
    "display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;"
    "overflow:hidden;min-height:calc(1.35em * 3);"
    "text-wrap:balance;overflow-wrap:break-word;}"
    # Phase 8 (A5.5): the More in card headlines are RED serif,
    # like the section cards — one headline colour everywhere. They
    # were dark ink (#0b1a33) while the SPA's related cards are red.
    ".more-card h3 a{color:#e0182d;text-decoration:none;}"    ".more-card h3 a:hover{color:#e0182d;text-decoration:underline;}"
    ".more-card .meta{font-size:13px;color:#5d697f;margin:0;}"
    ".next{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);"
    "gap:clamp(24px,4vw,64px);align-items:center;max-width:1320px;"
    # Phase 8 (A6.15-adjacent): the "Up next" block is one big link
    # wrapping the title — without color/text-decoration here, the
    # title inherits the red link colour + underline. The SPA's
    # .nextup already carries color:inherit;text-decoration:none.
    "margin:72px auto 120px;padding:36px 20px 0;border-top:2px solid #0b1a33;"
    "color:#0b1a33;text-decoration:none;}"
    ".next-label{font-size:13px;font-weight:600;color:#e0182d;margin:0 0 14px;}"
    ".next-title{font-family:'Libre Caslon Display','Times New Roman',Georgia,serif;"
    "font-size:clamp(32px,3.6vw,50px);line-height:1.05;font-weight:400;margin:0;"
    "display:-webkit-box;-webkit-line-clamp:4;-webkit-box-orient:vertical;"
    "overflow:hidden;text-wrap:balance;overflow-wrap:break-word;}"
    ".next-title a{color:#0b1a33;text-decoration:none;}"
    ".next-title a:hover{text-decoration:underline;}"
    ".next-dek{margin-top:14px;font-family:'Libre Caslon Text','Iowan Old Style',Georgia,serif;"
    "font-size:18px;line-height:1.5;color:#34425b;"
    "display:-webkit-box;-webkit-line-clamp:4;-webkit-box-orient:vertical;"
    "overflow:hidden;text-wrap:pretty;overflow-wrap:break-word;}"
    ".next-photo img{width:100%;aspect-ratio:3/2;object-fit:cover;border-radius:4px;}"
    # Reader dock (Phase 34): the SPA's fixed Listen / Save /
    # Share pill. Design/layout L-12: the buttons are real
    # client-side tools on the static page now (tiny inline script
    # next to the dock in _render_article_page) — no more dead
    # links to the SPA story anchor.
    # Design audit 2026-12-03 (R-10): the fixed dock sat 22px from
    # the viewport bottom with no safe-area allowance, so it could
    # sit under the iPhone home indicator.
    ".dock{position:fixed;left:50%;bottom:calc(22px + env(safe-area-inset-bottom,0px));"
    "transform:translateX(-50%);"
    "z-index:70;display:flex;align-items:center;gap:2px;padding:5px;"
    "border-radius:999px;background:#fff;border:1px solid #dde3ec;"
    "box-shadow:0 24px 60px -28px rgb(17 18 22/.4),0 2px 6px rgb(17 18 22/.06);}"
    ".dock a,.dock button{display:inline-flex;align-items:center;gap:8px;min-height:44px;"
    "padding:0 16px;border:0;border-radius:999px;background:transparent;"
    "font:inherit;font-size:14px;font-weight:600;color:#0b1a33;text-decoration:none;"
    "cursor:pointer;}"
    # Design audit 2026-12-03 (R-09): dock buttons were 42px tall;
    # 44px is the tap-target bar.
    ".dock a:hover,.dock button:hover{background:#f2f5f9;}"
    ".dock button[aria-pressed=\"true\"]{background:#e0182d;color:#fff;}"
    # Phase 8 (A6.7): the dock hides while the reader scrolls down
    # (it floated over body headings and related images) and
    # returns on scroll-up. The hide is a slide-down + fade, so it
    # never jumps; the pill keeps its translateX(-50%) centring.
    ".dock{transition:transform .25s ease,opacity .25s ease;}"
    ".dock-hide{transform:translateX(-50%) translateY(140%);opacity:0;"
    "pointer-events:none;}"
    # Reading-progress bar (Phase 5): the SPA StoryPage's 3px red
    # bar, pinned to the top of the viewport and filled by the
    # inline script in _render_article_page.
    ".progress{position:fixed;inset:0 0 auto;height:3px;z-index:80;pointer-events:none;}"
    ".progress i{display:block;height:100%;background:#e0182d;transform:scaleX(0);"
    "transform-origin:0 50%;}"
    ".section-head{border-top:2px solid #0b1a33;padding-top:14px;margin-top:28px;}"
    # Phase 8 (A1.3): the shared .crumbs is centred (right for the
    # centred article head), but a section head is left-aligned —
    # the breadcrumb sat in the middle while the H1 sat at the left
    # on all 19 hub pages. Left-align it here only; the article
    # head keeps its centred crumbs.
    ".section-head .crumbs{justify-content:flex-start;}"
    ".section-head h1{font-family:'Libre Caslon Display','Times New Roman',Georgia,serif;"
    "font-size:clamp(30px,3vw,40px);line-height:1;margin:0 0 8px;font-weight:400;}"
    # Phase 4: the topic eyebrow ("War & Conflicts") above the H1 —
    # the SPA TopicPage's .kick, in the static sheet's terms.
    ".section-head .eyebrow{font-family:'Libre Franklin',system-ui,sans-serif;"
    "font-size:13px;font-weight:600;color:#e0182d;text-transform:uppercase;"
    "letter-spacing:.08em;margin:0 0 8px;}"
    ".section-head .blurb{font-size:19px;line-height:1.5;color:#34425b;margin:0 0 14px;}"
    ".section-head .count{font-size:13px;color:#5d697f;margin:0;}"
    # Homepage head (Phase 40, E3): the same ruled head as a
    # section page, with the slogan as the blurb. The lead story
    # reuses .story-feature and the rest reuse .section-grid /
    # .section-card, so the homepage reads like a section page
    # with the whole front page in it.
    ".home-head{border-top:2px solid #0b1a33;padding-top:14px;margin-top:28px;}"
    ".home-head h1{font-family:'Libre Caslon Display','Times New Roman',Georgia,serif;"
    "font-size:clamp(34px,4vw,52px);line-height:1;font-weight:400;margin:0 0 8px;}"
    ".home-head .blurb{font-size:19px;line-height:1.5;color:#34425b;margin:0 0 14px;}"
    ".home-head .count{font-size:13px;color:#5d697f;margin:0;}"
    # Phase 8 (A5.3): the lead is two columns — photo left,
    # headline right (the SPA's .s-lead layout). A full-width
    # photo put the headline below the fold at 869px even with
    # the 560px cap; beside the photo the headline is visible on
    # first paint. One column on phones.
    ".story-feature{display:grid;grid-template-columns:7fr 5fr;"
    "gap:clamp(20px,3vw,40px);align-items:center;margin:26px 0 8px;}"
    # Phase 8 (hero images, Dec 5, owner order): the section lead
    # must FIT — the whole image visible, the subject never cut
    # off. Natural ratio, capped at 560px tall; `contain` fits it
    # whole inside that cap. (Card thumbnails keep `cover`: a
    # uniform grid needs uniform slots.)
    ".story-feature img{display:block;width:100%;height:auto;max-height:560px;"
    "object-fit:contain;margin:0 auto;border-radius:4px;}"
    ".story-feature h2{font-family:'Libre Caslon Display','Times New Roman',Georgia,serif;"
    "font-size:clamp(26px,3vw,34px);line-height:1.2;margin:16px 0 8px;font-weight:400;}"
    # Phase 8 (A5.5): the feature headline is RED serif, like the
    # section cards (Batch 2 made .section-card h3 a red) — one
    # headline colour everywhere. It was dark ink (#0b1a33) while
    # the SPA feature headline is white-on-photo / red elsewhere.
    ".story-feature h2 a{color:#e0182d;text-decoration:none;}"    ".story-feature h2 a:hover{color:#e0182d;text-decoration:underline;}"
    ".story-feature .meta{font-size:13px;color:#5d697f;margin:0 0 6px;}"
    ".story-feature .dek{font-family:'Libre Caslon Text','Iowan Old Style',Georgia,serif;"
    "font-size:17px;line-height:1.5;color:#34425b;margin:0;overflow-wrap:break-word;}"
    ".tag{display:inline-block;font-size:13px;font-weight:600;color:#e0182d;"
    "margin:0 0 6px;text-decoration:none;}"
    "a.tag:hover{text-decoration:underline;text-underline-offset:3px;}"
    # Section / topic card grid (Phase 37): 3 columns on desktop,
    # 2 on tablet, 1 on mobile — the river list is gone. Every
    # card is image-on-top at 16/9, so the images line up; the
    # title is clamped to 3 lines over a 3-line min-height, so the
    # date and dek start at the same height in every card of a
    # row. Mirrors the article pages' .more-grid cards and the
    # SPA's .section-card-grid.
    ".section-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));"
    "gap:clamp(24px,3vw,40px);margin-top:32px;}"
    ".section-card{display:flex;flex-direction:column;min-width:0;}"
    ".section-card .card-photo{display:block;}"
    ".section-card .card-photo img{width:100%;aspect-ratio:16/9;object-fit:cover;"
    "object-position:center 25%;border-radius:4px;}"
    ".section-card .no-photo{display:grid;place-items:center;aspect-ratio:16/9;"
    "background:#f2f5f9;border-radius:4px;text-decoration:none;}"
    ".section-card .no-photo span{font-family:'Libre Caslon Display','Times New Roman',"
    "Georgia,serif;font-size:64px;line-height:1;color:#e0182d;opacity:.3;}"
    ".section-card .card-body{display:flex;flex-direction:column;flex:1;}"
    ".section-card .tag{margin:12px 0 6px;}"
    ".section-card h3{font-family:'Libre Caslon Display','Times New Roman',Georgia,serif;"
    "font-size:22px;line-height:1.35;margin:0 0 6px;font-weight:400;"
    "display:-webkit-box;-webkit-line-clamp:5;-webkit-box-orient:vertical;"
    "overflow:hidden;min-height:calc(1.35em * 3);"
    "text-wrap:balance;overflow-wrap:break-word;}"
    # Colour fix (Dec 5, owner report): card headlines are RED
    # serif, matching the homepage's red serif headlines — one
    # headline colour everywhere. They were dark ink (#0b1a33)
    # while the homepage showed red, so the two never matched.
    ".section-card h3 a{color:#e0182d;text-decoration:none;}"
    ".section-card h3 a:hover{color:#e0182d;text-decoration:underline;}"
    ".section-card .meta{font-size:13px;color:#5d697f;margin:0 0 6px;}"
    ".section-card .dek{font-family:'Libre Caslon Text','Iowan Old Style',Georgia,serif;"
    "font-size:15px;line-height:1.5;margin:0;color:#34425b;"
    "display:-webkit-box;-webkit-line-clamp:6;-webkit-box-orient:vertical;"
    "overflow:hidden;text-wrap:pretty;overflow-wrap:break-word;}"
    # Phase 8 (A5.8): the empty state is a real panel, not plain
    # grey text — mist background, border, radius, padding,
    # matching the Key Points panel. On an empty hub page the
    # covers box is full width too (it was 760px in a 1320px
    # column, leaving ~42% blank).
    ".empty{background:#f4f6f9;border:1px solid #dde3ec;"
    "border-radius:12px;padding:26px 30px;margin:0 0 28px;"
    "font-size:17px;line-height:1.6;color:#0b1a33;}"
    ".hub-empty .hub-outline{max-width:none;}"    # Reader dock (Phase 34): the SPA's fixed Listen / Save /
    # Share pill — on a static page the tools live in the app, so
    # each button links to the SPA story where it works. This
    # replaces the Phase 33 article-tools text nav.
    ".site-footer{border-top:1px solid rgb(255 255 255/.13);background:#040a16;color:#c9d2e3;"
    "padding:48px 0 24px;margin-top:48px;}"
    ".footer-grid{width:100%;max-width:1360px;margin:0 auto;"
    "padding:0 max(4vw,18px);display:grid;"
    "grid-template-columns:minmax(0,2fr) minmax(0,1fr) minmax(0,1fr) minmax(0,1fr);"
    "gap:40px;}"
    ".footer-about{display:flex;flex-direction:column;gap:16px;}"
    ".footer-mark{width:44px;height:44px;}"
    ".footer-tagline{font-family:'Libre Caslon Text',Georgia,'Times New Roman',serif;font-style:italic;color:#fff;"
    "font-size:24px;line-height:1.15;max-width:22ch;margin:0;}"
    ".footer-note{max-width:46ch;color:#8f9cb5;font-size:14px;margin:0;}"
    ".footer-col{display:flex;flex-direction:column;gap:2px;align-items:flex-start;}"
    ".footer-col h2{font-size:13px;font-weight:600;color:#8f9cb5;margin:0 0 12px;}"
    ".footer-col a{display:flex;align-items:center;min-height:44px;padding:5px 0;"
    "font-size:15px;color:#fff;text-decoration:none;}"
    # Design audit 2026-12-03 (R-09): footer links were ~25px tall
    # (padding 5px 0) — below the 24px WCAG minimum in height and
    # far below the 44px tap-target bar.
    ".footer-col a:hover{color:#e0182d;}"
    ".footer-giant{display:flex;align-items:center;width:100%;max-width:1360px;"
    "margin:32px auto 0;padding:0 max(4vw,18px);"
    "font-size:clamp(26px,3.4vw,40px);line-height:.9;color:#fff;overflow:hidden;}"
    ".footer-giant .logo-us{font-size:1em;}"
    ".footer-giant .logo-news{font-size:1.14em;}"
    ".footer-giant-mark{width:.95em;height:.95em;margin-left:.08em;}"
    ".footer-base{display:flex;flex-wrap:wrap;justify-content:space-between;"
    "gap:8px 24px;width:100%;max-width:1360px;margin:20px auto 0;"
    "padding:18px max(4vw,18px) 0;border-top:1px solid rgb(255 255 255/.13);"
    "font-size:13px;color:#8f9cb5;}"
    "@media (max-width:1100px){"
    ".masthead-nav,.masthead-nav-war{justify-content:flex-start;}"
    # Design audit 2026-12-03 (R-02): home/section pages had no
    # persistent navigation — the masthead scrolled away and nothing
    # replaced it. The masthead is sticky at <=1100px (logo
    # compacted so the sticky chrome stays small); the nav rows
    # never scroll away.
    ".masthead{position:sticky;top:0;z-index:60;background:#060d1c;}"
    ".masthead-logo{padding:12px 20px 10px;}"
    ".masthead .logo{font-size:32px;}"
    ".footer-grid{grid-template-columns:repeat(2,minmax(0,1fr));}"
    ".section-grid{grid-template-columns:repeat(2,minmax(0,1fr));}"
    # Design audit 2026-12-03 (R-03): "More in" had no 2-column
    # step — 3 skinny cards through 641-1100px. Mirrors
    # .section-grid: 2 columns here, 1 column at <=860px.
    ".more-grid{grid-template-columns:repeat(2,minmax(0,1fr));}"
    # .next is 2 columns by default (text + photo) and only stacks
    # at <=640px; the rule pins the tablet step explicitly so the
    # 1100px block states the whole tablet grid.
    ".next{grid-template-columns:repeat(2,minmax(0,1fr));}"
    # Design audit 2026-12-03 (R-01 + R-02): the topbar is a
    # 3-child grid that became 2 columns here, so the "Latest" pill
    # wrapped onto a second row under the logo — the middle item
    # (.topbar-navs) was empty at this width (both rows
    # display:none) yet still occupied its grid cell. Fix: the nav
    # rows are KEPT (scrollable, like .masthead-nav) and moved to a
    # full-width second row, so logo + Latest stay on row 1 and the
    # article page keeps persistent navigation.
    ".topbar-inner{grid-template-columns:auto auto auto;grid-template-rows:auto auto;"
    "justify-content:space-between;min-height:0;padding-top:8px;padding-bottom:8px;}"
    ".topbar-latest{grid-column:2;grid-row:1;}"
    ".topbar .lang-select{grid-column:3;grid-row:1;}"
    ".topbar-navs{grid-column:1/-1;grid-row:2;}"
    ".topbar-nav,.topbar-nav-war{display:flex;}}"
    # Single column below 860px (Phase 41, T-10): no row to align
    # to, so the 3-line title min-height is just a hole under
    # short titles — drop it; and the dek clamp serves no purpose
    # in a stacked list either, so the full dek shows (0 mobile
    # dek truncations, measured over all 462 cards).
    "@media (max-width:860px){"
    # Phase 8 (A5.3): the two-column lead stacks on phones.
    ".story-feature{grid-template-columns:1fr;}"
    ".section-grid{grid-template-columns:minmax(0,1fr);}"
    ".section-card h3{min-height:0;}"
    ".section-card .dek{display:block;-webkit-line-clamp:unset;overflow:visible;}"
    ".more-grid{grid-template-columns:minmax(0,1fr);}"
    ".next{grid-template-columns:minmax(0,1fr);}}"
    "@media (max-width:640px){"
    ".footer-grid{grid-template-columns:minmax(0,1fr);}"
    ".more-grid{grid-template-columns:minmax(0,1fr);}"
    ".next{grid-template-columns:minmax(0,1fr);}"
    # Up next stacks below 640px (Phase 41, T-16): no photo column
    # to bound the block against, so the 4-line clamps come off
    # and the full next title/dek show.
    ".next-title{display:block;-webkit-line-clamp:unset;overflow:visible;}"
    ".next-dek{display:block;-webkit-line-clamp:unset;overflow:visible;}}"
    # Design audit 2026-12-03 (R-12): the article head kept its
    # 48px desktop top padding on phones (~20px dead space above
    # every story title). 28px at <=760px, matching the SPA.
    "@media (max-width:760px){.story-head{padding-top:28px;}}"
    # Language switcher (owner order, Dec 5): on phones the
    # masthead's top-right select is compact (no globe icon, capped
    # width) so it never crowds the centred logo. A separate 760px
    # block (the story-head rule above is pinned verbatim by R-12).
    "@media (max-width:760px){"
    ".masthead .lang-select{top:10px;right:12px;height:36px;padding-inline:10px;gap:0;}"
    ".masthead .lang-select svg{display:none;}"
    ".masthead .lang-select select{max-width:84px;font-size:13px;}}"
    # Hub outline + coverage data (site-hubs, #4/#12): two matching
    # guide panels under the blurb — the outline ("What this page
    # covers") and the "Coverage on this page" box — both in the
    # site's warm-grey panel language, so they read as one designed
    # unit above the card grid instead of loose prose. Headings stay
    # H2s (SEO) but are styled smaller; outline entries are
    # separated by hairlines.
    ".hub-outline{max-width:760px;margin:28px 0 16px;padding:20px 22px 14px;"
    "border:1px solid #dde3ec;background:#f2f5f9;}"
    ".hub-outline .hub-outline-label{margin:0 0 2px;font-size:12px;font-weight:700;"
    "letter-spacing:.12em;text-transform:uppercase;color:#e0182d;}"
    ".hub-outline h2{font-family:'Libre Caslon Display','Times New Roman',"
    "Georgia,serif;font-size:20px;line-height:1.3;margin:16px 0 4px;"
    "border-top:1px solid #dde3ec;padding-top:14px;}"
    ".hub-outline h2:first-of-type{margin-top:10px;border-top:0;padding-top:0;}"
    ".hub-outline p{margin:0 0 6px;color:#34425b;font-size:15px;line-height:1.6;}"
    ".hub-outline p:last-child{margin-bottom:0;}"
    ".hub-data{max-width:760px;margin:0 0 28px;padding:20px 22px 16px;"
    "border:1px solid #dde3ec;background:#f2f5f9;}"
    ".hub-data h2{font-family:'Libre Caslon Display','Times New Roman',"
    "Georgia,serif;font-size:20px;line-height:1.3;margin:0 0 8px;}"
    ".hub-data p{margin:0 0 10px;color:#34425b;font-size:15px;line-height:1.6;}"
    ".hub-data ul{margin:0;padding-left:20px;}"
    ".hub-data li{margin:0 0 6px;line-height:1.55;}"
    # Design/layout T-12: the date suffix on a hub-list item must
    # stay attached to its title — the dash + date never wraps
    # alone onto a following line.
    ".hub-data .hub-data-date{white-space:nowrap;}"
    # Design audit 2026-12-03 (R-04): the pagination nav had ZERO
    # CSS rules — plain red underlined links wrapping over ~3 lines
    # at 390px, ~25px tap height. Now a wrapping flex row of
    # 44px-tall buttons; the current page is a solid #e0182d chip.
    ".pagination{display:flex;flex-wrap:wrap;align-items:center;gap:8px;"
    "margin:36px 0 0;}"
    # The pagination nav's emitted classes are named explicitly
    # (.page-prev / .page-num / .page-current are all <a> inside
    # .pagination, so the declarations are shared — the selector
    # list states the markup/CSS contract).
    ".pagination a,.pagination .page-prev,.pagination .page-num,.pagination .page-current{display:inline-flex;align-items:center;"
    "justify-content:center;min-width:44px;min-height:44px;padding:8px 14px;"
    "border:1px solid #dde3ec;border-radius:6px;font-size:14px;font-weight:600;"
    "color:#0b1a33;text-decoration:none;}"
    ".pagination a:hover{border-color:#0b1a33;}"
    ".pagination .page-current{background:#e0182d;border-color:#e0182d;color:#fff;}"
)

# Externalised (2026-12-14 Semrush low text/HTML 1039): inline
# chrome CSS on every page crushed text/HTML ratio. One cached
# stylesheet; 404 keeps inline (self-contained pin).
_CHROME_CSS_NAME = f"chrome-{zlib.crc32(_CHROME_CSS.encode()):08x}.css"
_CHROME_CSS_LINK = f'<link rel="stylesheet" href="/assets/{_CHROME_CSS_NAME}">'


def _mark_svg(css_class: str) -> str:
    """The red 7 tile (same mark as the SPA logo / favicon), inlined
    so static pages need no external asset. Sized by the CSS class:
    ``logo-mark`` scales with the wordmark, ``footer-mark`` is 44px,
    ``footer-giant-mark`` scales with the giant wordmark."""
    return (f"<svg class=\"{css_class}\" viewBox=\"0 0 40 40\" "
            "role=\"img\" aria-hidden=\"true\">"
            "<rect width=\"40\" height=\"40\" rx=\"11\" fill=\"#E0182D\"/>"
            "<path d=\"M9.5 9.2H30.8V14.1L20.6 31.2H14.3L24.3 14.6H9.5Z\" "
            "fill=\"#fff\"/>"
            "<rect x=\"17\" y=\"19.6\" width=\"15\" height=\"1.7\" fill=\"#E0182D\"/>"
            "<rect x=\"17\" y=\"24.2\" width=\"15\" height=\"1.7\" fill=\"#E0182D\"/>"
            "<polygon points=\"12.40,21.50 13.31,23.95 15.92,24.06 "
            "13.87,25.68 14.57,28.19 12.40,26.75 10.23,28.19 10.93,25.68 "
            "8.88,24.06 11.49,23.95\" fill=\"#fff\"/></svg>")


def _static_masthead(active_kind=None, active_slug=None) -> str:
    """Shared masthead for every static page (Phase 33): the big
    USNews7 wordmark + red 7 tile and the TWO-LINE menu — line 1 is
    Home + every section (World, U.S., …, AI, …, Opinion), line 2 is
    the "War & Conflicts" label + every war topic — all real static
    URLs, never hash anchors. ``active_kind`` / ``active_slug``
    mark the current page's link (``aria-current="page"``):
    ("section", sid), ("topic", slug), ("home", None) for the
    homepage, or None. Mirrors the SPA
    Masthead (frontend/src/components/Masthead.jsx)."""
    def _link(url, label, current):
        cur = " aria-current=\"page\"" if current else ""
        return f"<a href=\"{esc(url)}\"{cur}>{esc(label)}</a>"

    line1 = [_link("/", "Home", active_kind == "home")]
    for sid in SECTION_ORDER:
        line1.append(_link(f"/{sid}/", SECTION_INFO[sid][0],
                           active_kind == "section"
                           and active_slug == sid))
    line2 = ["<span class=\"nav-row-label\">War &amp; Conflicts</span>"]
    for slug, (_, label, _) in TOPIC_PAGES.items():
        line2.append(_link(f"/topic/{slug}/", label,
                           active_kind == "topic"
                           and active_slug == slug))
    return ("<header class=\"masthead\">"
            "<a class=\"masthead-logo\" href=\"/\" aria-label=\"USNews7 home\">"
            "<span class=\"logo\"><span class=\"logo-us\">US</span>"
            f"<span class=\"logo-news\">News</span>{_mark_svg('logo-mark')}</span></a>"
            f"{_lang_select_html()}"
            "<nav class=\"masthead-nav\" aria-label=\"Sections\">"
            + "".join(line1) + "</nav>"
            "<nav class=\"masthead-nav-war\" aria-label=\"War and conflicts\">"
            + "".join(line2) + "</nav></header>")


def _static_topbar(active_kind=None, active_slug=None) -> str:
    """Compact top bar for static article pages (Phase 34): the
    SPA TopBar (frontend/src/components/TopBar.jsx) — the small
    23px wordmark, the same TWO-LINE menu as the masthead (line 1
    Home + every section, line 2 War & Conflicts + every war
    topic), and a Latest pill linking back to the app homepage.
    The old article layout the owner screenshotted is the SPA
    article page, whose header is this TopBar — not the big
    masthead, which belongs to the homepage. Section/topic pages
    keep the big masthead (Phase 33, owner-accepted)."""
    def _link(url, label, current):
        cur = " aria-current=\"page\"" if current else ""
        return f"<a href=\"{esc(url)}\"{cur}>{esc(label)}</a>"

    line1 = ["<a href=\"/\">Home</a>"]
    for sid in SECTION_ORDER:
        line1.append(_link(f"/{sid}/", SECTION_INFO[sid][0],
                           active_kind == "section"
                           and active_slug == sid))
    line2 = ["<span class=\"nav-row-label\">War &amp; Conflicts</span>"]
    for slug, (_, label, _) in TOPIC_PAGES.items():
        line2.append(_link(f"/topic/{slug}/", label,
                           active_kind == "topic"
                           and active_slug == slug))
    return ("<header class=\"topbar\">"
            "<div class=\"topbar-inner\">"
            "<a class=\"topbar-logo\" href=\"/\" aria-label=\"USNews7 home\">"
            "<span class=\"logo\"><span class=\"logo-us\">US</span>"
            f"<span class=\"logo-news\">News</span>{_mark_svg('logo-mark')}</span></a>"
            "<nav class=\"topbar-navs\" aria-label=\"Sections and war topics\">"
            "<span class=\"topbar-nav\">" + "".join(line1) + "</span>"
            "<span class=\"topbar-nav-war\">" + "".join(line2) + "</span>"
            "</nav>"
            "<a class=\"topbar-latest\" href=\"/\">Latest</a>"
            f"{_lang_select_html(compact=True)}"
            "</div></header>")


def _static_footer() -> str:
    """Shared footer for every static page (Phase 33): four columns
    (About, Sections, War & Conflicts, Your news), the normal-sized
    wordmark (26–40px, owner order 2026-12-02 — never the old
    64–214px banner) and the © base line. Mirrors the SPA Footer."""
    sections = "".join(
        f"<a href=\"/{sid}/\">{esc(SECTION_INFO[sid][0])}</a>"
        for sid in SECTION_ORDER)
    topics = "".join(
        f"<a href=\"/topic/{slug}/\">{esc(label)}</a>"
        for slug, (_, label, _) in TOPIC_PAGES.items())
    return ("<footer class=\"site-footer\">"
            "<div class=\"footer-grid\">"
            "<div class=\"footer-about\">"
            f"{_mark_svg('footer-mark')}"
            "<p class=\"footer-tagline\">News from around the world, "
            "as it happens. Seven stories to know, every morning.</p>"
            "<p class=\"footer-note\">Owner and editor: "
            f"{SITE_OWNER_NAME}. Contact: "
            f"{CONTACT_EMAIL_LINK}</p>"
            "</div>"
            "<nav class=\"footer-col\" aria-label=\"Sections\">"
            f"<h2>Sections</h2>{sections}</nav>"
            "<nav class=\"footer-col\" aria-label=\"War and conflicts\">"
            f"<h2>War &amp; Conflicts</h2>{topics}</nav>"
            "<nav class=\"footer-col\" aria-label=\"Your news\">"
            "<h2>Your news</h2>"
            "<a href=\"/\">Home</a>"
            "<a href=\"/#saved\">Saved stories</a>"
            "<a href=\"/about/\">About USNews7</a>"
            "<a href=\"/newsroom/\">Newsroom</a>"
            "<a href=\"/contact/\">Contact</a>"
            "<a href=\"/corrections/\">Corrections</a>"
            "<a href=\"/editorial-policy/\">Editorial policy</a>"
            "<a href=\"/author/nadeem/\">Nadeem, opinion author</a>"
            "<a href=\"/privacy/\">Privacy</a></nav>"
            "</div>"
            "<div class=\"footer-giant\" aria-hidden=\"true\">"
            "<span class=\"logo-us\">US</span>"
            "<span class=\"logo-news\">News</span>"
            f"{_mark_svg('footer-giant-mark')}</div>"
            "<div class=\"footer-base\">"
            # Phase 8 (A1.5): the copyright was two separate spans
            # with no separator — it read as two fragments and
            # split over two lines on hub pages. One line, one
            # separator, so it reads and wraps as a single sentence.
            # The photo-credit wording is Fix #25's honest form
            # (a credit line appears where one was supplied).
            "<span>© 2026 USNews7.com · Photos carry a credit line "
            "where one was supplied with the image.</span>"
            "</div></footer>")


def _render_static_page(*, path: str, page_title: str,
                        description: str, heading: str, intro: str,
                        sections: tuple, site_url: str,
                        brand: str) -> str:
    """One trust page (Fix #60, E-E-A-T): ``/about/``,
    ``/contact/``, ``/corrections/``, ``/privacy/``,
    ``/newsroom/``. Same chrome as the article pages (compact
    top bar, centred head, 680px reading column, shared footer
    with links to all five pages), self-canonical, meta
    description, WebPage + BreadcrumbList JSON-LD. Every claim
    is one the site itself can stand behind: the named
    owner/editor and contact email are owner-supplied; no other
    staff names, invented credentials or third-party source
    names (no-source-mention rule).
    ``sections`` is ``((heading, (paragraph, ...)), ...)``.
    Paragraphs are trusted HTML written in :data:`_STATIC_PAGES`
    (plain text plus the occasional link to the site's own pages
    or the newsroom's X profile) — they are rendered as-is and
    never escaped, so new paragraphs must be written as HTML,
    not pasted from untrusted text."""
    canonical = f"{site_url.rstrip('/')}{path}"
    head = ["<!DOCTYPE html>", "<html lang=\"en\">", "<head>",
            "<meta charset=\"utf-8\">",
            "<meta name=\"viewport\" content=\"width=device-width, "
            "initial-scale=1, viewport-fit=cover\">",
            f"<title>{esc(page_title)}</title>",
            f"<meta name=\"description\" content=\"{esc(description)}\">",
            f"<link rel=\"canonical\" href=\"{esc(canonical)}\">",
            "<meta name=\"robots\" content=\"index, follow, "
            "max-image-preview:large\">",
            "<meta property=\"og:type\" content=\"website\">",
            f"<meta property=\"og:title\" content=\"{esc(page_title)}\">",
            "<meta property=\"og:description\" "
            f"content=\"{esc(description)}\">",
            f"<meta property=\"og:url\" content=\"{esc(canonical)}\">",
            "<meta property=\"og:site_name\" "
            f"content=\"{esc(brand)}\">",
            "<meta property=\"og:image\" "
            f"content=\"{site_url.rstrip('/')}/og-image.png\">",
            "<meta name=\"twitter:card\" "
            "content=\"summary_large_image\">",
            f"<meta name=\"twitter:title\" content=\"{esc(page_title)}\"><meta name=\"twitter:description\" "
            f"content=\"{esc(description)}\"><meta name=\"twitter:image\" "
            f"content=\"{site_url.rstrip('/')}/og-image.png\">",
            _CHROME_CSS_LINK, IMAGE_PRECONNECT,
            _json_ld_script({
                "@context": "https://schema.org",
                "@type": "WebPage",
                "name": page_title,
                "description": description,
                "url": canonical,
                "isPartOf": {"@type": "WebSite", "name": brand,
                             "url": f"{site_url.rstrip('/')}/"},
                "publisher": _publisher_json_ld(site_url, brand),
                "inLanguage": "en",
            }),
            _json_ld_script({
                "@context": "https://schema.org",
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {"@type": "ListItem", "position": 1,
                     "name": "Home",
                     "item": f"{site_url.rstrip('/')}/"},
                    {"@type": "ListItem", "position": 2,
                     "name": heading, "item": canonical},
                ],
            }),
            GA4_TAG,
            "</head>"]
    body = ["<body>",
            _static_masthead(),
            "<main>",
            "<div class=\"story-head\">",
            "<nav class=\"crumbs\" aria-label=\"Breadcrumb\">"
            "<a href=\"/\">Home</a> / "
            f"<span>{esc(heading)}</span></nav>",
            f"<h1 class=\"story-title\">{esc(heading)}</h1>",
            f"<p class=\"story-dek\">{esc(intro)}</p>",
            "</div>",
            "<div class=\"story-layout\"><div class=\"story-body"
            f"{_dropcap_class([sections[0][1][0]] if sections and sections[0][1] else [])}\">"]
    for section_heading, paragraphs in sections:
        body.append(f"<h2>{esc(section_heading)}</h2>")
        for paragraph in paragraphs:
            body.append(f"<p>{paragraph}</p>")
    body.append("</div></div>")
    body.append("</main>")
    body.append(_static_footer())
    body.append("</body>")
    body.append("</html>")
    return "\n".join(head + body) + "\n"


#: The five trust pages (Fix #60). Paragraphs are plain text
#: except for the links written out here as escaped HTML — the
#: only links on these pages are the site's own pages and the
#: newsroom's X profile, both real. No source names, no invented
#: credentials, no invented contact address.
_STATIC_PAGES: tuple = (
    ("about", "About USNews7 — News from around the world, as it happens",
     "About USNews7 — an automated newsroom publishing full "
     "stories from around the world, as they happen.",
     "About USNews7",
     "USNews7 is an automated newsroom. Every story on this site "
     "is a full-length rewrite, written in the newsroom's own "
     "words from the day's reporting, and published as it happens.",
     (("How stories are made",
       ("Stories are collected from four major international news "
        "feeds and rewritten in the newsroom's own words. Every "
        "rewrite is checked before it publishes: the story must "
        "carry its full body on the page, a real photograph, and "
        "facts only from the reporting it is based on — no "
        "invented quotes, no fabricated experience, no made-up "
        "detail. A story that fails a check does not publish.",
        "Stories are published continuously, newest first, and "
        "each one carries the date it was published.",
        ),
       ),
      ("What we cover",
       ("World, U.S., Politics, Business, Tech, AI, Science, "
        "Health, Sports, Culture and Opinion, plus standing "
        "coverage of the major wars and conflicts: Iran vs "
        "America, Iran vs Israel, Ukraine vs Russia, Israel vs "
        "Gaza, Sudan vs RSF, Myanmar vs Rebels, Yemen vs Houthis "
        "and Syria vs Rebels.",
        ),
       ),
      ("Who writes it",
       ("Stories are written by the USNews7 Newsroom and carry "
        "that byline: the newsroom publishes as one desk. "
        "Opinion pieces are the exception: they are bylined "
        "with their author's name, "
        "<a href=\"/author/nadeem/\">Nadeem</a>.",
        "USNews7 is owned and edited by Nadeem Tanwari. "
        "Contact him at <!--email_off-->"
        "<a href=\"mailto:lawmint2018@gmail.com\">"
        "lawmint2018@gmail.com</a><!--/email_off-->. "
        "Questions about the newsroom "
        "belong on the <a href=\"/contact/\">contact page</a>; "
        "mistakes belong on the "
        "<a href=\"/corrections/\">corrections page</a>.",
        ),
       ),
      ("How to read the site",
       ("The homepage carries the major stories of the day. "
        "Every section — World, U.S., Politics, Business, Tech, "
        "AI, Science, Health, Sports, Culture and Opinion — has "
        "its own page, newest first, and every war and conflict "
        "topic has a standing page of its own.",
        "Every story opens as a full article on this site, with "
        "its whole body and a real photograph. Nothing here is "
        "excerpt-only: a story you can open is a story you can "
        "read to the end.",
        "Stories are published continuously, as they happen. "
        "The newest stories are always first, on the homepage "
        "and on every section page.",
        ),
       ),
      ("Standards",
       ("Every story must pass the same checks before it "
        "publishes. It must carry its full body on the page. "
        "It must carry a real photograph that matches the story. "
        "And it must stick to the facts of the reporting it is "
        "based on — no invented quotes, no fabricated "
        "experience, no made-up detail. A story that fails a "
        "check does not publish.",
        "Headlines are kept as they were reported. The body is "
        "written in the newsroom's own words, keeping the facts "
        "and dropping nothing the reader needs.",
        ),
       ),
      ("What this site is not",
       ("There is no paywall. There is no sign-up, no account, "
        "no comment section and no newsletter. Reading is free, "
        "and the site does not ask readers for a name, an email "
        "address or any other personal detail.",
        "The site carries no shopping or deals content. It does "
        "not republish reporting from behind a paywall, and it "
        "does not run stories that are only a paragraph long.",
        ),
       ),
      ),
     ),
    ("newsroom", "USNews7 Newsroom — How Stories Are Made and Checked",
     "The USNews7 newsroom — the desk that writes every story on "
     "this site, and how it works.",
     "Newsroom",
     "The USNews7 newsroom is the desk that writes every story "
     "on this site. It works in the open about how it works: "
     "what follows is the whole process.",
     (("Desks",
       ("One desk covers each section of the site: World, U.S., "
        "Politics, Business, Tech, AI, Science, Health, Sports, "
        "Culture and Opinion — and the standing war and conflict "
        "topics.",
        ),
       ),
      ("How a story is produced",
       ("1. Collect — the day's reporting is gathered from four "
        "major international news feeds.",
        "2. Rewrite — the story is rewritten in the newsroom's "
        "own words, keeping the facts and dropping nothing the "
        "reader needs.",
        "3. Check — before anything publishes, the story must "
        "have its full body on the page, a real photograph, and "
        "facts only from the reporting it is based on.",
        "4. Publish — the story goes live as it happens, newest "
        "first.",
        ),
       ),
      ("Bylines",
       ("Every news story carries the byline “By USNews7 Newsroom”. "
        "Opinion pieces carry the byline “By Nadeem”.",
        ),
       ),
      ("Corrections",
       ("When a published story gets a fact wrong, the story is "
        "fixed and the fix is listed on the "
        "<a href=\"/corrections/\">corrections page</a>.",
        ),
       ),
      ("Standards",
       ("Every story must pass the same checks before it "
        "publishes. It must carry its full body on the page, a "
        "real photograph that matches the story, and facts only "
        "from the reporting it is based on. No invented quotes, "
        "no fabricated experience, no made-up detail. A story "
        "that fails a check does not publish.",
        "Headlines are kept as they were reported. The body is "
        "written in the newsroom's own words, keeping the facts "
        "and dropping nothing the reader needs.",
        ),
       ),
      ("How stories are chosen",
       ("The desk follows the day's major reporting and "
        "publishes the stories that matter most, newest first. "
        "The homepage carries the major stories; each section "
        "and each war and conflict topic has its own page.",
        "A story is published as it happens, not held for a "
        "daily edition. The newest stories are always first.",
        ),
       ),
      ("What the newsroom does not publish",
       ("The newsroom does not publish excerpt-only stories — "
        "every story on the site can be read in full here. It "
        "does not publish shopping or deals roundups, and it "
        "does not copy reporting from behind a paywall.",
        "A story that is too short to stand on its own, or that "
        "has no real photograph, does not publish until it can "
        "meet the checks above.",
        ),
       ),
      ),
     ),
    ("contact", "Contact USNews7 — Questions, Tips and Corrections",
     "Contact USNews7 — how to reach the newsroom.",
     "Contact",
     "USNews7 is owned and edited by Nadeem Tanwari. "
     "Email the newsroom, or reach it on X.",
     (("Email",
       ("Email the owner and editor, Nadeem Tanwari, at "
         "<!--email_off--><a href=\"mailto:lawmint2018@gmail.com\">"
        "lawmint2018@gmail.com</a><!--/email_off--> — story tips, corrections and "
        "questions about the site all go there. A correction sent "
        "this way is checked against the story and, when it "
        "stands, listed on the "
        "<a href=\"/corrections/\">corrections page</a>.",
        ),
       ),
      ("On X",
       ("Message <a href=\"https://x.com/USnews7official\">"
        "@USnews7official on X</a> — story tips, corrections and "
        "questions about the site all go there. A correction sent "
        "this way is checked against the story and, when it "
        "stands, listed on the "
        "<a href=\"/corrections/\">corrections page</a>.",
        ),
       ),
      ("What the newsroom can and cannot do",
       ("The newsroom can check a story, fix a mistake and answer "
        "a question about the site. It cannot take phone calls or "
        "post; anything that needs a reply should come by email "
        "or through X so it can be answered in writing.",
        ),
       ),
      ("Story tips",
       ("A useful tip names the story it concerns and says what "
        "is missing or wrong. A link to the reporting behind it "
        "helps the newsroom check it quickly.",
        "Tips about a story that is already on the site go to "
        "the same place. The newsroom checks every tip against "
        "the reporting before acting on it.",
        ),
       ),
      ("Reporting a mistake",
       ("If a published story gets a fact wrong, say which story "
        "it is and what is wrong. The newsroom checks the story "
        "against the reporting it is based on before changing "
        "anything. When a mistake stands, the story is fixed and "
        "the fix is listed on the "
        "<a href=\"/corrections/\">corrections page</a>.",
        ),
       ),
      ("What to expect after you message",
       ("Messages are read by the owner and editor, Nadeem "
        "Tanwari, and answered in writing by email or on X. "
        "There is no phone line.",
        "The newsroom is a small desk and answers take time. A "
        "correction that stands is fixed and listed; a tip that "
        "checks out becomes a story.",
        ),
       ),
      ),
     ),
    ("corrections", "Corrections Policy — How USNews7 Fixes Mistakes",
     "Corrections — how USNews7 fixes its mistakes, and the log "
     "of every correction made.",
     "Corrections",
     "USNews7 corrects its mistakes. When a published story gets "
     "a fact wrong, the story is fixed and the fix is listed "
     "here, with the date, the story and what changed.",
     (("How to report a mistake",
       ("Email the owner and editor, Nadeem Tanwari, at "
         "<!--email_off--><a href=\"mailto:lawmint2018@gmail.com\">"
        "lawmint2018@gmail.com</a><!--/email_off-->, or message "
        "<a href=\"https://x.com/USnews7official\">"
        "@USnews7official on X</a>, with the story and what is "
        "wrong. The newsroom checks the story against the "
        "reporting it is based on before changing anything.",
        ),
       ),
      ("Corrections log",
       ("Corrections are listed here from the date this page was "
        "published. No corrections have been recorded yet.",
        ),
       ),
      ("What counts as a correction",
       ("A correction is a factual error in a published story: "
        "a wrong name, date, number, place or quote. A story "
        "that gets a fact wrong is fixed, and the fix is listed "
        "here.",
        "A disagreement about emphasis, or about which stories "
        "the newsroom chooses to cover, is not a correction — "
        "but the newsroom still reads it. Send it the same way, "
        "on X.",
        ),
       ),
      ("How a correction is made",
       ("The newsroom checks the story against the reporting it "
        "is based on before changing anything. If the mistake "
        "stands, the story itself is fixed — the correction is "
        "made in the article, not only noted here — and the fix "
        "is listed in the log with the date, the story and what "
        "changed.",
        "A story that is fixed this way keeps its headline and "
        "its date. The correction is the change to the facts, "
        "recorded here.",
        ),
       ),
      ("What is listed here",
       ("Corrections to published stories are listed here, "
        "newest first, from the date this page was published. "
        "Each entry names the story, the date of the fix and "
        "what changed.",
        "Small typos that do not change the facts are fixed in "
        "the story without a log entry. Anything that changes "
        "what the story says is listed.",
        ),
       ),
      ),
     ),
    ("editorial-policy", "Editorial Policy — USNews7 Standards",
     "Editorial policy — accuracy, independence, labelling and "
     "corrections standards at USNews7.",
     "Editorial Policy",
     "USNews7 publishes full stories in its own words, checked "
     "before they publish. This page states the standards every "
     "story is held to.",
     (("Accuracy",
       ("Facts come only from the reporting a story is based on. "
        "No invented quotes, statistics, names or dates. A story "
        "must carry its full body and a real photograph, or it "
        "does not publish.",),),
      ("Independence and labelling",
       ("News, opinion and analysis are labelled as what they "
        "are. Opinion pieces carry their author's name. The site "
        "takes no side in the conflicts it covers.",),),
      ("Corrections",
       ("Mistakes are corrected openly. See the corrections page "
        "for how to report an error and the log of corrections.",),),
      ("Ownership",
       ("Owner and editor: Nadeem Tanwari. Contact the newsroom "
        "through the contact page.",),),
      ),
     ),
    ("privacy", "Privacy Policy — What USNews7 Collects and Why",
     "Privacy — what USNews7 collects from its readers (nothing "
     "it asks for) and how to reach the newsroom.",
     "Privacy",
     "USNews7 is a reading site. It runs no accounts, no "
     "comments, no newsletter and no sign-up, so there is "
     "nothing to register for and no personal details to hand over.",
     (("What the site asks for",
       ("Nothing. The site does not ask readers for a name, an "
        "email address or a location, and it does not sell or "
        "share reader data — there is none to share.",
        ),
       ),
      ("Contacting the newsroom",
       ("If you email the owner and editor, Nadeem Tanwari, at "
         "<!--email_off--><a href=\"mailto:lawmint2018@gmail.com\">"
        "lawmint2018@gmail.com</a><!--/email_off-->, your message is used to "
        "answer you and check any correction or tip. If you "
        "message the newsroom on X, that message is held "
        "by X under X's own privacy rules.",
        ),
       ),
      ("What the site does not collect",
       ("The site runs no accounts, no comments, no newsletter "
        "and no sign-up, so there is no place where a reader "
        "hands over a name, an email address or a location. "
        "There is no reader data to sell or share, because none "
        "is collected.",
        "The site does not ask readers for personal details of "
        "any kind. Reading does not require giving anything "
        "away.",
        ),
       ),
      ("Reading without an account",
       ("The whole site is readable without signing in. No story "
        "is locked behind a login, and no page asks a reader to "
        "register before reading it.",
        "There is no paywall. The site is free to read, and "
        "stays free to read without an account.",
        ),
       ),
      ("Images and content",
       ("The photographs on this site are hosted here, on the "
        "site itself. Stories open as full articles on this "
        "site, with their whole body and a real photograph.",
        "The site carries no shopping or deals content, and it "
        "does not republish reporting from behind a paywall.",
        ),
       ),
      ),
     ),
    ("author/nadeem", "Nadeem — Opinion author and owner/editor of USNews7",
     "Nadeem writes the daily opinion pieces on USNews7 and is "
     "the site's owner and editor.",
     "Nadeem",
     "Nadeem is the owner and editor of USNews7 and writes its "
     "daily opinion pieces, bylined with his name.",
     (("Opinion on USNews7",
       ("Three opinion pieces publish every day in the "
        "<a href=\"/opinion/\">Opinion section</a>, each bylined "
        "Nadeem. They argue a position on the day's world "
        "stories — independent, and focused on justice — and "
        "they are labelled as opinion, separate from the "
        "newsroom's news reporting.",
        "News stories on USNews7 are written by the USNews7 "
        "Newsroom and carry that byline. Only the opinion "
        "pieces carry Nadeem's name.",
        ),
       ),
      ("Ownership and contact",
       ("USNews7 is owned and edited by Nadeem Tanwari. "
        "Contact him at <!--email_off-->"
        "<a href=\"mailto:lawmint2018@gmail.com\">"
        "lawmint2018@gmail.com</a><!--/email_off-->. "
        "How the site works is set out on the "
        "<a href=\"/about/\">about page</a>, its standards on "
        "the <a href=\"/editorial-policy/\">editorial policy "
        "page</a>, and mistakes are handled on the "
        "<a href=\"/corrections/\">corrections page</a>.",
        ),
       ),
      ),
     ),
)


def _render_llms_txt(*, site_url: str, brand: str,
                     articles: list[dict]) -> str:
    """``llms.txt`` (Fix #18 GEO-30 / #70 LLM-LOOPHOLE): a
    plain-text map of the site for language models — what the
    site is, its sections and topics, its trust pages, and its
    newest stories with links. Titles are the articles' real
    titles, kept verbatim; no third-party source name appears
    (no-source-mention rule). Newest 50 articles, newest first."""
    base = site_url.rstrip("/")
    lines = [f"# {brand}",
             f"> {brand} — News from around the world, as it "
             "happens. Full stories, updated as they publish.",
             "",
             "## About this site",
             f"- [About {brand}]({base}/about/): who runs the site "
             "and how stories are made.",
             f"- [Newsroom]({base}/newsroom/): the desk that writes "
             "every story, and its process.",
             f"- [Contact]({base}/contact/): how to reach the "
             "newsroom.",
             f"- [Corrections]({base}/corrections/): how mistakes "
             "are fixed, and the log of every correction.",
             f"- [Editorial policy]({base}/editorial-policy/): "
             "standards for accuracy, independence and labelling.",
             f"- [Privacy]({base}/privacy/): what the site collects "
             "from its readers.",
             f"- [Nadeem]({base}/author/nadeem/): opinion author "
             "and owner/editor of USNews7.",
             "",
             "## Sections"]
    for sid in SECTION_ORDER:
        label, blurb = SECTION_INFO[sid]
        lines.append(f"- [{label}]({base}/{sid}/): {blurb}")
    lines += ["",
              "## War & Conflicts"]
    for slug, (_tid, label, blurb) in TOPIC_PAGES.items():
        lines.append(f"- [{label}]({base}/topic/{slug}/): {blurb}")
    lines += ["",
              "## Newest stories"]
    for article in articles[:50]:
        title = clean_text(article.get("title")) or article["slug"]
        lines.append(f"- [{title}]({_article_page_url(base, article['slug'])})")
    lines.append("")
    return "\n".join(lines)


def _headline_html(title: str) -> str:
    """A headline's HTML with hyphenated compounds kept whole
    (Phase 8, A4.6/A4.10 — mirrors the SPA's ``TitleText`` in
    ``frontend/src/components/ui.tsx``). A token containing a
    hyphen ("Mar-a-Lago", "under-16s", "Israeli-Palestinian") is
    wrapped in a nowrap span so the line never breaks after the
    hyphen — the break reads as a mid-word split. The token text
    itself is escaped and unchanged (the title stays verbatim);
    only the wrapping is constrained. Tokens longer than 24
    characters are left alone — a very long compound must still
    be allowed to break rather than overflow a narrow card."""
    out: list[str] = []
    for part in re.split(r"(\s+)", title or ""):
        if "-" in part and len(part) <= 24 and not part.isspace():
            out.append(f'<span class="nb">{esc(part)}</span>')
        else:
            out.append(esc(part))
    return "".join(out)


#: Abbreviations whose period the sentence splitter cuts on (see
#: :func:`_complete_summary` and the SPA's ``completeSummary``).
_ABBREV_ENDINGS = (
    "Jan.", "Feb.", "Mar.", "Apr.", "May.", "Jun.", "Jul.", "Aug.",
    "Sep.", "Sept.", "Oct.", "Nov.", "Dec.",
    "Dr.", "Mr.", "Mrs.", "Ms.", "St.", "U.S.", "U.K.", "D.C.",
    "No.", "Vol.", "Fig.", "Eq.", "Sec.", "Ch.", "Pt.", "vs.",
    "e.g.", "i.e.",
)


def _complete_summary(story: dict) -> list[str]:
    """Complete a truncated summary item from the body sentence it
    prefixes (Phase 8, Batch 4 — mirrors the SPA's
    ``completeSummary`` in ``frontend/src/lib/format.ts``). The
    pipeline's sentence splitter cuts summary items after
    abbreviation periods ("Earth planning date: Friday, Dec." for
    "… Dec. 4, 2026"), so a Key point can render truncated and
    the stripped prefix can spill its tail ("4, 2026") into the
    body. An item is completed ONLY from the story's own body
    text: it must end with an abbreviation period (a month, a
    title, "U.S." — the periods the splitter cuts on), and a body
    string that starts with the item and continues briefly
    (remainder 1–25 chars, no ". " inside, so the completion is
    a fragment, never a new sentence or paragraph). A plain
    sentence ending in a period is never a truncation, so it is
    never completed — completing it would let the dedup strip a
    paragraph that merely quotes the sentence. Nothing is
    invented; an item with no such body sentence is returned
    unchanged."""
    body = [b for b in (story.get("body") or [])
            if isinstance(b, str)]
    out: list[str] = []
    for item in (story.get("summary") or []):
        text = (item or "").strip()
        lower = text.lower()
        if not any(lower.endswith(a.lower())
                   for a in _ABBREV_ENDINGS):
            out.append(text)
            continue
        hit: str | None = None
        for b in body:
            if len(b) <= len(text) or not b.startswith(text):
                continue
            rest = b[len(text):].strip()
            if rest and len(rest) <= 25 and ". " not in rest:
                hit = b
                break
        out.append(hit if hit is not None else text)
    return out



def _key_points(story: dict) -> list[str]:
    """The story's Key points (Phase 34): the SPA Article.jsx
    ``keyPoints()`` — the summary items, with the dek dropped
    (``summary[0]`` is the dek) and exact duplicates removed.
    Empty when the summary is empty or only repeats the dek.
    Phase 8 (Batch 4): items are completed first (see
    ``_complete_summary``), so a Key point never renders
    truncated — and ``_dedup_body_blocks`` strips the whole
    sentence from the body, so its tail never spills in."""
    summary = _complete_summary(story)
    dek = (story.get("dek") or "").strip()
    points: list[str] = []
    for item in summary:
        text = (item or "").strip()
        if not text or text == dek or text in points:
            continue
        points.append(text)
    return points


def _qa_pairs(story: dict) -> list[tuple[str, str]]:
    """Structured Q&A pairs for an article (#18 GEO-30, #70
    LLM-LOOPHOLE): the direct answers an AI/GEO system needs, drawn
    ONLY from the article's own body text — nothing invented. Each
    pair comes from one body subhead: the question is the subhead
    itself (marked as a question), the answer is the first sentence
    of the first paragraph under it. The dek and Key points are
    deliberately NOT used here: they already render in their own
    places above the body (Fix 4), and repeating them in a Q&A
    section would reintroduce the duplication Fix 4 removed. A
    candidate answer sentence that IS the dek or a Key point is
    skipped for the same reason. At most 5 pairs — one per subhead
    (QA-04, 2026-12-03: the old cap of 2 cut the NIH article to 2
    of 3 subheads and the bipartisan article to 2 of 5); empty when
    the body has no subhead with a following paragraph."""
    blocks = story.get("body") or []
    dek = (story.get("dek") or "").strip()
    points = set(_key_points(story))
    pairs: list[tuple[str, str]] = []
    i = 0
    while i < len(blocks) and len(pairs) < 5:
        block = blocks[i]
        if isinstance(block, dict) and block.get("type") == "h":
            heading = (block.get("text") or "").strip()
            # Owner order 2026-12-20: the required added-value
            # sections render in the body as themselves; turning
            # them into Q&A pairs ("Why it matters?" / "What
            # happens next?") would duplicate them below the body.
            if heading.lower() in ("why it matters",
                                   "what happens next"):
                i += 1
                continue
            # Phase 8 (A6.11): a subhead that IS already a question
            # ("What is known about the crash?") contributes no
            # pair — the Q&A question would be the subhead verbatim,
            # duplicating the body. Only a statement subhead ("The
            # decision") becomes a question ("The decision?").
            if heading.endswith("?"):
                i += 1
                continue
            # First paragraph after this subhead; take its first
            # sentence that is neither the dek nor a Key point (a
            # paragraph can open with a Key point sentence — then the
            # next sentence is the answer instead). The answer must
            # be a real sentence: the sentence splitter cuts on
            # initials ("Donald J. Trump" -> "Donald J." +
            # "Trump...") and on abbreviated titles ("Idaho Gov.
            # Brad Little" -> "Idaho Gov." + "Brad Little: ..."),
            # so a candidate ending in a single capital letter +
            # period or an abbreviated title is a fragment, not a
            # sentence, and is skipped (audit fix 2026-12-03, item
            # 5: the bipartisan article shipped "President Donald
            # J." as an answer; QA-04: it also shipped "Idaho
            # Gov."). A quote-led paragraph is NOT skipped as a
            # whole: its first qualifying sentence is the answer
            # (the quote itself is the content — the bipartisan
            # article's answers are quotes), and when a paragraph
            # yields no qualifying sentence the scan moves to the
            # next paragraph under the same subhead instead of
            # dropping the subhead. The floor is 10 chars, not 20:
            # a short complete sentence ("It was unanimous.", 17
            # chars) is a valid answer. The 300-char ceiling
            # matches ``newsroom._first_sentence``.
            answer = ""
            j = i + 1
            while j < len(blocks):
                nxt = blocks[j]
                if isinstance(nxt, dict):
                    break
                for sent in _SENTENCE_RE.split((nxt or "").strip()):
                    sent = sent.strip()
                    if sent and 10 <= len(sent) <= 300 \
                            and not _INITIAL_FRAGMENT_RE.search(sent) \
                            and not _TITLE_FRAGMENT_RE.search(sent) \
                            and sent != dek and sent not in points:
                        answer = sent
                        break
                if answer:
                    break
                j += 1
            if heading and answer and answer != dek and answer not in points:
                question = heading if heading.endswith("?") else \
                    heading.rstrip(".") + "?"
                pairs.append((question, answer))
        i += 1
    return pairs


def _qa_html(story: dict) -> str:
    """Visible Q&A section for an article page: the pairs from
    :func:`_qa_pairs`, rendered compactly after the body. Empty when
    the body has no subhead with a following paragraph."""
    pairs = _qa_pairs(story)
    if not pairs:
        return ""
    parts = ['<section class="qa" aria-label="Questions and answers">',
             "<h2>Questions and answers</h2>"]
    for question, answer in pairs:
        parts.append(f"<h3>{esc(question)}</h3>")
        parts.append(f"<p>{esc(answer)}</p>")
    parts.append("</section>")
    return "".join(parts)



def _older_link(section: str | None, section_label: str,
                section_total_pages: int) -> str:
    """"Older stories" link for an article page's "More in" band
    (audit fix, 2026-12-03): a section with 2+ pages has a
    pagination page (/<section>/page/2/) that only ever got one
    incoming link — from the hub's own page 1. Every article page
    in that section now also links to the older-stories page, so
    the pagination page has many incoming links instead of one.
    The anchor is descriptive ("Older AI stories") — never
    "click here". Empty when the section has a single page.
    Design fix (2026-12-03, S-05): a section with 3+ pages also
    gets compact numbered links to pages 3..N next to the
    "Older stories" link, so deep pagination is reachable from
    an article instead of only via page 2's nav."""
    if section_total_pages < 2:
        return ""
    sec = section or "world"
    out = (f" <a href=\"{esc(_hub_page_url('section', sec, 2))}\">"
           f"Older {esc(section_label)} stories</a>")
    # Phase 8 (A6.14): the numbered links to pages 3..N are GONE.
    # They rendered as a tiny scattered "Page 3 … Page 10" row
    # inside the band-head (a flex row with the h2 and "See all"),
    # which is the audit's complaint. Deep pagination is still one
    # click away: "Older stories" leads to page 2, whose nav lists
    # every page number.
    return out


def _render_article_page(article: dict, story: dict, *,
                         site_url: str, brand: str,
                         next_up: dict | None = None,
                         seen_descriptions: dict | None = None,
                         section_total_pages: int = 1) -> str:
    """One full static article page (P0 indexing fix, 2026-12-01;
    head markup per ``~/workspace/usnews7-p0-seo-spec.md``): the
    complete on-site body, hero image, visible publish date,
    self-canonical, robots ``index, follow,
    max-image-preview:large``, NewsArticle JSON-LD and Open Graph
    tags — no meta-refresh, no fragment canonical, no noindex.
    Body and image come from the newsroom story (the same shipped
    text and photo the SPA shows — the ``_split_body()`` selection
    per effective mode: A ``body_text``, C ``independent_summary``,
    R ``rewrite_text``; rendered from the story's blocks so Mode A
    keeps its per-line paragraphs and Mode R keeps its subheads,
    which a literal ``paragraphs_html()`` call on the raw text
    would collapse / lose); SEO title/description and dates come
    from the article dict. No source name, byline or link-out
    appears anywhere (no-source-mention rule, owner 2026-11-30).
    All values are escaped; the page is self-contained (inline
    styles only)."""
    slug = article["slug"]
    canonical = _article_page_url(site_url, slug)
    title = clean_text(article["title"]) or slug.replace("-", " ")
    page_title = _seo_title(article, brand)
    # Fix 4 (2026-12-03): the body repeats the dek + Key points
    # verbatim — dedup once here and use the deduped body for the
    # visible body, the description fallback and the JSON-LD
    # articleBody / wordCount, so all three agree with what the
    # reader sees. The dek and Key points still render in their
    # own places above the body; the stored body is untouched (a
    # shallow copy — only the "body" key is replaced).
    # Phase 8 (Batch 4): the Key points are completed from the
    # ORIGINAL body, before the dedup below — the dedup strips the
    # dek / Key points from the body, so after it the full sentence
    # a truncated item completes from is gone and the completion
    # can no longer fire. (The dedup itself already uses the
    # completed points: it calls _key_points on the original
    # story, so it strips the whole sentence and no tail spills.)
    key_points = _key_points(story)
    story = {**story, "body": _dedup_body_blocks(story)}
    # Fix #54: the build-wide uniqueness map is shared across
    # article pages, so no two pages ship the same meta
    # description; the JSON-LD description is the same computed
    # value (passed in, never recomputed).
    description = _seo_description(article, story,
                                   seen=seen_descriptions)
    image_url = story.get("image")
    image_abs = _absolute_url(site_url, image_url)
    image = article.get("image") or {}
    img_width, img_height = image.get("width"), image.get("height")
    published_dt = (article["original_published_at"]
                    or article["published_at"]
                    or article["discovered_at"])
    published_iso = _iso_dt(published_dt)
    published_human = _fmt_datetime(published_dt)
    modified_iso = _iso_dt(article["modified_at"]) or published_iso

    head = ["<!DOCTYPE html>", "<html lang=\"en\">", "<head>",
            "<meta charset=\"utf-8\">",
            "<meta name=\"viewport\" content=\"width=device-width, "
            "initial-scale=1, viewport-fit=cover\">",
            f"<title>{esc(page_title)}</title>"]
    if description:
        head.append(
            f"<meta name=\"description\" content=\"{esc(description)}\">")
    head.append(f"<link rel=\"canonical\" href=\"{esc(canonical)}\">")
    head.append("<meta name=\"robots\" content=\"index, follow, "
                "max-image-preview:large\">")
    # Open Graph (article).
    head.append("<meta property=\"og:type\" content=\"article\">")
    head.append(f"<meta property=\"og:title\" content=\"{esc(title)}\">")
    if description:
        head.append("<meta property=\"og:description\" "
                    f"content=\"{esc(description)}\">")
    head.append(f"<meta property=\"og:url\" content=\"{esc(canonical)}\">")
    head.append(
        "<meta property=\"og:site_name\" content=\"USNews7\">")
    if image_abs:
        head.append("<meta property=\"og:image\" "
                    f"content=\"{esc(image_abs)}\">")
        if isinstance(img_width, int):
            head.append("<meta property=\"og:image:width\" "
                        f"content=\"{img_width}\">")
        if isinstance(img_height, int):
            head.append("<meta property=\"og:image:height\" "
                        f"content=\"{img_height}\">")
        head.append("<meta property=\"og:image:alt\" "
                    f"content=\"{esc(title)}\">")
    if published_iso:
        head.append("<meta property=\"article:published_time\" "
                    f"content=\"{esc(published_iso)}\">")
    if modified_iso:
        head.append("<meta property=\"article:modified_time\" "
                    f"content=\"{esc(modified_iso)}\">")
    section = story.get("section")
    if section:
        head.append("<meta property=\"article:section\" "
                    f"content=\"{esc(section)}\">")
    for tag in (article.get("tags") or []):
        if tag.get("name"):
            head.append("<meta property=\"article:tag\" "
                        f"content=\"{esc(tag['name'])}\">")
    # Twitter Card (Phase 30, W2) — mirrors the OG values so a
    # shared link renders a large preview card on X.
    head.append("<meta name=\"twitter:card\" "
                "content=\"summary_large_image\">")
    head.append(f"<meta name=\"twitter:title\" content=\"{esc(title)}\">")
    if description:
        head.append("<meta name=\"twitter:description\" "
                    f"content=\"{esc(description)}\">")
    if image_abs:
        head.append("<meta name=\"twitter:image\" "
                    f"content=\"{esc(image_abs)}\">")
    head.append(_CHROME_CSS_LINK)
    head.append(IMAGE_PRECONNECT)
    head.append(_article_json_ld(article, story, site_url, brand,
                                 image_abs, description=description))
    # Owner order 2026-12-07: no automatically generated
    # FAQPage JSON-LD. The visible Q&A/body content is unchanged.
    head.append(GA4_TAG)
    head.append("</head>")

    # Compact top bar (Phase 34): the SPA article page's header —
    # the small wordmark + two-line menu — replaces the big
    # homepage masthead on article pages, so the static article
    # matches the old (SPA) article layout the owner screenshotted.
    # Section/topic pages keep the big masthead (Phase 33).
    body = ["<body>",
            # Reading-progress bar (Phase 5): the SPA StoryPage's
            # 3px red bar, filled by the inline script next to the
            # dock below.
            "<div class=\"progress\" aria-hidden=\"true\"><i></i></div>",
            _static_topbar("section", section),
            "<main>",
            "<article class=\"story\">"]
    # Breadcrumb + section link (Phase 30, E5): the article page
    # links up to its section page, so it is no longer an orphan.
    # The section id comes from the newsroom story; an unknown id
    # falls back to its title-cased form (the classifier only ever
    # produces the ten SECTION_INFO ids).
    section = story.get("section")
    section_label = (SECTION_INFO.get(section, (None, ""))[0]
                     or (section or "").replace("-", " ").title()
                     or "News")
    section_url = f"/{(section or 'world')}/"
    # Head (Phase 34; Phase 3 React redesign): the SPA article
    # head — centred 940px, giant Libre Caslon Display title,
    # centred italic Libre Caslon Text dek, monogram byline with
    # publish date and read time. The crumbs
    # are Home / Section (the SPA's), not the old Home › Section ›
    # Title. The section tag is the SPA's SectionTag link.
    body.append("<header class=\"story-head\">")
    body.append("<nav class=\"crumbs\" aria-label=\"Breadcrumb\">"
                f"<a href=\"/\">Home</a> / "
                f"<a href=\"{esc(section_url)}\">{esc(section_label)}</a></nav>")
    if section:
        body.append(f"<div class=\"story-tags\"><a class=\"tag\" "
                    f"href=\"{esc(section_url)}\">{esc(section_label)}</a></div>")
    body.append(f"<h1 class=\"story-title\">{_headline_html(title)}</h1>")
    if story.get("dek"):
        body.append(f"<p class=\"story-dek\">{esc(story['dek'])}</p>")
    # Phase 8 (A6.8): the role line must not repeat "Newsroom" —
    # the author name above it already reads "By USNews7
    # Newsroom". The role line is just the date + read time.
    # Byline (owner order 2026-12-05): daily opinion pieces are
    # bylined with the owner's name, Nadeem; news stories keep the
    # newsroom byline. The monogram is the author's initials
    # ("USNews7 Newsroom" -> "US", "Nadeem" -> "N").
    byline_name = author_name_for(article)
    _first = byline_name.split(" ")[0] if byline_name else ""
    if len(_first) >= 2 and _first[0].isupper() and _first[1].isupper():
        monogram = _first[:2]
    else:
        monogram = "".join(p[0] for p in byline_name.split(" ") if p)[:2] or "US"
    role_parts = []
    if published_human:
        time_tag = (f"<time datetime=\"{esc(published_iso)}\">"
                    f"{esc(published_human)}</time>"
                    if published_iso else esc(published_human))
        role_parts.append(f"Published {time_tag}")
    read_mins = story.get("readMins")
    if read_mins:
        role_parts.append(f"{read_mins} min read")
    byline_html = (f'<a href="/author/nadeem/">{esc(byline_name)}</a>'
                   if byline_name == "Nadeem" else esc(byline_name))
    body.append("<div class=\"byline\"><span class=\"monogram\" "
                f"aria-hidden=\"true\">{esc(monogram)}</span><div>"
                f"<p class=\"byline-name\">By {byline_html}</p>"
                f"<p class=\"byline-role\">{' · '.join(role_parts)}</p>"
                "</div></div>")
    body.append("</header>")
    if image_url:
        alt = story.get("imageAlt") or title
        # Fix #9 / #56 (SPEED-PAGE, IMG-ALT): the hero <img>
        # carries its stored width/height, so the browser reserves
        # the space before the photo loads (no layout shift). The
        # dimensions are Pillow-measured at ingest, never guessed;
        # an image without stored dimensions simply omits them.
        # Design audit 2026-12-03 (L-19/R-11): the hero also gets
        # the thumb srcset when the pipeline produced one, and
        # fetchpriority high — it is the page's LCP image.
        # The story dict carries the measured values (imageWidth /
        # imageHeight / imageThumb / thumbWidth); the article image
        # dict is the fallback for callers that pass a bare story.
        width = story.get("imageWidth")
        if not isinstance(width, int):
            width = img_width
        height = story.get("imageHeight")
        if not isinstance(height, int):
            height = img_height
        figure = ("<figure class=\"story-figure\">"
                  + _responsive_img(src=image_url, alt=alt,
                                    width=width, height=height,
                                    thumb=story.get("imageThumb"),
                                    thumb_width=story.get("thumbWidth"),
                                    sizes="(max-width: 1320px) 100vw, 1320px",
                                    loading=None, fetchpriority="high"))
        credit = story.get("imageCredit")
        if credit:
            figure += (f"<figcaption>{esc(_short_credit(credit))}"
                       "</figcaption>")
        figure += "</figure>"
        body.append(figure)
    # Body (Phase 34; Phase 3 React redesign): the SPA's reading
    # text — Libre Caslon Text 19px/1.7 with a drop cap and 34px
    # subheads — in a 680px
    # column, with the Key points panel on top (the SPA's summary
    # panel; the dek is its first item, so it is deduped).
    body.append("<div class=\"story-layout\"><div class=\"story-body"
                f"{_dropcap_class(story.get('body'))}\">")
    # (key_points was computed above, from the original body —
    # see the Fix 4 note at the top of this function.)
    if key_points:
        items = "".join(f"<li>{esc(point)}</li>" for point in key_points)
        body.append("<aside class=\"keypoints\" aria-label=\"Key points\">"
                    f"<h2>Key points</h2><ul>{items}</ul></aside>")
    # Fix 4: the body here is already deduped (see the top of this
    # function) — the dek and Key points appear once, in their own
    # places above, not again as body paragraphs. BODY-LINK #11:
    # the body also carries its in-body links (hub + related
    # stories, descriptive anchors).
    body.append(_article_body_html(
        story.get("body") or [],
        links=_body_links(article, story, site_url, section_label)))
    body.append("</div></div>")
    # Structured answers (#18 GEO-30, #70 LLM-LOOPHOLE): a compact
    # Q&A section after the body, drawn only from the body's own
    # subhead sections (see _qa_pairs) — nothing invented, and never
    # the dek / Key points (Fix 4: they render once, above).
    qa_section = _qa_html(story)
    if qa_section:
        body.append(qa_section)
    # More in this section (Phase 34): the SPA's three photo
    # cards, replacing the Phase 30 text "Related coverage" list.
    # The related links carry image/dek (enriched by
    # _fill_related) so the cards show photos, as the SPA does.
    more = (article.get("related") or [])[:3]
    if more:
        cards = []
        for rel in more:
            card = ["<article class=\"more-card\">"]
            img = _absolute_url(site_url, rel.get("image"))
            if img:
                # Raw alt — _responsive_img escapes it once.
                # Design audit 2026-12-03 (L-19/R-11): measured
                # dimensions + thumb srcset when available; lazy
                # (below the fold).
                card.append(f"<a href=\"{esc(rel['url'])}\">"
                            + _responsive_img(
                                src=img,
                                alt=rel.get('image_alt') or rel['title'],
                                width=rel.get("image_width"),
                                height=rel.get("image_height"),
                                thumb=_absolute_url(
                                    site_url, rel.get("image_thumb")),
                                thumb_width=rel.get("thumb_width"),
                                sizes="(max-width: 860px) 100vw, "
                                "(max-width: 1100px) 50vw, 33vw")
                            + "</a>")
            card.append(f"<h3><a href=\"{esc(rel['url'])}\">"
                        f"{_headline_html(rel['title'])}</a></h3>")
            if rel.get("published"):
                card.append(f"<p class=\"meta\">{esc(rel['published'])}</p>")
            cards.append("".join(card) + "</article>")
        body.append("<section class=\"more\" aria-label=\"More in this section\">"
                    "<div class=\"band-head\">"
                    f"<h2>More in {esc(section_label)}</h2>"
                    f"<a href=\"{esc(section_url)}\">See all</a>"
                    + (_older_link(section, section_label,
                                  section_total_pages) if
                       section_total_pages >= 2 else "")
                    + "</div>"
                    "<div class=\"more-grid\">"
                    + "".join(cards) + "</div></section>")
    # Up next (Phase 34): the SPA's full-width next story — the
    # next-newest article overall — under the More band.
    if next_up:
        nxt = [f"<a class=\"next\" href=\"{esc(next_up['url'])}\">"
               "<div><p class=\"next-label\">Up next</p>"
               f"<h2 class=\"next-title\">{esc(next_up['title'])}</h2>"]
        if next_up.get("dek"):
            nxt.append(f"<p class=\"next-dek\">{esc(next_up['dek'])}</p>")
        nxt.append("</div>")
        img = _absolute_url(site_url, next_up.get("image"))
        if img:
            # Design audit 2026-12-03 (L-19/R-11): measured
            # dimensions + thumb srcset when available; lazy.
            nxt.append("<div class=\"next-photo\">"
                       + _responsive_img(
                           src=img,
                           alt=next_up.get('image_alt') or next_up['title'],
                           width=next_up.get("image_width"),
                           height=next_up.get("image_height"),
                           thumb=_absolute_url(
                               site_url, next_up.get("image_thumb")),
                           thumb_width=next_up.get("thumb_width"),
                           sizes="(max-width: 860px) 100vw, 50vw")
                       + "</div>")
        body.append("".join(nxt) + "</a>")
    body.append("</article>")
    body.append("</main>")
    # Reader dock (Phase 34; Phase 5 adds Text size): the SPA's
    # fixed Listen / Save / Share / Text size pill. Design/layout
    # L-12: the old dock linked all three buttons to the SPA story
    # anchor (/#story-<slug>), so on a static page they did nothing
    # but navigate away to the homepage. The buttons are real
    # client-side tools now, driven by the tiny inline script below
    # (no external JS, no dependency on the SPA bundle): Share uses
    # the Web Share API with a copy-link fallback; Save toggles a
    # localStorage bookmark for this story; Listen reads the story
    # aloud with speechSynthesis and stops on a second tap; Text
    # size cycles the body 17/19/22px and remembers the choice.
    # The script hides Listen outright where speechSynthesis is
    # unavailable. The same script also fills the reading-progress
    # bar at the top of the page (Phase 5).
    dock_script = (
        "<script>(function(){var dock=document.querySelector('.dock');"
        "if(!dock)return;"
        "var url=" + json.dumps(canonical) + ";"
        "var title=" + json.dumps(title) + ";"
        "var slug=" + json.dumps(slug) + ";"
        "function setLabel(btn,label){btn.textContent=label;}"
        "var share=dock.querySelector('[data-dock-action=\"share\"]');"
        "share.addEventListener('click',function(){"
        "if(navigator.share){navigator.share({title:title,url:url})"
        ".catch(function(){});return;}"
        "function copied(){setLabel(share,'Link copied');"
        "setTimeout(function(){setLabel(share,'Share');},2000);}"
        "if(navigator.clipboard&&navigator.clipboard.writeText){"
        "navigator.clipboard.writeText(url).then(copied,"
        "function(){window.prompt('Copy this link:',url);});return;}"
        "window.prompt('Copy this link:',url);});"
        "var save=dock.querySelector('[data-dock-action=\"save\"]');"
        "function readSaved(){try{return JSON.parse("
        "localStorage.getItem('usnews7-saved')||'[]');}catch(e){"
        "return [];}}"
        "function writeSaved(list){try{localStorage.setItem("
        "'usnews7-saved',JSON.stringify(list));}catch(e){}}"
        "function paintSaved(){var saved=readSaved().indexOf(slug)>-1;"
        "save.setAttribute('aria-pressed',saved?'true':'false');"
        "setLabel(save,saved?'Saved':'Save');}"
        "paintSaved();"
        "save.addEventListener('click',function(){var list=readSaved();"
        "var at=list.indexOf(slug);if(at>-1){list.splice(at,1);}"
        "else{list.push(slug);}writeSaved(list);paintSaved();});"
        "var listen=dock.querySelector('[data-dock-action=\"listen\"]');"
        "if(!('speechSynthesis' in window)){listen.style.display='none';}"
        "else{listen.addEventListener('click',function(){"
        "if(window.speechSynthesis.speaking){"
        "window.speechSynthesis.cancel();"
        "listen.setAttribute('aria-pressed','false');"
        "setLabel(listen,'Listen');return;}"
        "var body=document.querySelector('.story-body');"
        "var dek=document.querySelector('.story-dek');"
        "var text=title+'. '+((dek&&dek.innerText)||'')+' '"
        "+((body&&body.innerText)||'');"
        "var say=new SpeechSynthesisUtterance(text.slice(0,8000));"
        "say.onend=function(){listen.setAttribute('aria-pressed',"
        "'false');setLabel(listen,'Listen');};"
        "listen.setAttribute('aria-pressed','true');"
        "setLabel(listen,'Stop');"
        "window.speechSynthesis.speak(say);});}"
        # Text size (Phase 5): the SPA rail's size cycler — 17 /
        # 19 / 22px on .story-body, remembered in localStorage
        # under the old frontend's 'usnews7:size' key.
        "var sizeBtn=dock.querySelector('[data-dock-action=\"size\"]');"
        "var sizes=[17,19,22];var sizeNames=['Small','Default','Large'];"
        "var bodyEl=document.querySelector('.story-body');"
        "function applySize(px){if(bodyEl){bodyEl.style.fontSize=px+'px';}"
        "var at=sizes.indexOf(px);"
        "setLabel(sizeBtn,'Text size: '+(at>-1?sizeNames[at]:'Default'));}"
        "var savedSize=19;try{savedSize=parseInt("
        "localStorage.getItem('usnews7:size')||'19',10)||19;}catch(e){savedSize=19;}"
        "if(sizes.indexOf(savedSize)<0)savedSize=19;applySize(savedSize);"
        "sizeBtn.addEventListener('click',function(){"
        "var cur=sizes.indexOf(parseInt("
        "(bodyEl&&bodyEl.style.fontSize)||'19',10));"
        "var nxt=sizes[(cur+1)%sizes.length];"
        "try{localStorage.setItem('usnews7:size',String(nxt));}catch(e){}"
        "applySize(nxt);});"
        # Reading-progress bar (Phase 5): the same fill math as the
        # SPA StoryPage Progress — proportion of the body travelled.
        "var prog=document.querySelector('.progress i');"
        "function paintProg(){if(!prog||!bodyEl)return;"
        "var r=bodyEl.getBoundingClientRect();"
        "var total=r.height-window.innerHeight*0.6;"
        "var p=Math.min(1,Math.max(0,-r.top/Math.max(1,total)));"
        "prog.style.transform='scaleX('+p+')';}"
        # Phase 8 (A6.7): the dock hides while the reader scrolls
        # down (it floated over body headings and related images)
        # and returns on scroll-up. Below 120px it always shows.
        "var progRaf=0;var lastY=window.scrollY||0;"
        "function onProgScroll(){if(progRaf)return;"
        "progRaf=requestAnimationFrame(function(){progRaf=0;paintProg();"
        "var y=window.scrollY||0;"
        "if(dock){if(y>lastY&&y>120){dock.classList.add('dock-hide');}"
        "else{dock.classList.remove('dock-hide');}}lastY=y;});}"
        "window.addEventListener('scroll',onProgScroll,{passive:true});"
        "window.addEventListener('resize',onProgScroll);paintProg();"
        "})();</script>")
    body.append("<div class=\"dock\" role=\"toolbar\" aria-label=\"Story tools\">"
                "<button type=\"button\" data-dock-action=\"listen\" "
                "aria-pressed=\"false\">Listen</button>"
                "<button type=\"button\" data-dock-action=\"save\" "
                "aria-pressed=\"false\">Save</button>"
                "<button type=\"button\" data-dock-action=\"share\">"
                "Share</button>"
                "<button type=\"button\" data-dock-action=\"size\">"
                "Text size: Default</button></div>")
    body.append(dock_script)
    body.append(_static_footer())
    body.append("</body>")
    body.append("</html>")
    return "\n".join(head + body) + "\n"


def _fill_related(articles: list[dict], by_slug: dict,
                  site_url: str) -> None:
    """Related-story links for every article page (Phase 30, E5),
    written back into each article dict's ``related`` list (the
    template renders it as the "More in <Section>" photo cards,
    Phase 34 — only the first three render). Five tiers, in order,
    up to :data:`RELATED_MAX_LINKS` links:

    1. story-cluster peers (same event, from ``_load_published``),
       filtered to articles that survived the gate — a related link
       must never point at an article with no page;
    2. the next-older story sharing a topic with this article
       (same war/conflict coverage), wrapping to the newest
       same-topic story when there is no older one;
    3. rotating same-section picks — deterministic shifts of the
       article's position in its section's newest-first list
       (next-older, one-third and two-thirds down the section),
       with global-list shifts filling the slots a section too
       small to yield three cannot provide.
       Each shift is a permutation of the section, so the picks
       spread evenly over the whole section instead of piling
       onto the newest stories: every article accumulates
       incoming related links over builds, and a new article
       lands on 5–10 pages, not dozens (LINK-EQUITY #10,
       FAST-INDEX-5-10 #26 count half);
    4. the newest stories overall, only until the list reaches
       three links, so a small section still gets 3–5 links
       instead of one — capped at three so this tier cannot
       re-create the newest-article pile-up tier 3 removed;
    5. one global rotation pick (a permutation shift over the
       whole newest-first list), inserted at position 3 so it
       never renders as a "More in" card but does render as an
       in-body link — every article gains exactly one more
       incoming link, including one-story sections.

    Every link is the static article page (absolute URL), enriched
    with the peer story's image, alt text, dek and publish date
    for the photo cards. The article itself is never linked.
    Mutates ``articles`` in place; the input order (newest first)
    is preserved. Deterministic: same articles, same links."""
    kept = {a["slug"] for a in articles}
    by_slug_article = {a["slug"]: a for a in articles}
    by_section: dict[str, list[dict]] = {}
    for article in articles:
        story = by_slug.get(article["slug"]) or {}
        section = story.get("section") or "world"
        by_section.setdefault(section, []).append(article)
    # Position of each article inside its section's newest-first
    # list, and its position in the whole newest-first list.
    section_index: dict[str, int] = {}
    for sec_list in by_section.values():
        for pos, art in enumerate(sec_list):
            section_index[art["slug"]] = pos
    global_index = {a["slug"]: i for i, a in enumerate(articles)}
    # Same-topic articles, newest first (global order).
    by_topic: dict[str, list[dict]] = {}
    for article in articles:
        story = by_slug.get(article["slug"]) or {}
        for topic in story.get("topics") or []:
            by_topic.setdefault(topic, []).append(article)
    for article in articles:
        seen: set[str] = set()
        links: list[dict] = []

        def _add(slug: str, title: str | None = None) -> None:
            if (not slug or slug in seen or slug == article["slug"]
                    or slug not in kept):
                return
            seen.add(slug)
            links.append({"title": title or slug,
                          "slug": slug,
                          "url": _article_page_url(site_url, slug)})

        for peer in (article.get("related") or []):
            _add(peer.get("slug"), peer.get("title"))
        story = by_slug.get(article["slug"]) or {}
        section = story.get("section") or "world"
        # Tier 2 — same-topic next-older: the first same-topic
        # article older than this one (later in the newest-first
        # list); when this article is the oldest of its topic,
        # wrap to the topic's newest article.
        for topic in story.get("topics") or []:
            peers = by_topic.get(topic) or []
            older = [p for p in peers
                     if global_index[p["slug"]] > global_index[article["slug"]]]
            pick = older[0] if older else (peers[0] if peers else None)
            if pick is not None:
                _add(pick["slug"], pick.get("title"))
            break
        # Tier 3 — rotating picks. Same-section shifts first: they
        # spread across the section so old stories get linked as
        # well as new ones; each shift maps every article to
        # exactly one target, so inlinks distribute evenly by
        # construction. A section too small to yield three distinct
        # shifts (fewer than six stories) fills its remaining
        # rotation slots from the whole newest-first list (global
        # shifts) — otherwise a one-story section's article would
        # never be anyone's related link and would starve at two
        # inlinks (hub + Up-next) however old it gets.
        sec_list = by_section.get(section, [])
        count = len(sec_list)
        rot_targets: list[dict] = []
        if count > 1:
            pos = section_index[article["slug"]]
            shifts = {1, count // 3, (2 * count) // 3}
            for shift in sorted(shifts):
                if shift <= 0 or shift >= count:
                    continue
                rot_targets.append(sec_list[(pos + shift) % count])
        if len(rot_targets) < 3:
            total = len(articles)
            gpos = global_index[article["slug"]]
            for shift in sorted({1, total // 3, (2 * total) // 3}):
                if len(rot_targets) >= 3:
                    break
                if shift <= 0 or shift >= total:
                    continue
                other = articles[(gpos + shift) % total]
                if other not in rot_targets:
                    rot_targets.append(other)
        for other in rot_targets:
            _add(other["slug"], other.get("title"))
        # Tier 4 — newest overall, only to reach three links.
        if len(links) < 3:
            for other in articles:
                if len(links) >= 3:
                    break
                _add(other["slug"], other.get("title"))
        # Global rotation pick (LINK-EQUITY #10): one cross-section
        # link per article, inserted at position 3 — after the
        # three rendered "More in" cards, so the cards stay
        # same-section, but inside the in-body links (which use
        # related[:4]). The shift is a permutation of the whole
        # newest-first list, so every article gains exactly one
        # more incoming link — including one-story sections, whose
        # articles no same-section rotation can ever reach (the
        # opinion article sat at two inlinks: hub + Up-next).
        total = len(articles)
        if total > 1:
            gpos = global_index[article["slug"]]
            pick = articles[(gpos + total // 3) % total]
            if (pick["slug"] != article["slug"]
                    and pick["slug"] not in seen):
                links.insert(3, {"title": pick.get("title") or pick["slug"],
                                 "slug": pick["slug"],
                                 "url": _article_page_url(site_url,
                                                          pick["slug"])})
        article["related"] = links[:RELATED_MAX_LINKS]
        # Enrich each link for the "More in <Section>" photo cards
        # (Phase 34): the peer story's photo, alt text, dek and
        # publish date — the SPA's cards show photos, not text.
        for link in links:
            peer = by_slug_article.get(link["slug"]) or {}
            peer_story = by_slug.get(link["slug"]) or {}
            link["image"] = peer_story.get("image")
            link["image_alt"] = peer_story.get("imageAlt")
            # Design audit 2026-12-03 (L-19/R-11): measured
            # dimensions + thumb variant for the "More in" cards.
            link["image_thumb"] = peer_story.get("imageThumb")
            link["image_width"] = peer_story.get("imageWidth")
            link["image_height"] = peer_story.get("imageHeight")
            link["thumb_width"] = peer_story.get("thumbWidth")
            link["dek"] = peer_story.get("dek")
            published_dt = (peer.get("original_published_at")
                            or peer.get("published_at")
                            or peer.get("discovered_at"))
            link["published"] = _fmt_datetime(published_dt)



def _responsive_img(*, src: str, alt: str, width=None, height=None,
                    thumb: str | None = None, thumb_width=None,
                    sizes: str | None = None, loading: str | None = "lazy",
                    fetchpriority: str | None = None) -> str:
    """One <img> tag (design audit 2026-12-03, L-03 / L-19 / R-11).

    Measured ``width``/``height`` attributes when known (never
    guessed) so the browser reserves the space before the photo
    loads, plus a ``srcset`` when the image pipeline already
    produced a second size: the ``<stem>-thumb.jpg`` sibling (max
    400px wide, Pillow-measured) the rewrite chain writes for every
    stored photo. A srcset needs all three measured values (thumb
    URL + thumb width + full width) plus ``sizes``; a story without
    a thumb ships a plain <img> with width/height only. No new
    image pipeline was built for this — the thumb variant already
    exists and is already copied into dist/ by the build.
    ``loading=None`` omits the attribute entirely (eager by
    default, for the hero)."""
    parts = [f"<img src=\"{esc(src)}\""]
    if isinstance(width, int):
        parts.append(f" width=\"{width}\"")
    if isinstance(height, int):
        parts.append(f" height=\"{height}\"")
    if (thumb and isinstance(thumb_width, int)
            and isinstance(width, int) and sizes):
        parts.append(f" srcset=\"{esc(thumb)} {thumb_width}w, "
                     f"{esc(src)} {width}w\"")
        parts.append(f" sizes=\"{esc(sizes)}\"")
    parts.append(f" alt=\"{esc(alt)}\"")
    if loading:
        parts.append(f" loading=\"{loading}\"")
        if loading == "lazy":
            parts.append(' decoding="async"')
    if fetchpriority:
        parts.append(f" fetchpriority=\"{fetchpriority}\"")
    parts.append(">")
    return "".join(parts)


def _story_feature(story: dict, site_url: str) -> str:
    """Lead story card on a section / topic page (Phase 33): the
    photo on top (16/9, same crop bias as the SPA's Photo), the big
    serif headline, date and dek — the section page's first story,
    mirroring the SPA Section.jsx feature card. A story with no
    photo renders text-only (never a broken image).
    Phase 8 (A5.3): two columns — the photo left, the headline and
    dek right (the SPA's .s-lead layout). A full-width photo put
    the headline below the fold at 869px even with the 560px cap;
    beside the photo the headline is visible on first paint."""
    url = esc(story["url"])
    parts = ["<article class=\"story-feature\">"]
    img = _absolute_url(site_url, story.get("image"))
    if img:
        # Raw alt here — _responsive_img escapes it once.
        alt = story.get("image_alt") or story["title"]
        # Design audit 2026-12-03 (L-03): the lead story is the
        # page's LCP image — eager + fetchpriority high, never lazy.
        # (L-19/R-11): measured dimensions + the thumb srcset when
        # the pipeline produced one.
        parts.append(f"<a href=\"{url}\">"
                     + _responsive_img(
                         src=img, alt=alt,
                         width=story.get("image_width"),
                         height=story.get("image_height"),
                         thumb=_absolute_url(
                             site_url, story.get("image_thumb")),
                         thumb_width=story.get("thumb_width"),
                         sizes="(max-width: 1320px) 100vw, 1320px",
                         loading="eager", fetchpriority="high")
                     + "</a>")
    parts.append("<div class=\"story-feature-text\">")
    if story.get("section_label"):
        parts.append(f"<a class=\"tag\" "
                     f"href=\"{esc(story['section_url'])}\">"
                     f"{esc(story['section_label'])}</a>")
    parts.append(f"<h2><a href=\"{url}\">{_headline_html(story['title'])}</a></h2>")
    # Phase 8 (A4.11): the lead carries the same byline + read
    # time as the homepage cards (the SPA Meta: author, date,
    # read time) — the static cards showed only the date.
    # Byline (owner order 2026-12-05): opinion pieces are bylined
    # with the owner's name, Nadeem; news stories keep the
    # newsroom byline.
    if story.get("published"):
        meta = (f"{esc(story.get('author_name') or 'USNews7 Newsroom')} · "
                f"{esc(story['published'])}")
        if story.get("read_mins"):
            meta += f" · {story['read_mins']} min read"
        parts.append(f"<p class=\"meta\">{meta}</p>")
    if story.get("dek"):
        parts.append(f"<p class=\"dek\">{esc(story['dek'])}</p>")
    parts.append("</div>")
    parts.append("</article>")
    return "".join(parts)


def _story_card(story: dict, site_url: str) -> str:
    """Card in the section / topic grid (Phase 37): the photo on
    top (16/9, same crop bias as the SPA's Photo), then the
    section tag, the serif title, the date and the dek — the same
    card shape the article pages' "More in" rows use, so every
    card in a row lines up: equal image height, equal title block
    (3-line clamp over a 3-line min-height), dek clamped to 3
    lines. A story with no photo gets a neutral placeholder tile
    in the same 16/9 slot (never a broken image, never a
    collapsed card)."""
    url = esc(story["url"])
    img = _absolute_url(site_url, story.get("image"))
    parts = ["<article class=\"section-card\">"]
    if img:
        # Raw alt here — _responsive_img escapes it once.
        alt = story.get("image_alt") or story["title"]
        # Design audit 2026-12-03 (L-19/R-11): measured dimensions
        # + thumb srcset when the pipeline produced one. Grid cards
        # stay loading="lazy" (below the fold); only the lead
        # feature is eager (L-03).
        parts.append(f"<a class=\"card-photo\" href=\"{url}\">"
                     + _responsive_img(
                         src=img, alt=alt,
                         width=story.get("image_width"),
                         height=story.get("image_height"),
                         thumb=_absolute_url(
                             site_url, story.get("image_thumb")),
                         thumb_width=story.get("thumb_width"),
                         sizes="(max-width: 860px) 100vw, "
                         "(max-width: 1100px) 50vw, 33vw")
                     + "</a>")
    else:
        parts.append(f"<a class=\"card-photo no-photo\" href=\"{url}\" "
                     "aria-hidden=\"true\"><span>7</span></a>")
    parts.append("<div class=\"card-body\">")
    if story.get("section_label"):
        parts.append(f"<a class=\"tag\" "
                     f"href=\"{esc(story['section_url'])}\">"
                     f"{esc(story['section_label'])}</a>")
    parts.append(f"<h3><a href=\"{url}\">{_headline_html(story['title'])}</a></h3>")
    # Phase 8 (A4.11): the grid cards carry the same byline +
    # read time as the homepage cards (see _story_feature).
    # Byline (owner order 2026-12-05): opinion pieces are bylined
    # with the owner's name, Nadeem; news stories keep the
    # newsroom byline.
    if story.get("published"):
        meta = (f"{esc(story.get('author_name') or 'USNews7 Newsroom')} · "
                f"{esc(story['published'])}")
        if story.get("read_mins"):
            meta += f" · {story['read_mins']} min read"
        parts.append(f"<p class=\"meta\">{meta}</p>")
    if story.get("dek"):
        parts.append(f"<p class=\"dek\">{esc(story['dek'])}</p>")
    parts.append("</div>")
    parts.append("</article>")
    return "".join(parts)


#: Hub page title heads (#6 TITLE-CHECK, site-hubs). Every hub page
#: carries a unique title with its keyword, 50-60 chars, brand at
#: the end. Keyed by (kind, page_slug); the value is the title head
#: WITHOUT the brand suffix — :func:`_hub_title` appends
#: ``" | {brand}"``. Lengths below were measured with
#: brand="USNews7" (the production brand): world 52, us 53,
#: politics 60, business 60, tech 55, ai 60, science 59,
#: health 57, sports 60, culture 58, opinion 59, iran-vs-america
#: 59, iran-israel 59, ukraine-vs-russia 58, israel-vs-gaza 60,
#: sudan-vs-rsf 59, myanmar-vs-rebels 58, yemen-vs-houthis 59,
#: syria-vs-rebels 56. No "&" in any head: "&" would render as
#: "&amp;" in the escaped <title>. Article titles are NEVER touched by this
#: map — it applies to hub pages only (owner law).
HUB_TITLE_HEADS: dict[tuple[str, str], str] = {
    ("section", "world"):
        "World News Today — Breaking Global Stories",
    ("section", "us"):
        "U.S. News Today — Breaking American Stories",
    ("section", "politics"):
        "Politics News Today — Power, Elections and Leaders",
    ("section", "business"):
        "Business News Today — Markets, Money and Companies",
    ("section", "tech"):
        "Tech News Today — Gadgets, Chips and Big Tech",
    ("section", "ai"):
        "AI News Today — Models, Makers and What Comes Next",
    ("section", "science"):
        "Science News Today — Discoveries and New Research",
    ("section", "health"):
        "Health News Today — Medicine, NHS and Wellbeing",
    ("section", "sports"):
        "Sports News Today — Football, F1, Cricket and More",
    ("section", "culture"):
        "Culture News Today — Film, Books, Music and Arts",
    ("section", "opinion"):
        "Opinion News Today — Arguments Worth Having Daily",
    ("topic", "iran-vs-america"):
        "Iran vs America — Tensions, Talks, Sanctions News",
    ("topic", "iran-israel"):
        "Iran vs Israel — Conflict, Diplomacy and Security",
    ("topic", "ukraine-vs-russia"):
        "Ukraine vs Russia — War News, Strikes, Diplomacy",
    ("topic", "israel-vs-gaza"):
        "Israel vs Gaza — War News, Aid and Ceasefire Talks",
    ("topic", "sudan-vs-rsf"):
        "Sudan vs RSF — War News, Aid, Humanitarian Crisis",
    ("topic", "myanmar-vs-rebels"):
        "Myanmar vs Rebels — Conflict News and Resistance",
    ("topic", "yemen-vs-houthis"):
        "Yemen vs Houthis — Conflict, Strikes and Aid News",
    ("topic", "syria-vs-rebels"):
        "Syria vs Rebels — Civil War News and Aftermath",
}


#: Keyword-led hub meta/intro (Semrush Keyword Magic US 2026-12-14:
#: iran war news 27.1K KD29, iran news today 12.1K KD25,
#: russia ukraine news 22.2K KD29, houthi news KD30; Keyword Gap
#: vs BBC/Al Jazeera/Guardian 2026-12-14: iran war update 301K
#: KD31, trump iran 301K KD31, russia ukraine war 110K KD30,
#: war news 135K KD34, ukraine war news 135K KD39, russia news
#: 110K KD33, putin news 90.5K KD31, venezuela news 301K KD36).
#: Hub pages only — article titles verbatim by owner law. Natural language,
#: no stuffing; intro states what the hub collects.
HUB_SEO: dict[tuple[str, str], tuple[str, str, tuple[tuple[str, str], ...]]] = {
    ("topic", "iran-israel"): (
        "Iran war update: Iran war news and Iran news today — the "
        "latest on the Iran-Israel conflict, strikes and diplomacy, "
        "updated as stories publish on USNews7.",
        "This page collects every Iran war update in one place — the "
        "confrontation between Iran and Israel, the diplomacy "
        "around it and what it means for the region. New Iran "
        "news is added here as it publishes, newest first.",
        (("Iran vs America news", "/topic/iran-vs-america/"),
         ("Israel vs Gaza war news", "/topic/israel-vs-gaza/"),
         ("World news today", "/world/"))),
    ("topic", "iran-vs-america"): (
        "Trump Iran news and Iran news today: tensions, talks and "
        "sanctions between Iran and the United States, with the "
        "latest Iran war update and diplomacy on USNews7.",
        "Trump and Iran, collected in one place: the standoff "
        "between Tehran and Washington, sanctions, talks and the "
        "risk of escalation. Stories are added as they publish.",
        (("Iran war update", "/topic/iran-israel/"),
         ("World news today", "/world/"),
         ("Politics news today", "/politics/"))),
    ("topic", "ukraine-vs-russia"): (
        "Ukraine war news: the latest on the Russia Ukraine war — "
        "strikes, front lines, Russia news and diplomacy — updated "
        "as stories publish on USNews7.",
        "This page collects Ukraine war news in one place: "
        "the Russia Ukraine war, strikes on cities, Putin news, "
        "support for Ukraine and diplomacy. New Russia news "
        "is added here as it publishes, newest first.",
        (("Iran war update", "/topic/iran-israel/"),
         ("War news", "/world/"),
         ("Politics news today", "/politics/"))),
    ("topic", "yemen-vs-houthis"): (
        "Houthi news and Yemen war news: Houthi strikes, Red Sea "
        "shipping, fighting in Yemen and the humanitarian cost, "
        "updated on USNews7.",
        "Houthi news collected in one place: attacks linked to "
        "Yemen's Houthis, the war inside Yemen and the cost to "
        "civilians. Stories are added as they publish.",
        (("Israel vs Gaza war news", "/topic/israel-vs-gaza/"),
         ("Iran vs America news", "/topic/iran-vs-america/"),
         ("World news today", "/world/"))),
    ("section", "ai"): (
        "AI news today: artificial intelligence models, chips, "
        "companies and policy — what changed and why it matters, "
        "updated daily on USNews7.",
        "AI news today in one place: new models, the companies "
        "building them, the chips they run on and the rules "
        "being written around them.",
        (("Tech news today", "/tech/"),
         ("Business news today", "/business/"),
         ("Science news today", "/science/"))),
    ("section", "world"): (
        "War news and world news today: breaking global stories, "
        "Venezuela news, diplomacy and disasters, updated "
        "as news happens on USNews7.",
        "War news and world news today in one place — from "
        "Venezuela news to diplomacy and disasters shaping "
        "on every continent, newest first.",
        (("Ukraine war news", "/topic/ukraine-vs-russia/"),
         ("Iran war update", "/topic/iran-israel/"),
         ("U.S. news today", "/us/"))),
    ("topic", "israel-vs-gaza"): (
        "War news from Israel and Gaza: fighting, aid, hostages "
        "and ceasefire talks, updated as stories publish on "
        "USNews7.",
        "War news from Gaza and Israel in one place: the "
        "fighting, the humanitarian cost and the diplomacy "
        "around a ceasefire, newest first.",
        (("Iran war update", "/topic/iran-israel/"),
         ("Ukraine war news", "/topic/ukraine-vs-russia/"),
         ("World news today", "/world/"))),
    ("topic", "sudan-vs-rsf"): (
        "War news from Sudan: fighting between the army and the "
        "RSF, aid and the humanitarian crisis, on USNews7.",
        "War news from Sudan in one place: the conflict, "
        "displacement and the aid effort, added as stories "
        "publish.",
        (("War news", "/world/"),
         ("Israel vs Gaza war news", "/topic/israel-vs-gaza/"),
         ("World news today", "/world/"))),
    ("topic", "myanmar-vs-rebels"): (
        "War news from Myanmar: resistance fighting, airstrikes "
        "and civilians caught in the conflict, on USNews7.",
        "War news from Myanmar in one place: the resistance, "
        "the military's response and the cost to civilians.",
        (("War news", "/world/"),
         ("Ukraine war news", "/topic/ukraine-vs-russia/"),
         ("World news today", "/world/"))),
    ("topic", "syria-vs-rebels"): (
        "War news from Syria: fighting, diplomacy and recovery "
        "after years of civil war, updated on USNews7.",
        "War news from Syria in one place: security, politics "
        "and rebuilding, added as stories publish.",
        (("Iran war update", "/topic/iran-israel/"),
         ("War news", "/world/"),
         ("World news today", "/world/"))),
}


def _hub_title(*, kind: str, page_slug: str, label: str,
               brand: str) -> str:
    """Hub page ``<title>`` (#6 TITLE-CHECK): the mapped head for
    this hub plus ``" | {brand}"`` — 50-60 chars with the keyword
    first and the brand at the end. Unknown hubs (future sections,
    test fixtures) fall back to the old short pattern so the page
    still renders a sane title."""
    head = HUB_TITLE_HEADS.get((kind, page_slug))
    if head is None:
        if kind == "topic":
            return f"{label} — {brand}"
        return f"{label} news — {brand}"
    return f"{head} | {brand}"


#: Per-hub outline (#4 GAP-MINE, #12 MAGNET-LINK, site-hubs).
#: Each hub gets 3-6 subtopic H2s with 2-3 sentences each,
#: rendered by :func:`_hub_outline_html` right after the blurb.
#: The prose is built ONLY from the site's own published stories
#: (titles/deks in the 2026-11-30 → 2026-12-02 newsroom snapshot
#: that this branch was written against) and true, verifiable
#: general context — no invented casualty figures, timelines or
#: statistics, no third-party source names. Paragraphs describe
#: the coverage on the page ("Coverage on this page follows ...")
#: so every claim is checkable against the hub's own story cards.
#: Subtopics with no published stories behind them are NOT
#: invented: the three empty war topics (sudan-vs-rsf,
#: myanmar-vs-rebels, syria-vs-rebels) carry general-context
#: entries only, and say plainly that no stories are published
#: yet. The SEM Keyword-Gap output (owner's browser) does not
#: exist yet — when it lands, gap-driven subtopics can be added
#: here under the same key without touching the renderer.
HUB_OUTLINES: dict[tuple[str, str], tuple[tuple[str, str], ...]] = {
    ("section", "world"): (
        ("Wars and conflicts",
         "Armed conflict is the defining thread of world news: "
         "wars, their diplomacy and their cost to civilians, from "
         "Ukraine and Gaza to conflicts that draw less attention. "
         "Stories report strikes, diplomacy and the "
         "impact on civilians as events unfold."),
        ("Politics beyond borders",
         "World coverage also follows elections, governments and "
         "court cases outside the United States, from Latin America "
         "to Europe and Asia. Recent stories include a former first "
         "lady charged over alleged money laundering and police "
         "arrests linked to suspected Iranian intelligence work."),
        ("People and places",
         "The page also carries stories about communities and the "
         "land they live on, from a vast stretch of Australian "
         "outback set to become a wildlife sanctuary to a king "
         "speaking out against attacks on churches. These are the "
         "slower stories behind the headlines."),
        ("Law, justice and accountability",
         "Court cases, investigations and official inquiries feature "
         "through the page, including convictions, reviews of media "
         "coverage and claims about documentaries being paused under "
         "pressure. Each story is rewritten from the published "
         "reporting, keeping the facts as reported."),
        ("Money and power",
         "Business and wealth cross into world news here, most "
         "visibly in the death of the investor Warren Buffett and "
         "the debate over his fortune. Coverage follows how the "
         "world's richest people give, keep and argue over their "
         "money."),
    ),
    ("section", "us"): (
        ("Storms and severe weather",
         "The heaviest recent coverage on this page is the storm "
         "battering California, with flooding across Southern "
         "California and a scenic coastal road being pushed inland "
         "before it is swallowed by the sea. The page follows the "
         "storm's path and its aftermath as new reports arrive."),
        ("Crime and the courts",
         "Coverage includes major criminal cases and their outcomes, "
         "from a shooting in New Jersey to the identification of "
         "remains found in a Michigan home and executions in "
         "Florida. Stories report what police and courts say, and "
         "what happens next."),
        ("States and cities",
         "The page follows daily life and disruption across American "
         "states and cities, including families displaced by a "
         "building collapse in New York. It also follows a teenager's "
         "long recovery after a grizzly bear attack in Montana."),
        ("Health and safety in America",
         "Health stories on this page include deaths from measles in "
         "Wisconsin and the threats and violence aimed at public "
         "officials. The page tracks how these incidents are "
         "investigated and answered."),
    ),
    ("section", "politics"): (
        ("The White House and the presidency",
         "Coverage follows the president and his administration, "
         "including Senate hearings, testimony from cabinet "
         "officials and the administration's dealings with foreign "
         "leaders. The page tracks decisions as they are announced "
         "and challenged."),
        ("Congress and the Senate",
         "The Senate and the House feature heavily, from a new "
         "transparency bill sent to the president's desk to the "
         "choice of a Senate majority leader. Stories report votes, "
         "debates and the arguments behind them."),
        ("Politics in Britain",
         "British politics is a steady thread here, including union "
         "leaders urging changes to strike ballot rules and a ban on "
         "smart glasses in Parliament. The page also follows "
         "questions over a documentary facing political pressure."),
        ("Israel and the wider world",
         "The page follows Israeli politics closely, including the "
         "choices facing political leaders over forming a government "
         "and the views of campaign groups on the country's future. "
         "International courts and trials, including the case "
         "against Rodrigo Duterte, are covered too."),
        ("Elections and public voice",
         "The page also carries what voters and readers are asked, "
         "from opinion pieces on leadership choices to the views of "
         "campaigners and commentators. These stories show where "
         "public argument is heading, not just where power sits."),
    ),
    ("section", "business"): (
        ("Warren Buffett and the markets",
         "The investor Warren Buffett features through the page in "
         "tributes and in his best-known advice about money — "
         "paying cash, prioritising saving, and how he changed the "
         "economy. The page carries the reaction to his life and "
         "the lessons drawn from his investing."),
        ("Jobs and layoffs",
         "Coverage follows job losses and the changing workplace, "
         "including a media company cutting a quarter of its staff "
         "as artificial intelligence disrupts its traffic. Stories "
         "report who is affected and what employers say."),
        ("Homes and the cost of living",
         "Households under pressure feature through the page, from "
         "house builders warning of a difficult market to "
         "electricity disconnections rising as families struggle "
         "with bills. The page tracks prices, wages and the cost of "
         "everyday life."),
        ("Companies and the media business",
         "The page follows the companies behind the news, including "
         "a sweeping overhaul at a flagship television programme and "
         "car makers whose new models resemble European brands. "
         "Chip makers and their leaders also cross into business "
         "coverage here."),
    ),
    ("section", "tech"): (
        ("Nvidia, chips and Congress",
         "The biggest technology thread on this page is the chip "
         "maker Nvidia and its chief executive's testimony before "
         "Congress, including questions about chip smuggling and the "
         "company's dealings in China. Coverage follows the "
         "hearings, the denials and the lawmakers' response."),
        ("Cyberattacks and security",
         "The page reports cyberattacks and their fallout, including "
         "a six-day outage that took a government benefits system "
         "offline and the question of whether hackers could take "
         "control of a car. Stories cover what was hit, what was "
         "fixed and what remains unknown."),
        ("Online safety and misinformation",
         "Coverage includes the spread of false claims online, "
         "including teenagers paid to spread misinformation about "
         "the contraceptive pill, and a new inquiry into systemic "
         "sexual violence in the military. The page follows "
         "investigations as they publish their findings."),
        ("Sanctions and the technology race",
         "The page also follows governments using sanctions and "
         "strategy against rival technology, including action "
         "against a satellite system described as Russia's answer "
         "to Starlink. A new Arctic strategy pressing allies to "
         "spend more on security is covered too."),
    ),
    ("section", "ai"): (
        ("AI and the encryption debate",
         "The most-read AI thread here began with a claim that an AI "
         "system had cracked encryption, and the careful correction "
         "that followed. Coverage explains what was actually shown, "
         "what it means for online security and why experts urged "
         "calm rather than panic."),
        ("AI in politics",
         "Politicians are treating artificial intelligence as a "
         "national question, from a senator calling it a national "
         "emergency to a mayor warning about its risks and a "
         "minister advising people to open a second bank account in "
         "case of cyberattacks. The page follows the policies "
         "proposed and the warnings given."),
        ("AI at work",
         "The page reports how artificial intelligence is changing "
         "jobs, including a media company cutting a quarter of its "
         "staff as AI disrupts website traffic and the debate over "
         "whether AI-assisted work can claim a major prize. Stories "
         "cover both the disruption and the rules being written "
         "around it."),
        ("AI in everyday life",
         "Coverage also follows artificial intelligence at home and "
         "online, from a pop star speaking out against AI to "
         "relationships strained by AI companions and the flood of "
         "low-quality AI content filling the web. These stories show "
         "how the technology is landing in ordinary lives."),
    ),
    ("section", "science"): (
        ("Climate and a warming planet",
         "Climate coverage leads this page, including new data "
         "showing the planet passing a temperature milestone and a "
         "month in which average temperatures ran two degrees above "
         "the preindustrial era. The page follows the measurements "
         "and what scientists say they mean."),
        ("Space and the sky",
         "The page follows space science, from a vast haul of data "
         "from the Gaia telescope unravelling the Milky Way to "
         "reports of a weapons test in Earth orbit. These stories "
         "report what instruments and governments reveal about the "
         "space above us."),
        ("Water and the environment",
         "Water runs through recent science coverage, from research "
         "into keeping communities supplied to the finding that "
         "trees planted in the wrong places can leave people short "
         "of water. The page also follows practical science, "
         "including a forecasting app that warns beachgoers about "
         "bluebottles."),
        ("Safety, testing and new ideas",
         "The page reports independent testing and official "
         "strategy, including the finding that a detonation in Iowa "
         "left no toxic dust and a new Arctic strategy pressing "
         "allies to spend more on security. These stories show how "
         "evidence is checked before conclusions are drawn."),
    ),
    ("section", "health"): (
        ("The NHS under pressure",
         "Health coverage here follows the National Health Service, "
         "including avoidable deaths in overwhelmed hospitals and a "
         "change to transplant rules that had placed adults before "
         "children. Stories report what inspectors, politicians and "
         "patients say about the service."),
        ("Outbreaks and infections",
         "The page tracks outbreaks as they develop, from a second "
         "bird flu case in Oregon to fears of disease spreading "
         "among displaced families in Gaza. Coverage follows "
         "official reports and the response on the ground."),
        ("Research that changes care",
         "The page carries studies with direct consequences for "
         "patients, including research finding that pre-eclampsia in "
         "pregnancy doubles the later risk of heart attack. Stories "
         "explain what was studied and what it means for care."),
        ("Health in everyday life",
         "Coverage also follows health beyond hospitals, from how to "
         "tell if you are the friend others warn about to surgery "
         "for a sports star and the prison infirmary care of a "
         "death-row prisoner. These stories show health as people "
         "actually live it."),
    ),
    ("section", "sports"): (
        ("Football, live",
         "Football dominates this page, with live coverage of "
         "Premier League matches involving Manchester United, "
         "Manchester City, Arsenal and Liverpool, plus appeals, "
         "dismissals and the business of the game. The page follows "
         "results, controversies and the clubs' finances."),
        ("Chess at the top",
         "The world chess championship is a running thread here, "
         "with game-by-game reports as the challenger holds his lead "
         "through tense draws. Coverage follows the moves and the "
         "minds behind them."),
        ("Motorsport and the Olympics",
         "The page follows racing and the Olympic movement, from a "
         "Formula 1 champion's plans to race the Daytona 24 Hours "
         "to organisers of the Los Angeles Games facing criticism "
         "over a fossil fuel sponsor. Stories report the sport and "
         "the money around it."),
        ("Records and other sports",
         "Coverage reaches beyond football, including world records "
         "in the swimming pool, the arrest of an American football "
         "hall of famer and a rugby union facing a third straight "
         "year of financial losses. The page follows athletes, "
         "records and the institutions behind them."),
    ),
    ("section", "culture"): (
        ("Film and television",
         "Reviews lead culture coverage here, from a Christmas film "
         "that comes up empty to documentaries about war and the "
         "debate over what schoolchildren should read. The page also "
         "follows the business of television and the programmes "
         "under pressure."),
        ("Music and listening",
         "Music coverage ranges from the year's streaming round-ups "
         "to the pleasures of a wandering mind at a classical "
         "concert. Stories report what people are listening to and "
         "why it matters to them."),
        ("Books and ideas",
         "The page follows books and the ideas in them, including "
         "the best graphic novels of the year and the argument over "
         "which classics stay on the school curriculum. Coverage "
         "reports what critics recommend and what readers are "
         "arguing about."),
        ("Art, photography and play",
         "Culture here also means photographs, games and design, "
         "from a photographer's best image of a revolution to the "
         "simple idea that helped a games console change how "
         "families play. These stories show culture as it is made "
         "and remembered."),
    ),
    ("section", "opinion"): (
        ("What this page is",
         "Opinion on USNews7 is argument, not news: pieces that take "
         "a position and defend it. Three pieces publish every day, "
         "bylined Nadeem, the site's owner and editor."),
        ("Arguments worth having",
         "The page gathers opinion that earns its space: clear "
         "claims, honest reasoning and subjects readers actually "
         "disagree about. Pieces are collected here newest "
         "first, so the latest argument leads the page."),
        ("How opinion differs from news",
         "News pages on this site report what happened; this page "
         "carries what people think should happen next. Opinion "
         "pieces are labelled as such and kept separate from the "
         "news sections."),
    ),
    ("topic", "ukraine-vs-russia"): (
        ("Strikes on Kyiv",
         "The heaviest recent coverage follows Russian strikes on "
         "Kyiv, including attacks that damaged the German embassy "
         "and the British ambassador's residence and left people "
         "dead in the capital. Stories report the damage, the "
         "casualties as officially stated and the response."),
        ("The wider war",
         "Coverage follows the war beyond the capital, including a "
         "strike on a key bridge in a major daytime attack and "
         "fighting in Kharkiv. The page also reports warnings that "
         "the war could spread beyond Ukraine's borders."),
        ("Sanctions and support",
         "The page tracks the measures taken against Russia and the "
         "support given to Ukraine, including sanctions on a "
         "satellite system described as Russia's answer to Starlink. "
         "Stories report what governments announce and what it is "
         "meant to achieve."),
        ("Life under attack",
         "Coverage also follows what the war does to daily life, "
         "from fears of a hidden health crisis after strikes to "
         "damage, displacement and the strain on cities. These "
         "stories report the war as people in Ukraine are living "
         "it."),
    ),
    ("topic", "israel-vs-gaza"): (
        ("Aid and the humanitarian situation",
         "Coverage follows the humanitarian situation in Gaza, "
         "including calls for more aid to enter and reports of "
         "damage to schools. Stories report what aid agencies and "
         "officials say is needed and what is getting through."),
        ("Ceasefire and the fighting",
         "The page follows the fighting and the ceasefire around it, "
         "including a hospital bombed during a ceasefire and Israeli "
         "attacks reported in Gaza. Coverage reports what each side "
         "says happened and what independent observers find."),
        ("Culture, media and memory",
         "The war is also covered through film and media, including "
         "a Gaza documentary streaming free and a broadcaster's "
         "review of its own coverage of the conflict. These stories "
         "show how the war is told and remembered."),
        ("Politics and accountability",
         "The page follows the political arguments around the war, "
         "from calls for international prosecutions to a progressive "
         "candidate born in Gaza challenging a sitting senator and "
         "the question of when Palestinians might vote. Stories "
         "report the claims made and the answers given."),
    ),
    ("topic", "iran-vs-america"): (
        ("The siege and its cost",
         "Coverage follows the American economic siege on Iran and "
         "what it costs ordinary people, who describe the pressure "
         "as humiliating. Stories report how the siege works, who "
         "it hits and how Iranians are coping."),
        ("The naval standoff",
         "The page tracks the confrontation at sea, including "
         "Iranian leaders vowing to break a naval blockade and "
         "warnings about Gulf oil exports. Coverage follows the "
         "threats made and the forces ranged on each side."),
        ("Diplomacy and a possible deal",
         "Despite the standoff, the page follows the diplomacy "
         "around it, including assessments that a deal is still "
         "possible and a review of the economic campaign at one "
         "hundred days. Stories report what negotiators and "
         "analysts say could come next."),
        ("Security and intelligence",
         "Security stories feature through the page, from arrests in "
         "Britain on suspicion of aiding Iranian intelligence to "
         "warnings about attacks on data centres, a claim experts "
         "dispute. Coverage reports what police and experts say, "
         "and where they disagree."),
    ),
    ("topic", "iran-israel"): (
        ("Government and diplomacy",
         "This page follows the political confrontation between "
         "Iran and Israel: government statements, diplomacy and "
         "the choices leaders make as tensions rise or ease. "
         "Coverage reports what each side says and does."),
        ("The wider conflict",
         "Iran and Israel have confronted each other across the "
         "region for years, through strikes, proxies and public "
         "threats. This page follows that confrontation as new "
         "reporting arrives."),
        ("What this page follows",
         "Stories are collected here newest first: diplomacy, "
         "security decisions and the human cost of the conflict. "
         "Each story links to the full report on this site."),
    ),
    ("topic", "yemen-vs-houthis"): (
        ("Battles spreading",
         "Coverage follows fighting across Yemen, including "
         "government forces attacking Houthi-held territory as "
         "battles spread. Stories report where the fighting is and "
         "who holds the ground."),
        ("Strikes and the wider region",
         "The page tracks strikes beyond Yemen's borders, including "
         "a Houthi strike on a gas station in Saudi Arabia and a "
         "strike reported to have killed Yemeni soldiers. Coverage "
         "follows the attacks and the response from the region."),
        ("Displacement and the human cost",
         "The war's human cost runs through the coverage, including "
         "fighting that has displaced people from their homes and "
         "setbacks for the council meant to lead the country. "
         "Stories report what is happening to Yemenis caught in the "
         "war."),
        ("The south and the future of Yemen",
         "The page also follows the south of the country, where "
         "separatists see an opening for resurgence after Houthi "
         "gains. Coverage tracks the competing claims over Yemen's "
         "future as the war grinds on."),
    ),
    ("topic", "sudan-vs-rsf"): (
        ("What this conflict is",
         "Sudan has been at war since 2023, between the Sudanese "
         "army and the Rapid Support Forces, the paramilitary group "
         "known as the RSF. The fighting began in the capital, "
         "Khartoum, and spread across the country."),
        ("What this page will follow",
         "When stories publish, this page will collect them here: "
         "the fighting, the humanitarian crisis and the search for "
         "a settlement. The threads to follow are the front lines, "
         "the aid crisis and any move toward a settlement."),
    ),
    ("topic", "myanmar-vs-rebels"): (
        ("What this conflict is",
         "Myanmar has been in conflict since the military seized "
         "power in 2021, with armed resistance groups fighting the "
         "military across the country. The war has displaced large "
         "numbers of people and drawn in neighbouring countries."),
        ("What this page will follow",
         "When stories publish, this page will collect them here: "
         "the fighting, the resistance and the lives of people "
         "caught in the war. The threads to follow are the front "
         "lines, the resistance groups and the toll on civilians."),
    ),
    ("topic", "syria-vs-rebels"): (
        ("What this conflict is",
         "Syria's civil war began in 2011 and has drawn in regional "
         "powers, rebel groups and the government in Damascus. The "
         "country remains divided, with different forces holding "
         "different regions."),
        ("What this page will follow",
         "When stories publish, this page will collect them here: "
         "the fighting, the politics and the aftermath for Syrians. "
         "The threads to follow are the front lines, the divided "
         "map and any move toward a settlement."),
    ),
}


def _hub_outline_html(*, kind: str, page_slug: str,
                      page: int = 1, label: str = "") -> str:
    """Hub outline block (#4 GAP-MINE): the hub's subtopic H2s with
    2-3 sentences each, from :data:`HUB_OUTLINES`. Returns ``""``
    for a hub with no outline entry (the page keeps its blurb and
    cards). All text is the site's own copy, escaped on render.

    Design/layout T-06: the outline is page-aware. Page 1 carries
    the full introduction; page 2+ must NOT repeat page 1's copy
    (its "Recent stories include…" lines describe page-1 stories
    the reader is not looking at) — it gets a short continuation
    note pointing back to page 1 instead."""
    entries = HUB_OUTLINES.get((kind, page_slug))
    if not entries:
        return ""
    parts = ['<section class="hub-outline" '
             'aria-label="What this page covers">',
             '<p class="hub-outline-label">What this page covers</p>']
    if page > 1:
        parts.append(
            f"<p>Continued from page 1 — older {esc(label)} stories. "
            "The introduction to this page, and the newest stories, "
            "are on page 1.</p>")
        parts.append("</section>")
        return "\n".join(parts)
    for heading, text in entries:
        parts.append(f"<h2>{esc(heading)}</h2>")
        parts.append(f"<p>{esc(text)}</p>")
    parts.append("</section>")
    return "\n".join(parts)


def _hub_data_html(*, kind: str, page_slug: str,
                   stories: list[dict], label: str,
                   page: int = 1,
                   page_size: int = SECTION_PAGE_MAX_STORIES,
                   total_stories: int | None = None) -> str:
    """Hub coverage data block (#12 MAGNET-LINK): a citable
    "coverage at a glance" box built ONLY from the stories passed
    to the hub page — the number of stories shown, the date
    range they cover, the sections they are filed under (topics
    span sections), and a linked list of the main stories. Nothing
    is invented: with no stories the block renders nothing (the
    page's honest empty state speaks instead), and with stories
    lacking dates the range sentence is omitted rather than
    guessed. ``published_dt`` may be a datetime or an ISO string;
    unparseable values are skipped.

    Design/layout L-02 / T-06 / T-11 / T-12: the block is
    page-aware. Page 1 describes the newest stories; page 2+
    says "older stories" and gives its true range (e.g. "stories
    51–100"), never "newest". The linked list is labelled as the
    newest 8 on page 1 (the first 8 on page 2+), and each item's
    date suffix is wrapped so it never orphans onto its own line."""
    if not stories:
        return ""
    dates: list[datetime] = []
    for story in stories:
        dt = story.get("published_dt")
        if dt is None:
            continue
        if isinstance(dt, str):
            try:
                dt = datetime.fromisoformat(
                    dt.replace("Z", "+00:00"))
            except ValueError:
                continue
        if isinstance(dt, datetime):
            dates.append(dt)
    # Phase 8 (story counts, Dec 5, owner order): no story count
    # is shown anywhere — the count and the page range are gone
    # from the visible summary and list label. `count` is kept
    # only for the internal `shown` slice below.
    count = len(stories)
    if page > 1:
        summary = f"This page shows older {label} stories"
    else:
        summary = f"This page shows the newest {label} stories"
    if dates:
        oldest = min(dates)
        newest = max(dates)
        summary += (f", covering {_fmt_date(oldest)} to "
                    f"{_fmt_date(newest)}")
    summary += "."
    sections = sorted({s.get("section_label") for s in stories
                       if s.get("section_label")})
    parts = ['<section class="hub-data" '
             'aria-label="Coverage on this page">',
             "<h2>Coverage on this page</h2>",
             f"<p>{esc(summary)}</p>"]
    if kind == "topic" and len(sections) > 1:
        parts.append(
            "<p>These stories are filed under: "
            f"{esc(', '.join(sections))}.</p>")
    shown = min(8, count)
    if page > 1:
        list_label = "The stories on this page:"
    else:
        list_label = "The newest stories on this page:"
    parts.append(f"<p>{esc(list_label)}</p>")
    parts.append("<ul>")
    for story in stories[:8]:
        title = story.get("title") or ""
        url = story.get("url") or ""
        item = f'<li><a href="{esc(url)}">{esc(title)}</a>'
        if story.get("published"):
            # Phase 8 (A1.2): the date used non-breaking spaces
            # (T-12), which render as zero-width in some browsers
            # — the audit read "05December2026" on all 19 hub
            # pages. Plain spaces now; the nowrap span (below)
            # already keeps the whole date on one line, so the
            # NBSP was redundant as well as fragile.
            date = str(story["published"])
            item += (" <span class=\"hub-data-date\">— "
                     f"{esc(date)}</span>")
        item += "</li>"
        parts.append(item)
    parts.append("</ul>")
    parts.append("</section>")
    return "\n".join(parts)
def _hub_page_chunks(stories: list[dict]) -> list[list[dict]]:
    """Split a hub's stories (newest first) into pages of
    :data:`SECTION_PAGE_MAX_STORIES`. An empty hub still yields one
    (empty) page — the honest empty state. Page 1 is the first
    chunk; later chunks are the pagination pages."""
    if not stories:
        return [[]]
    return [stories[i:i + SECTION_PAGE_MAX_STORIES]
            for i in range(0, len(stories), SECTION_PAGE_MAX_STORIES)]


def _hub_page_url(kind: str, page_slug: str, page: int) -> str:
    """Relative URL of one hub page: page 1 is the hub itself
    (``/world/``, ``/topic/iran-vs-america/``); page 2+ lives at
    ``/<hub>/page/<n>/``."""
    base = (f"/topic/{page_slug}/" if kind == "topic"
            else f"/{page_slug}/")
    return base if page <= 1 else f"{base}page/{page}/"


def _render_hub_pagination(*, kind: str, page_slug: str, label: str,
                           page: int, total_pages: int) -> str:
    """Pagination nav for a hub page (GRAPE #5): previous / page
    numbers / next. Page 1 links to EVERY later page by number —
    not just the next one — so each pagination page (and every
    story on it) stays within 3 clicks of home (FLAT-3 #62):
    home → hub → page N → article. Empty when there is only one
    page. Anchors are descriptive ("Older World stories",
    "Page 2") — never "click here"."""
    if total_pages <= 1:
        return ""
    parts = ['<nav class="pagination" aria-label="More stories">']
    if page > 1:
        parts.append(
            f"<a class=\"page-prev\" "
            f"href=\"{esc(_hub_page_url(kind, page_slug, page - 1))}\">"
            f"Newer {esc(label)} stories</a>")
    for num in range(1, total_pages + 1):
        if num == page:
            parts.append(f"<span class=\"page-current\" "
                         f"aria-current=\"page\">{num}</span>")
        else:
            parts.append(
                f"<a class=\"page-num\" "
                f"href=\"{esc(_hub_page_url(kind, page_slug, num))}\">"
                f"Page {num}</a>")
    if page < total_pages:
        parts.append(
            f"<a class=\"page-next\" "
            f"href=\"{esc(_hub_page_url(kind, page_slug, page + 1))}\">"
            f"Older {esc(label)} stories</a>")
    parts.append("</nav>")
    return "".join(parts)


#: Title/dek keywords that mark a story as genuinely about a
#: war topic (design/layout L-05). The hero of a topic page must
#: be on-topic: the newest story filed to a topic is not always
#: about it (a UK petrol-prices story was filed to both Iran
#: topics, a Melania Trump story to Ukraine vs Russia — see the
#: classifier handover in the design/layout report). The match
#: runs on title + dek only, never on the filing. Deliberately
#: narrow: "america"/"us" are NOT keywords for Iran vs America
#: (they match almost any dek), and neither is "oil" (it is what
#: mis-filed the petrol story). No keyword match at all falls
#: back to the newest story — the hero is never empty.
_TOPIC_LEAD_KEYWORDS: dict[str, tuple[str, ...]] = {
    "iran-vs-america": ("iran", "iranian", "tehran", "teheran"),
    "iran-israel": ("iran", "iranian", "tehran", "teheran",
                    "israel", "israeli", "tel aviv", "jerusalem"),
    "ukraine-vs-russia": ("ukraine", "ukrainian", "kyiv", "kiev",
                          "russia", "russian", "moscow", "putin",
                          "zelensky"),
    "israel-vs-gaza": ("israel", "israeli", "gaza", "palestin",
                       "hamas", "netanyahu", "tel aviv"),
    "sudan-vs-rsf": ("sudan", "sudanese", "khartoum", "rsf"),
    "myanmar-vs-rebels": ("myanmar", "burma", "burmese",
                          "naypyidaw"),
    "yemen-vs-houthis": ("yemen", "yemeni", "houthi", "sanaa"),
    "syria-vs-rebels": ("syria", "syrian", "damascus", "assad"),
}


def _pick_topic_lead(stories: list[dict], page_slug: str) -> int:
    """Index of the lead story for a topic page: the first (newest)
    story whose title or dek actually mentions the topic. Section
    pages and unknown topics always lead with the newest story
    (index 0); a topic page with no on-topic title/dek also falls
    back to the newest story, so the hero is never empty — the
    loose filing behind that fallback is the site team's
    classifier gap, not a renderer decision."""
    keywords = _TOPIC_LEAD_KEYWORDS.get(page_slug)
    if not keywords:
        return 0
    for index, story in enumerate(stories):
        haystack = (f"{story.get('title') or ''} "
                    f"{story.get('dek') or ''}").lower()
        if any(keyword in haystack for keyword in keywords):
            return index
    return 0


def _render_section_page(*, kind: str, page_slug: str, label: str,
                         blurb: str, stories: list[dict],
                         site_url: str, brand: str,
                         page: int = 1, total_pages: int = 1,
                         total_stories: int | None = None) -> str:
    """One real static section / topic page (Phase 30, E6).

    ``kind`` is ``"section"`` (URL ``/<page_slug>/``) or ``"topic"``
    (URL ``/topic/<page_slug>/``). ``stories`` are the section's /
    topic's stories, newest first (capped by the caller), each a
    dict with ``title``, ``url`` (absolute static article URL),
    ``published`` (human date string or None), ``dek``, ``image``
    (story photo URL or None) and the story's section label/url.
    ``page`` / ``total_pages`` (GRAPE #5) paginate a hub over
    ``/<hub>/page/<n>/`` — page 1 is the hub itself and keeps its
    URL, title and canonical; page 2+ carries a page suffix in its
    title/description/H1 and its own canonical, and every page links
    every other page so all spokes stay hub-linked.
    The page is a real site page (Phase 33): the shared masthead
    (big wordmark, two-line menu), a section head, the lead story
    as a feature card with its photo and the rest as a uniform
    card grid (Phase 37) — image on top at 16/9, title, date,
    dek, three across on desktop — mirroring the SPA Section.jsx
    / Topic.jsx, and the shared four-column footer. Self-canonical,
    title + meta description, OG + Twitter tags (the brand image —
    the same ``og-image.png`` as the homepage shell). A
    section/topic with no stories yet shows the same honest empty
    state as the SPA instead of a bare page. No source name
    appears anywhere (no-source-mention rule, owner 2026-11-30).
    Phase 4 (React redesign): tokens already new via the shared
    _CHROME_CSS (Phase 3); a topic page now also carries the
    "War & Conflicts" eyebrow above its H1, matching the SPA
    TopicPage — the masthead already lists all 11 sections and
    all 8 topics with plain URLs. All values are escaped; the page
    is self-contained (inline styles only)."""
    if kind == "topic":
        path = f"/topic/{page_slug}/"
    else:
        path = f"/{page_slug}/"
    # Hub titles (#6 TITLE-CHECK, site-hubs): 50-60 chars, keyword
    # first, brand at the end — see HUB_TITLE_HEADS. Article
    # titles are never touched: this line is hub pages only.
    page_title = _hub_title(kind=kind, page_slug=page_slug,
                            label=label, brand=brand)
    canonical = f"{site_url.rstrip('/')}{path}"
    hub_seo = HUB_SEO.get((kind, page_slug)) if page == 1 else None
    description = (hub_seo[0] if hub_seo
                   else f"{blurb} Latest {label} news from {brand}.")
    # Hub pagination (GRAPE #5, site-links): page 2+ is its own
    # URL with its own canonical, and its title/description carry
    # the page number so paginated hubs never share a title or
    # meta description with page 1. Design fix (2026-12-03,
    # S-07): the H1 carries the page number too, so a reader can
    # tell which page of the series they are on.
    h1_label = label
    if page > 1:
        path = _hub_page_url(kind, page_slug, page)
        page_title = f"{page_title} — Page {page}"
        description = f"{description} Page {page}."
        canonical = f"{site_url.rstrip('/')}{path}"
        h1_label = f"{label} — Page {page}"
    description = excerpt_of(description, 155)
    image_abs = f"{site_url.rstrip('/')}/og-image.png"

    head = ["<!DOCTYPE html>", "<html lang=\"en\">", "<head>",
            "<meta charset=\"utf-8\">",
            "<meta name=\"viewport\" content=\"width=device-width, "
            "initial-scale=1, viewport-fit=cover\">",
            f"<title>{esc(page_title)}</title>",
            f"<meta name=\"description\" content=\"{esc(description)}\">",
            f"<link rel=\"canonical\" href=\"{esc(canonical)}\">",
            "<meta name=\"robots\" content=\"index, follow, "
            "max-image-preview:large\">",
            "<meta property=\"og:type\" content=\"website\">",
            f"<meta property=\"og:title\" content=\"{esc(page_title)}\">",
            "<meta property=\"og:description\" "
            f"content=\"{esc(description)}\">",
            f"<meta property=\"og:url\" content=\"{esc(canonical)}\">",
            "<meta property=\"og:site_name\" "
            f"content=\"{esc(brand)}\">",
            "<meta property=\"og:image\" "
            f"content=\"{esc(image_abs)}\">",
            "<meta name=\"twitter:card\" content=\"summary_large_image\">",
            f"<meta name=\"twitter:title\" content=\"{esc(page_title)}\">",
            "<meta name=\"twitter:description\" "
            f"content=\"{esc(description)}\">",
            "<meta name=\"twitter:image\" "
            f"content=\"{esc(image_abs)}\">",
            _CHROME_CSS_LINK, IMAGE_PRECONNECT,
            GA4_TAG,
            "</head>"]

    active_kind = "topic" if kind == "topic" else "section"
    # Phase 8 (A5.8): an empty hub page gets the hub-empty class —
    # the covers box goes full width instead of 760px in a 1320px
    # column (the page is otherwise blank).
    empty_class = " hub-empty" if not stories else ""
    body = ["<body>",
            _static_masthead(active_kind, page_slug),
            f"<main class=\"section-main{empty_class}\">",
            "<div class=\"section-head\">",
            "<nav class=\"crumbs\" aria-label=\"Breadcrumb\">"
            f"<a href=\"/\">Home</a> › <span>{esc(label)}</span></nav>",
            # Phase 4: topic pages carry the "War & Conflicts"
            # eyebrow, matching the SPA TopicPage.
            *([f"<p class=\"eyebrow\">War &amp; Conflicts</p>"]
              if kind == "topic" else []),
            f"<h1>{esc(h1_label)}</h1>",
            f"<p class=\"blurb\">{esc(blurb)}</p>"]
    if hub_seo:
        related = " · ".join(
            f'<a href="{esc(u)}">{esc(t)}</a>' for t, u in hub_seo[2])
        body.append(f'<p class="hub-intro">{esc(hub_seo[1])}</p>'
                    f'<p class="hub-related">Related coverage: '
                    f'{related}</p>')
    count = len(stories)
    body.append("</div>")
    # Design/layout L-01: the news comes first. The lead story
    # feature and the card grid render BEFORE the hub outline and
    # coverage panels, so the first viewport of a hub page is news,
    # not text boxes. The panels keep their styling; only their
    # document order changes. (The outline + data calls sit after
    # the cards; the pagination region at the END of this function
    # is untouched.) On a hub with no stories yet there is no news
    # to lead with, so the outline and the honest empty state
    # render in that order instead.
    if not stories:
        body.append(_hub_outline_html(kind=kind, page_slug=page_slug,
                                      page=page, label=label))
        body.append(f"<p class=\"empty\">No {esc(label)} stories yet. "
                    "Stories will appear here as soon as they are "
                    "collected, checked and published.</p>")
    else:
        # Lead story as a full-width feature card, the rest as a
        # uniform card grid (Phase 37) — the river list is gone.
        # Design/layout L-05: on a topic page the lead is the
        # first ON-TOPIC story, not blindly stories[0]; the
        # remaining stories (including the skipped newest one)
        # still appear in the grid, in order, so nothing is lost.
        if kind == "topic":
            lead_index = _pick_topic_lead(stories, page_slug)
        else:
            lead_index = 0
        lead = stories[lead_index]
        rest = stories[:lead_index] + stories[lead_index + 1:]
        body.append(_story_feature(lead, site_url))
        if rest:
            body.append("<div class=\"section-grid\">")
            for story in rest:
                body.append(_story_card(story, site_url))
            body.append("</div>")
        body.append(_hub_outline_html(kind=kind, page_slug=page_slug,
                                      page=page, label=label))
        body.append(_hub_data_html(kind=kind, page_slug=page_slug,
                                   stories=stories, label=label,
                                   page=page,
                                   total_stories=total_stories))
    # Hub pagination (GRAPE #5, site-links): the nav goes at the
    # END of the hub page, after the story cards — page 1 links
    # every later page, so every spoke is hub-linked.
    if total_pages > 1:
        body.append(_render_hub_pagination(
            kind=kind, page_slug=page_slug, label=label,
            page=page, total_pages=total_pages))
    body.append("</main>")
    body.append(_static_footer())
    body.append("</body>")
    body.append("</html>")
    return "\n".join(head + body) + "\n"


#: The Vite build's asset tags in a built ``index.html`` — only
#: tags pointing at the build's own ``./assets/`` files are ever
#: lifted into the pre-rendered homepage (never an arbitrary tag
#: from the file).
_VITE_SCRIPT_RE = re.compile(
    r"<script[^>]+type=\"module\"[^>]+src=\"([^\"]+)\"[^>]*>"
    r"\s*</script>", re.IGNORECASE)
_VITE_STYLE_RE = re.compile(
    r"<link[^>]+rel=\"stylesheet\"[^>]+href=\"([^\"]+)\"[^>]*>",
    re.IGNORECASE)
_VITE_ASSET_RE = re.compile(r"^\.?/assets/[^\"<>]+\.(js|css)$")


def _spa_tags(vite_dist: str | Path | None) -> str:
    """The SPA bundle tags to carry on the pre-rendered homepage
    (Phase 40, E3): the ``<script type="module">`` and
    ``<link rel="stylesheet">`` tags from a Vite build's
    ``index.html`` (``vite_dist`` — e.g. ``frontend/dist``), rebuilt
    from the matched asset paths so only the build's own
    ``./assets/`` files are ever referenced. Returns ``""`` when
    there is no Vite build to read (a plain sitegen run): the
    homepage is still a complete static page, it just does not
    boot the SPA. The tags go in ``<head>``, exactly where Vite
    puts them in its own shell; module scripts are deferred, so
    they run after the static content is parsed."""
    if vite_dist is None:
        return ""
    shell = Path(vite_dist) / "index.html"
    if not shell.is_file():
        return ""
    try:
        text = shell.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""
    tags = []
    for match in _VITE_SCRIPT_RE.finditer(text):
        src = match.group(1)
        if _VITE_ASSET_RE.match(src):
            tags.append(f"<script type=\"module\" crossorigin "
                        f"src=\"{esc(src)}\"></script>")
    for match in _VITE_STYLE_RE.finditer(text):
        href = match.group(1)
        if _VITE_ASSET_RE.match(href):
            tags.append(f"<link rel=\"stylesheet\" crossorigin "
                        f"href=\"{esc(href)}\">")
    return "\n".join(tags)


#: The brand favicon (same inline SVG tile as the SPA shell's
#: ``frontend/index.html``), so the pre-rendered homepage keeps
#: the red 7 tab icon instead of falling back to a missing
#: ``/favicon.ico``.
_FAVICON_HREF = (
    "data:image/svg+xml,%3Csvg xmlns='https://www.w3.org/2000/svg' "
    "viewBox='0 0 40 40'%3E%3Crect width='40' height='40' rx='11' "
    "fill='%23E0182D'/%3E%3Cpath d='M9.5 9.2H30.8V14.1L20.6 31.2H14.3L24.3 "
    "14.6H9.5Z' fill='%23fff'/%3E%3Crect x='17' y='19.6' width='15' "
    "height='1.7' fill='%23E0182D'/%3E%3Crect x='17' y='24.2' width='15' "
    "height='1.7' fill='%23E0182D'/%3E%3Cpolygon points='12.40,21.50 "
    "13.31,23.95 15.92,24.06 13.87,25.68 14.57,28.19 12.40,26.75 10.23,"
    "28.19 10.93,25.68 8.88,24.06 11.49,23.95' fill='%23fff'/%3E%3C/svg%3E")


def _render_homepage_pagination(*, page: int, total_pages: int) -> str:
    """Pagination nav for the pre-rendered homepage (design/layout
    L-07): the same shape as the hub pagination (GRAPE #5) but
    rooted at ``/`` — page 1 is ``/``, page 2+ lives at
    ``/page/<n>/``. Empty when the homepage fits on one page.
    Class names match the hub nav (``pagination`` / ``page-prev`` /
    ``page-num`` / ``page-current`` / ``page-next``) so the one
    pagination style serves both."""
    if total_pages <= 1:
        return ""
    parts = ['<nav class="pagination" aria-label="More stories">']
    if page > 1:
        prev = "/" if page == 2 else f"/page/{page - 1}/"
        parts.append(
            f"<a class=\"page-prev\" href=\"{esc(prev)}\">"
            "Newer stories</a>")
    for num in range(1, total_pages + 1):
        href = "/" if num == 1 else f"/page/{num}/"
        if num == page:
            parts.append(f"<span class=\"page-current\" "
                         f"aria-current=\"page\">{num}</span>")
        else:
            parts.append(
                f"<a class=\"page-num\" href=\"{esc(href)}\">"
                f"Page {num}</a>")
    if page < total_pages:
        parts.append(
            f"<a class=\"page-next\" href=\"/page/{page + 1}/\">"
            "Older stories</a>")
    parts.append("</nav>")
    return "".join(parts)


def _render_homepage(*, stories: list[dict], site_url: str,
                     brand: str, spa_tags: str = "",
                     page: int = 1, total_pages: int = 1) -> str:
    """The pre-rendered homepage (Phase 40, E3) — the fix for the
    JS-only shell: the raw HTML of ``dist/index.html`` carries the
    stories and links, so a no-JS fetch or a crawler sees the front
    page without running any JavaScript.

    ``stories`` are the homepage stories, newest first (capped by
    the caller), each a dict with ``title``, ``url`` (absolute
    static article URL), ``published`` (human date string or None),
    ``dek``, ``image`` (story photo URL or None) and the story's
    section label/url — the same shape as the section-page entries.
    Which stories qualify is the caller's rule (design/layout L-13:
    major Politics / US / war-topic stories, falling back to
    major-only when none qualify — see :func:`_is_homepage_story`).
    ``page`` / ``total_pages`` paginate the homepage over
    ``/page/<n>/`` (design/layout L-07); page 1 is ``/``.
    Titles are used word-for-word (owner law: never shortened).
    The page is the shared masthead (big wordmark, two-line menu),
    a "Latest news" head with the slogan, the lead story as a
    feature card, the rest as a uniform card grid, and the shared
    four-column footer — all in the new React design's tokens
    (Phase 3: Caslon headlines, Franklin body, red #e0182d, dark
    navy masthead/footer, white reading surface; see
    :data:`_CHROME_CSS`). Self-canonical, title + meta description,
    OG + Twitter tags (the brand image). No source name appears
    anywhere (no-source-mention rule, owner 2026-11-30); no
    newsletter/signup, no RSS button.

    SPA compatibility: the whole page sits inside ``<div
    id="root">`` and ``spa_tags`` (from :func:`_spa_tags`) carries
    the Vite bundle into ``<head>``. With JavaScript, React's
    ``createRoot`` clears ``#root`` on first render (React docs)
    and the app takes over from the same ``newsroom.json`` data —
    the static page is the no-JS/crawler fallback, not a second
    app. Without ``spa_tags`` the page is pure static HTML and
    still complete. All values are escaped; the page is
    self-contained (inline styles only, plus the SPA assets when
    given)."""
    # Design/layout L-07: page 2+ is its own URL with its own
    # canonical, and its title/description carry the page number
    # so paginated homepage pages never share a title or meta
    # description with page 1 (same rule as hub pagination).
    canonical = f"{site_url.rstrip('/')}/"
    page_title = f"{brand} — News from around the world, as it happens"
    description = (f"{brand} — News from around the world, as it "
                   "happens. Full stories, updated as they publish.")
    if page > 1:
        canonical = f"{site_url.rstrip('/')}/page/{page}/"
        page_title = f"{page_title} — Page {page}"
        description = f"{description} Page {page}."
    image_abs = f"{site_url.rstrip('/')}/og-image.png"
    lead_img = (_absolute_url(site_url, stories[0].get("image"))
                if stories else None)

    head = ["<!DOCTYPE html>", "<html lang=\"en\">", "<head>",
            "<meta charset=\"utf-8\">",
            "<meta name=\"viewport\" content=\"width=device-width, "
            "initial-scale=1, viewport-fit=cover\">",
            "<meta name=\"color-scheme\" content=\"light only\">",
            "<meta name=\"theme-color\" content=\"#ffffff\">",
            f"<title>{esc(page_title)}</title>",
            f"<meta name=\"description\" content=\"{esc(description)}\">",
            f"<link rel=\"canonical\" href=\"{esc(canonical)}\">",
            "<meta name=\"robots\" content=\"index, follow, "
            "max-image-preview:large\">",
            "<meta property=\"og:type\" content=\"website\">",
            f"<meta property=\"og:title\" content=\"{esc(page_title)}\">",
            "<meta property=\"og:description\" "
            f"content=\"{esc(description)}\">",
            f"<meta property=\"og:url\" content=\"{esc(canonical)}\">",
            "<meta property=\"og:site_name\" "
            f"content=\"{esc(brand)}\">",
            "<meta property=\"og:image\" "
            f"content=\"{esc(image_abs)}\">",
            "<meta name=\"twitter:card\" content=\"summary_large_image\">",
            f"<meta name=\"twitter:title\" content=\"{esc(page_title)}\">",
            "<meta name=\"twitter:description\" "
            f"content=\"{esc(description)}\">",
            "<meta name=\"twitter:image\" "
            f"content=\"{esc(image_abs)}\">",
            f"<link rel=\"icon\" href=\"{_FAVICON_HREF}\">",
            _CHROME_CSS_LINK, IMAGE_PRECONNECT]
    if lead_img:
        head.insert(-1, "<link rel=\"preload\" as=\"image\" "
                    f"href=\"{esc(lead_img)}\" fetchpriority=\"high\">")
    if spa_tags:
        head.append(spa_tags)
    head.append(GA4_TAG)
    head.append("</head>")

    body = ["<body>", "<div id=\"root\">",
            _static_masthead("home"),
            "<main class=\"section-main\">",
            "<div class=\"home-head\">",
            f"<h1>Latest news{'' if page == 1 else f' — Page {page}'}</h1>",
            "<p class=\"blurb\">News from around the world, "
            "as it happens.</p>"]
    count = len(stories)
    body.append("</div>")
    if not stories:
        body.append("<p class=\"empty\">No stories yet. Stories will "
                    "appear here as soon as they are collected, "
                    "checked and published.</p>")
    else:
        # Lead story as a full-width feature card, the rest as a
        # uniform card grid — the same shapes as the section pages.
        body.append(_story_feature(stories[0], site_url))
        if len(stories) > 1:
            body.append("<div class=\"section-grid\">")
            for story in stories[1:]:
                body.append(_story_card(story, site_url))
            body.append("</div>")
    # Design/layout L-07: the homepage is no longer a dead end —
    # the pagination nav links older homepage stories, like the
    # hubs do.
    if total_pages > 1:
        body.append(_render_homepage_pagination(page=page,
                                                total_pages=total_pages))
    body.append("</main>")
    body.append(_static_footer())
    body.append("</div>")
    body.append("</body>")
    body.append("</html>")
    return "\n".join(head + body) + "\n"


def _homepage_entry_from_story(story: dict, site_url: str,
                               brand: str) -> dict:
    """One homepage entry from a ``newsroom.json`` story dict
    (used by the ``--homepage-only`` rebuild): the story's title
    word-for-word, its static article URL, a human publish date,
    its dek and photo, and its section label/url. ``major`` is
    carried through so the caller can apply the homepage's
    major-only rule."""
    slug = story.get("id") or ""
    section = story.get("section") or "world"
    published = None
    dt = None
    raw = story.get("published")
    if raw:
        try:
            dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            published = _fmt_date(dt)
        except ValueError:
            published = None
            dt = None
    return {
        "title": clean_text(story.get("title")) or slug,
        "url": _article_page_url(site_url, slug),
        "published": published,
        "published_dt": dt,
        "dek": clean_text(story.get("dek")),
        "image": story.get("image"),
        "image_alt": story.get("imageAlt"),
        # Design audit 2026-12-03 (L-19/R-11): measured dimensions
        # + thumb variant, carried through so the feature/card
        # emitters can emit width/height + srcset.
        "image_thumb": story.get("imageThumb"),
        "image_width": story.get("imageWidth"),
        "image_height": story.get("imageHeight"),
        "thumb_width": story.get("thumbWidth"),
        "section": section,
        "section_label": SECTION_INFO.get(section, (section, ""))[0],
        "section_url": f"/{section}/",
        "major": story.get("major", True),
        # Design/layout L-13: topic filing rides along so the
        # homepage-only rebuild can apply the same Politics / US /
        # war rule as the full build.
        "topics": list(story.get("topics") or []),
    }


def build_homepage_only(out_dir: str | Path,
                        site_url: str = "https://usnews7.com",
                        brand: str = "USNews7",
                        vite_dist: str | Path | None = None) -> dict:
    """Regenerate ONLY the homepage pages (``index.html`` plus
    ``/page/<n>/`` when the pool spills past one page) in an
    already-built ``out_dir`` (Phase 40, E3; pagination per
    design/layout L-07): the deploy workflow merges the Vite build
    into ``dist/`` AFTER the full sitegen run, and that merge
    overwrites ``index.html`` with the JS-only shell — this step
    runs last and writes the pre-rendered homepage back, with the
    SPA bundle tags from the fresh Vite build (``vite_dist``) so
    the app still boots. The SPA tags ride on page 1 only; page
    2+ is pure static.

    The stories come from ``out_dir/data/newsroom.json`` (written by
    the full build just before): no database access, no migrations,
    deterministic — the same newsroom rebuilds the same homepage.
    Raises :class:`FileNotFoundError` when the newsroom file is
    missing (run the full build first)."""
    out_dir = Path(out_dir)
    newsroom_path = out_dir / "data" / "newsroom.json"
    if not newsroom_path.is_file():
        raise FileNotFoundError(
            "homepage-only rebuild needs a built site: "
            f"{newsroom_path} is missing — run the full build first")
    newsroom = json.loads(newsroom_path.read_text(encoding="utf-8"))
    entries = [_homepage_entry_from_story(story, site_url, brand)
               for story in newsroom.get("stories", [])]
    major = [e for e in entries if e.get("major", True)] or entries
    # Design/layout L-13 + L-07: the same Politics / US / war
    # rule and the same pagination as the full build (see
    # build_site) — the homepage-only rebuild is the deploy's last
    # writer of the homepage, so it must regenerate every
    # homepage page, not just index.html.
    pool = [e for e in major if _is_homepage_story(e)] or major
    home_pages = [pool[i:i + HOMEPAGE_MAX_STORIES]
                  for i in range(0, len(pool), HOMEPAGE_MAX_STORIES)] or [[]]
    stories = home_pages[0]
    total_pages = len(home_pages)
    for page_no, chunk in enumerate(home_pages, start=1):
        if page_no == 1:
            home_path = out_dir / "index.html"
        else:
            home_path = out_dir / "page" / str(page_no) / "index.html"
        # Fix #64: the homepage-only rebuild is the deploy's last
        # writer of the homepage, so the WebSite JSON-LD must be
        # added here too — otherwise the full build's schema would
        # be lost on every deploy.
        homepage = _inject_json_ld(
            _render_homepage(stories=chunk, site_url=site_url,
                             brand=brand,
                             spa_tags=_spa_tags(vite_dist)
                             if page_no == 1 else "",
                             page=page_no, total_pages=total_pages),
            _website_json_ld(site_url=site_url, brand=brand,
                             description=_HOMEPAGE_DESCRIPTION.format(
                                 brand=brand)))
        _write(home_path, homepage)
    return {"homepage_stories": len(stories),
            "homepage_pages": total_pages,
            "out_dir": str(out_dir)}


# ---------------------------------------------------------------------------
# Redirects (Fix #63, CANON-301) + image rehost (Fix #37, IMG-MIGRATE)
# ---------------------------------------------------------------------------

#: The SPA's own hash routes, kept verbatim from
#: ``frontend/public/_redirects``: plain paths with no static
#: counterpart that the app serves at ``/#<route>``.
#:
#: Audit fix (2026-12-03): the old section rules redirected the
#: section paths to SPA hash fragments (``/world`` -> ``/#world``).
#: That was written when sections were SPA-only, but the section
#: pages are real static pages now (Phase 30) — a bare ``/world``
#: must 301 to the real ``/world/`` page, not to a hash fragment,
#: and the trailing-slash rules (``/world/`` -> ``/#world``) are
#: removed outright: a static file is served before a redirect is
#: evaluated on Cloudflare Pages, so they never fired — but if
#: that precedence ever changed they would break the real page.
#: The same applies to ``/section/*`` (now -> the real section
#: page) and ``/story/*`` (now -> the real article page).
#: ``/saved`` stays a hash route: it is a SPA-only view with no
#: static page.
_SPA_REDIRECT_RULES: tuple[str, ...] = (
    "/world /world/ 301",
    "/us /us/ 301",
    "/politics /politics/ 301",
    "/business /business/ 301",
    "/tech /tech/ 301",
    "/science /science/ 301",
    "/health /health/ 301",
    "/sports /sports/ 301",
    "/culture /culture/ 301",
    "/opinion /opinion/ 301",
    "/section/* /:splat/ 301",
    "/saved /#saved 301",
    "/saved/ /#saved 301",
    "/story/* /article/:splat/ 301",
)

#: Statuses Cloudflare Pages _redirects accepts for a redirect.
#: There is no 410: a purged URL that should be "gone" is left
#: without a rule, so it serves the real 404 page (see
#: ``data/redirects.json``).
_REDIRECT_STATUSES = frozenset({"301", "302", "303", "307", "308"})


def _load_extra_redirects(path: str | Path | None = None) -> list[dict]:
    """Extra redirect rules from ``data/redirects.json`` — the
    mechanism for purged URLs (Fix #63): a rule here 301s a
    retired URL to the page that replaces it; leaving a URL out
    lets it serve the real 404 page (the 410 path). Returns
    ``[{"from": ..., "to": ..., "status": ...}]``, empty when
    the file is absent. A malformed rule fails the build loudly
    — a bad redirect must never ship silently."""
    path = Path(path) if path is not None else (
        PROJECT_ROOT / "data" / "redirects.json")
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    rules = data.get("redirects", []) if isinstance(data, dict) else []
    out: list[dict] = []
    for rule in rules:
        if not isinstance(rule, dict):
            raise SiteGateError(
                f"bad redirect rule in {path}: {rule!r} (not an object)")
        src, dst, status = (rule.get("from"), rule.get("to"),
                            str(rule.get("status", "301")))
        if (not isinstance(src, str) or not src.startswith("/")
                or " " in src or not isinstance(dst, str)
                or not (dst.startswith("/") or dst.startswith("http"))
                or " " in dst or status not in _REDIRECT_STATUSES):
            raise SiteGateError(
                f"bad redirect rule in {path}: {rule!r} (need "
                "'from' starting with '/', 'to' a site path or "
                "absolute URL, 'status' one of "
                f"{sorted(_REDIRECT_STATUSES)})")
        out.append({"from": src, "to": dst, "status": status})
    return out


def render_redirects_text(*, category_targets: dict,
                          topic_targets,
                          extra_redirects: list[dict]) -> str:
    """The full ``_redirects`` file for Cloudflare Pages (Fix
    #63): the SPA hash routes, the legacy ``/category/<slug>/``
    URLs 301'd to the real section pages, the legacy
    ``/topic/<id>/`` URLs 301'd to the real topic pages, and the
    extra rules from ``data/redirects.json``. The old
    meta-refresh redirect pages are gone — a crawler now gets a
    real HTTP 301, not a refresh to a hash fragment. No rule
    redirects to the homepage: a retired URL goes to the page
    that replaces it, or it 404s."""
    lines = [
        "# Cloudflare Pages redirects for usnews7.com.",
        "# GENERATED — do not hand-edit. Regenerate with:",
        "#   python scripts/build_redirects.py",
        "# (it reads data/redirects.json and the legacy mappings",
        "# in backend/app/sitegen/build.py). build_site writes the",
        "# same text to dist/_redirects on every build; the copy",
        "# that actually ships is frontend/public/_redirects,",
        "# because the deploy merges the Vite build (which carries",
        "# frontend/public/) into dist/ AFTER sitegen runs and",
        "# overwrites dist/_redirects with it. Keep the two in",
        "# sync by regenerating the committed file whenever the",
        "# rules change.",
        "#",
        "# Rules, in order (first match wins):",
        "# - the SPA's hash routes (plain paths, no static file)",
        "# - legacy /category/<slug>/ URLs -> real section pages",
        "# - legacy /topic/<id>/ URLs -> real topic pages",
        "# - extra rules from data/redirects.json (purged URLs)",
        "# No rule redirects to the homepage. Cloudflare Pages",
        "# _redirects has no 410 status: a purged URL that should",
        "# be \"gone\" is left without a rule, so it serves the",
        "# real 404 page (filed for removal in Search Console).",
        "",
        "# www -> apex (SEO audit 2026-12-13: www served a full",
        "# duplicate of the site with 200; one canonical host only)",
        "https://www.usnews7.com/* https://usnews7.com/:splat 301",
        "",
        "# SPA hash routes",
    ]
    lines.extend(_SPA_REDIRECT_RULES)
    lines += ["", "# Legacy category URLs -> real section pages"]
    for slug in sorted(category_targets):
        section = category_targets[slug]
        lines.append(f"/category/{slug} /{section}/ 301")
        lines.append(f"/category/{slug}/ /{section}/ 301")
    lines += ["", "# Legacy topic ids -> real topic pages"]
    for topic_id in sorted(topic_targets):
        mapped = _TOPIC_BY_ID.get(topic_id)
        if mapped is None:
            continue
        slug, _label = mapped
        if slug == topic_id:
            continue
        lines.append(f"/topic/{topic_id} /topic/{slug}/ 301")
        lines.append(f"/topic/{topic_id}/ /topic/{slug}/ 301")
    if extra_redirects:
        lines += ["", "# Extra rules (data/redirects.json)"]
        for rule in extra_redirects:
            lines.append(
                f"{rule['from']} {rule['to']} {rule['status']}")
    lines.append("")
    return "\n".join(lines)


def _rehost_story_images(newsroom: dict, copied: dict) -> int:
    """Fix #37 (IMG-MIGRATE): point every story image that is a
    stored file at the copy served from usnews7.com itself
    (``/images/<name>``) instead of the repo's raw host. The
    build already copies every used hero image (and thumbnail)
    into dist/images/; the newsroom just kept pointing at the raw
    host for Mode R images. Only URLs starting with the raw-host
    base are rewritten, and only when the file was actually
    copied — a publisher's remote feed image (Mode B) is left
    alone. The LIVE fast-path newsroom is built before this runs
    and is never passed through here: it keeps raw-host URLs so
    fresh stories render before the next deploy. Returns the
    number of image URLs rewritten."""
    rehosted = 0
    for story in newsroom.get("stories", []):
        for key in ("image", "imageThumb"):
            url = story.get(key)
            if not url or not url.startswith(RAW_IMAGES_BASE):
                continue
            local_path = url[len(RAW_IMAGES_BASE):]
            dist_rel = copied.get(local_path)
            if dist_rel:
                story[key] = "/" + dist_rel
                rehosted += 1
    return rehosted


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------

_EMAIL_RE = re.compile(
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PROTECTED_BLOCK_RE = re.compile(
    r"(<!--email_off-->.*?<!--/email_off-->"
    r"|<script\b.*?</script>|<style\b.*?</style>)",
    re.S | re.I)


def _protect_bare_emails(html: str) -> str:
    """Wrap bare email addresses in text nodes with email_off.

    Source articles (NASA/USGS/FBI releases) carry contact emails
    in the body; Cloudflare obfuscation rewrites each into a
    /cdn-cgi/l/email-protection link that crawlers report as a
    broken internal link (Semrush 2026-12-14: exactly the 12
    pages with body emails). Tags/attributes and script/style
    blocks are left alone; JSON-LD emails are \\u0040-escaped in
    _json_ld_script instead."""
    out = []
    for chunk in _PROTECTED_BLOCK_RE.split(html):
        if not chunk or _PROTECTED_BLOCK_RE.fullmatch(chunk):
            out.append(chunk)
            continue
        parts = re.split(r"(<[^>]*>)", chunk)
        for i, part in enumerate(parts):
            if i % 2 == 0 and "@" in part:
                parts[i] = _EMAIL_RE.sub(
                    r"<!--email_off-->\g<0><!--/email_off-->", part)
        out.append("".join(parts))
    return "".join(out)


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix == ".html":
        if "</head>" in content and "feed.xml" not in content:
            content = content.replace(
                "</head>",
                '<link rel="alternate" type="application/rss+xml" '
                'title="USNews7 RSS" href="/feed.xml">'
                '<link rel="alternate" type="text/plain" '
                'title="USNews7 llms.txt" href="/llms.txt">\n</head>', 1)
        content = _protect_bare_emails(content)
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


def _read_last_deploy_at(db_path: Path) -> datetime | None:
    """Last successful deploy timestamp from ``data/last_deploy.json``
    (next to the DB), or None when no deploy has run or the file is
    unreadable. Best-effort: the live-JSON filter treats a missing
    value as "no deploy yet" (only Mode B is live-safe)."""
    try:
        record = json.loads(
            (Path(db_path).parent / "last_deploy.json").read_text(
                encoding="utf-8"))
        value = record.get("deployed_at")
        if not value:
            return None
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(
            tzinfo=timezone.utc)
    except Exception:  # noqa: BLE001 - missing/corrupt record: no deploy
        return None


def build_site(db_path: str | Path, out_dir: str | Path,
               site_url: str = "https://usnews7.com",
               brand: str = "USNews7",
               images_dir: str | Path | None = None,
               settings: Settings | None = None,
               with_admin: bool = False,
               live_json_path: str | Path | None = None,
               vite_dist: str | Path | None = None) -> dict:
    """Generate the whole site from ``db_path`` into ``out_dir``.

    Returns a stats dict (article/page/sitemap/feed counts). The
    database is migrated first (idempotent); only ``published``
    articles are read. Deterministic: same database, byte-identical
    output. With ``with_admin=True`` the Phase 10 admin dashboard
    is also generated into ``out_dir/admin/`` (its pages carry
    generation times, so they are not part of the byte-identical
    guarantee). With ``live_json_path`` set, the live (fast-path)
    newsroom — the subset of stories safe to serve before the next
    deploy — is also written there (the collect cycle asks for it;
    the deploy does not). With ``vite_dist`` set (a Vite build dir,
    e.g. ``frontend/dist``), the pre-rendered homepage also carries
    the SPA bundle tags from that build (see :func:`_spa_tags`).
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

    # Copy the stored hero images actually used (deterministic order),
    # plus each hero's thumbnail sibling when one exists on disk.
    # ``thumb_widths`` records each copied thumbnail's MEASURED width
    # (never guessed) for the newsroom JSON's srcset descriptors.
    copied: dict[str, str] = {}
    thumb_widths: dict[str, int] = {}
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
        thumb_src = src_path.with_name(
            src_path.stem + "-thumb" + src_path.suffix)
        if thumb_src.is_file():
            thumb_dest = images_out / thumb_src.name
            shutil.copyfile(thumb_src, thumb_dest)
            thumb_local = str(Path(image["local_path"]).with_name(
                Path(image["local_path"]).stem + "-thumb"
                + Path(image["local_path"]).suffix))
            copied[thumb_local] = f"images/{thumb_src.name}"
            try:
                with PILImage.open(thumb_src) as thumb_im:
                    thumb_widths[thumb_local] = thumb_im.width
            except Exception:
                # A thumbnail that cannot be measured is not served
                # as a srcset variant (the full image still is).
                copied.pop(thumb_local, None)
                thumb_dest.unlink(missing_ok=True)

    # Fix #64: publish the true USNews7 mark at its stable URL.
    # The file ships in frontend/public/ (the Vite build carries
    # it into dist/ on deploy); this copy makes a plain local
    # build complete too, so the publisher logo the JSON-LD
    # points at always resolves.
    logo_src = PROJECT_ROOT / "frontend" / "public" / "usnews7-logo.png"
    if logo_src.is_file():
        # copyfile does not create the destination directory (unlike
        # _write): a build that copies no image would have no out_dir
        # yet, so make it first.
        out_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(logo_src, out_dir / "usnews7-logo.png")

    # Phase 41 (T-08): ship the webfonts into dist/fonts/ so the
    # @font-face rules in _CHROME_CSS resolve on every static
    # page. A missing file is skipped, never fatal — the page
    # still renders in its fallback stack.
    _write(out_dir / "assets" / _CHROME_CSS_NAME, _CHROME_CSS)
    fonts_dir = out_dir / "fonts"
    for font_name in _FONT_FILES:
        font_src = (PROJECT_ROOT / "frontend" / "src" / "assets"
                    / "fonts" / font_name)
        if font_src.is_file():
            fonts_dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(font_src, fonts_dir / font_name)

    # Deploy-time gate (owner order 2026-11-29): a published article
    # without a full body or a stored HD image never reaches the
    # live site. Since 2026-11-30 the gate EXCLUDES such articles
    # from the build (logged loudly, listed in the returned stats)
    # instead of failing the whole build — one bad article used to
    # freeze the newsroom and every deploy for hours.
    articles, gate_excluded = _exclude_gate_offenders(
        articles, settings, copied)

    # Newsroom JSON — the React frontend's data file (Phase 15).
    # Same bar as the gate above, checked against the GENERATED
    # file itself: every shipped article must appear as a story
    # with a full body and a stored HD image, and nothing fictional
    # or invented may be in it. An offender found here is excluded
    # and the file is rebuilt without it (same rule as the gate);
    # only a failure that names no article at all (a systemic
    # problem with the file itself) still fails the build loudly.
    newsroom = build_newsroom(articles, copied, thumb_widths=thumb_widths)
    newsroom_offenders = verify_newsroom(newsroom, articles, settings,
                                         copied)
    for _attempt in range(2):
        if not newsroom_offenders:
            break
        slugs = {o["slug"] for o in newsroom_offenders
                 if o.get("slug") != "(newsroom)"}
        if not slugs:
            break
        for offender in newsroom_offenders:
            if offender.get("slug") in slugs:
                _log_gate_excluded(offender)
        gate_excluded.extend(sorted(slugs))
        articles = [a for a in articles if a.get("slug") not in slugs]
        newsroom = build_newsroom(articles, copied,
                                  thumb_widths=thumb_widths)
        newsroom_offenders = verify_newsroom(newsroom, articles, settings,
                                             copied)
    if newsroom_offenders:
        lines = ["NEWSROOM GATE FAILED: the generated newsroom.json "
                 "does not cover every published article with a full "
                 "body and a stored HD image:"]
        for offender in newsroom_offenders:
            lines.append(f" - {offender['slug']}: "
                         + "; ".join(offender["missing"]))
        lines.append("Refusing to build: the frontend data file must "
                     "never ship an excerpt-only, imageless or "
                     "invented story.")
        raise SiteGateError("\n".join(lines))

    # Live (fast-path) newsroom — see newsroom.build_live_newsroom.
    # Written next to the DB (data/newsroom.json) only when the
    # caller asks (the collect cycle does; the deploy does not).
    # It is built FIRST, from the raw-host newsroom: the frontend
    # fetches the live file from the repo before the next deploy,
    # so its image URLs must resolve WITHOUT a deploy — the
    # raw-host URLs do (the files are committed by the same
    # cycle), while /images/ URLs would 404 until the deploy
    # lands (Phase 26b grey boxes). The live file therefore keeps
    # the raw-host URLs on purpose; only the DEPLOYED newsroom
    # below is rehosted. The collect workflow commits data/, so
    # the live file reaches the repo in the same cycle that
    # published the stories, and the frontend fetches it from
    # the repo instead of waiting for the next batched deploy.
    if live_json_path is not None:
        live = build_live_newsroom(
            newsroom, _read_last_deploy_at(db_path))
        _write(Path(live_json_path),
               json.dumps(live, ensure_ascii=False, indent=2) + "\n")

    # Fix #37 (IMG-MIGRATE): serve stored images from usnews7.com
    # itself. The newsroom is rewritten AFTER the live build above
    # (whose Mode R checks still expect the raw-host URL, and
    # whose live file must keep raw-host URLs) and BEFORE the
    # deployed newsroom.json is written — so the deployed
    # newsroom, the related links and every rendered page all
    # point at the /images/ copies made above, and nothing the
    # deployment serves still references raw.githubusercontent.com
    # for a stored image.
    images_rehosted = _rehost_story_images(newsroom, copied)

    _write(out_dir / "data" / "newsroom.json",
           json.dumps(newsroom, ensure_ascii=False, indent=2) + "\n")

    # Full static article pages (P0 indexing fix, 2026-12-01):
    # every published article gets a real indexable page at
    # /article/<slug>/ with its full body, hero image, publish
    # date, self-canonical, NewsArticle JSON-LD and OG tags. The
    # old meta-refresh stubs are gone. Category/topic URLs below
    # stay redirects — only article pages change.
    by_slug = {story["id"]: story for story in newsroom["stories"]}
    # Related-story links (Phase 30, E5) — computed after the gate
    # so a related link never points at an excluded article.
    _fill_related(articles, by_slug, site_url)
    # Section page counts (audit fix, 2026-12-03): a section with
    # more than SECTION_PAGE_MAX_STORIES stories spills onto
    # /<section>/page/2/ — and that pagination page needs more than
    # one incoming link (it only got one, from the hub's own page 1).
    # The per-section story counts are computed here, before the
    # article loop, so each article page can link to its section's
    # page 2 in its "More in" band (see _render_article_page).
    _section_story_counts: dict[str, int] = {}
    for _a in articles:
        _s = by_slug.get(_a["slug"])
        if _s is None:
            continue
        _sec = _s.get("section") or "world"
        _section_story_counts[_sec] = \
            _section_story_counts.get(_sec, 0) + 1
    pages = 0
    # Fix #54: one description -> slug map for the whole build,
    # so _seo_description can keep every meta description unique.
    seen_descriptions: dict[str, str] = {}
    for index, article in enumerate(articles):
        story = by_slug.get(article["slug"])
        if story is None:
            # Cannot happen after the newsroom gate above (every
            # kept article has a story), but never crash the build
            # over one article: keep its old URL working.
            _write(out_dir / "article" / article["slug"] / "index.html",
                   _render_redirect(
                       target=f"/#story-{article['slug']}",
                       title=f"{article['title']} — {brand}",
                       note="This story has moved."))
            pages += 1
            continue
        # Up next (Phase 34): the next-newest article overall —
        # the SPA's full-width next story under the body. None for
        # the oldest article.
        next_up = None
        if index + 1 < len(articles):
            nxt = articles[index + 1]
            nxt_story = by_slug.get(nxt["slug"]) or {}
            next_up = {"title": nxt.get("title") or nxt["slug"],
                       "url": _article_page_url(site_url, nxt["slug"]),
                       "dek": nxt_story.get("dek"),
                       "image": nxt_story.get("image"),
                       "image_alt": nxt_story.get("imageAlt"),
                       # Design audit 2026-12-03 (L-19/R-11):
                       # measured dimensions + thumb variant for
                       # the "Up next" photo.
                       "image_thumb": nxt_story.get("imageThumb"),
                       "image_width": nxt_story.get("imageWidth"),
                       "image_height": nxt_story.get("imageHeight"),
                       "thumb_width": nxt_story.get("thumbWidth")}
        _write(out_dir / "article" / article["slug"] / "index.html",
               _render_article_page(article, story, site_url=site_url,
                                    brand=brand, next_up=next_up,
                                    seen_descriptions=seen_descriptions,
                                    section_total_pages=-(-
                                        _section_story_counts.get(
                                            story.get("section")
                                            or "world", 0)
                                        // SECTION_PAGE_MAX_STORIES)))
        pages += 1
    # Redirects for the old category/topic URLs (Fix #63, CANON-301):
    # the old meta-refresh pages are gone — a crawler now gets a
    # real HTTP 301 from the _redirects file, to the real section /
    # topic page, not a refresh to a SPA hash fragment. The mapping
    # is the same as the old pages used: a legacy engine-category
    # slug resolves through map_section (technology -> Tech,
    # politics -> Politics) and a computed section slug resolves
    # to itself (sports -> Sports), so no old category link breaks;
    # a /topic/<id>/ URL redirects to the matching war/conflict
    # topic page (/topic/iran-us/ -> /topic/iran-vs-america/).
    # The rules are written to dist/_redirects AND committed as
    # frontend/public/_redirects (regenerate with
    # scripts/build_redirects.py) — the deploy's Vite merge
    # overwrites dist/_redirects with the committed copy, so the
    # committed file is the one that ships.
    category_targets: dict[str, str] = {}
    topic_targets: set[str] = set()
    for article in articles:
        story = by_slug.get(article["slug"])
        if story is None:
            continue
        section = story["section"]
        # A legacy engine-category slug redirects to the section that
        # category MEANS (map_section) — not to one article's computed
        # section. Articles sharing a legacy category can classify
        # into different sections, so a per-article target would be
        # arbitrary (last write wins); the category's own meaning is
        # stable. A computed-section slug redirects to itself.
        category_targets[slugify(article["category"])] = map_section(
            article["category"])
        category_targets[slugify(section)] = section
        topic_targets.update(story.get("topics") or [])
    _write(out_dir / "_redirects",
           render_redirects_text(
               category_targets=category_targets,
               topic_targets=topic_targets,
               extra_redirects=_load_extra_redirects()))

    # Real section + topic pages (Phase 30, E6): the plain
    # /world, /us, ... and /topic/iran-vs-america ... URLs were
    # 404s (SPA hash anchors) and Google refused to index them
    # (2026-12-02). Each is now a real static page listing its
    # section's / topic's stories with links to the static article
    # pages. Generated on every build like the article pages, so
    # they deploy automatically and regenerate with the site. All
    # ten sections and all three war topics get a page, even one
    # with no stories yet (same honest empty state as the SPA).
    # Articles are newest-first, so each group's list is too.
    # (The old /topic/<id>/ meta-refresh pages are gone — the
    # legacy ids 301 to the label slugs below via _redirects, e.g.
    # /topic/iran-us/ -> /topic/iran-vs-america/.)
    section_groups: dict[str, list[dict]] = {
        sid: [] for sid in SECTION_ORDER}
    topic_groups: dict[str, list[dict]] = {
        slug: [] for slug in TOPIC_PAGES}
    for article in articles:
        story = by_slug.get(article["slug"])
        if story is None:
            continue
        pub_dt = (article["published_at"]
                  or article["original_published_at"]
                  or article["discovered_at"])
        section = story.get("section") or "world"
        entry = {
            "title": clean_text(article["title"]) or article["slug"],
            "url": _article_page_url(site_url, article["slug"]),
            "published": _fmt_date(pub_dt),
            "published_dt": pub_dt,
            "dek": clean_text(story.get("dek")),
            # Phase 8 (A4.11): the section cards carry the same
            # byline + read time as the homepage cards — the
            # newsroom story's read time, so the card meta can
            # render "USNews7 Newsroom · <date> · N min read".
            "read_mins": story.get("readMins"),
            # Card byline: opinion pieces are Nadeem's, news is
            # the newsroom's (story carries author_name).
            "author_name": story.get("author_name"),
            # Photo + section tag for the story cards (Phase 33):
            # the plain-text list never carried them, which is why
            # the section pages showed no images at all.
            "image": story.get("image"),
            "image_alt": story.get("imageAlt"),
            # Design audit 2026-12-03 (L-19/R-11): measured
            # dimensions + thumb variant, carried through so the
            # feature/card emitters can emit width/height + srcset.
            "image_thumb": story.get("imageThumb"),
            "image_width": story.get("imageWidth"),
            "image_height": story.get("imageHeight"),
            "thumb_width": story.get("thumbWidth"),
            "section": section,
            "section_label": SECTION_INFO.get(
                section, (section, ""))[0],
            "section_url": f"/{section}/",
        }
        if section in section_groups:
            section_groups[section].append(entry)
        for topic_id in (story.get("topics") or []):
            for slug, (tid, _, _) in TOPIC_PAGES.items():
                if tid == topic_id:
                    topic_groups[slug].append(entry)
    # Real section + topic pages (Phase 30, E6), paginated (GRAPE
    # #5, site-links): a hub with more than SECTION_PAGE_MAX_STORIES
    # stories spills onto /<hub>/page/2/ … so every spoke is
    # hub-linked; page 1 keeps the hub URL. ``section_pages``
    # still counts base hub pages only (11 + 8 = 19 — pinned by
    # T30.3); pagination pages are counted separately.
    section_pages = 0
    hub_pagination_pages = 0
    # Lastmod per pagination page (page 2+ only — page 1 joins the
    # sitemap with the other hubs below): newest story ON THAT PAGE.
    hub_page_lastmods: dict[str, object] = {}

    def _write_hub(kind: str, page_slug: str, label: str, blurb: str,
                   group: list[dict]) -> None:
        nonlocal pages, hub_pagination_pages
        chunks = _hub_page_chunks(group)
        total = len(chunks)
        for page_no, chunk in enumerate(chunks, start=1):
            if page_no == 1:
                hub_path = (out_dir / page_slug / "index.html"
                            if kind == "section"
                            else out_dir / "topic" / page_slug
                            / "index.html")
            else:
                hub_path = (out_dir / page_slug / "page"
                            / str(page_no) / "index.html"
                            if kind == "section"
                            else out_dir / "topic" / page_slug / "page"
                            / str(page_no) / "index.html")
                hub_pagination_pages += 1
                if chunk:
                    hub_page_lastmods[
                        f"{site_url}"
                        f"{_hub_page_url(kind, page_slug, page_no)}"] = \
                        chunk[0]["published_dt"]
            _write(hub_path,
                   _inject_json_ld(
                       _render_section_page(
                           kind=kind, page_slug=page_slug, label=label,
                           blurb=blurb, stories=chunk,
                           site_url=site_url, brand=brand,
                           page=page_no, total_pages=total,
                           total_stories=len(group)),
                       _hub_json_ld(kind=kind, page_slug=page_slug,
                                    label=label, blurb=blurb,
                                    site_url=site_url, brand=brand)))
            pages += 1

    for sid in SECTION_ORDER:
        label, blurb = SECTION_INFO[sid]
        _write_hub("section", sid, label, blurb, section_groups[sid])
        section_pages += 1
    for slug, (topic_id, label, blurb) in TOPIC_PAGES.items():
        _write_hub("topic", slug, label, blurb, topic_groups[slug])
        section_pages += 1

    # Trust pages (Fix #60, E-E-A-T): /about/, /newsroom/,
    # /contact/, /corrections/, /privacy/ — real pages with the
    # same chrome as the rest of the static site, linked from the
    # footer on every static page. Their URLs join the sitemap
    # below (no lastmod: they change only when the wording does).
    static_pages = 0
    for (page_slug, page_title, description, heading, intro,
         sections) in _STATIC_PAGES:
        _write(out_dir / page_slug / "index.html",
               _render_static_page(
                   path=f"/{page_slug}/", page_title=page_title,
                   description=description, heading=heading,
                   intro=intro, sections=sections,
                   site_url=site_url, brand=brand))
        pages += 1
        static_pages += 1

    # Pre-rendered homepage (Phase 40, E3): the raw HTML of
    # ``index.html`` carries the lead story + the latest stories
    # with links to their static article pages, so a no-JS fetch
    # or a crawler sees the front page instead of the empty Vite
    # shell. Design/layout L-13: major news only from Politics, US
    # and War (owner order 2026-11-30), falling back to major-only
    # when a build somehow ships zero qualifying stories.
    # Articles are newest-first, so the homepage list is too.
    # Written here, in the full build, so a plain local build ships
    # a complete site; the deploy workflow re-generates it AFTER
    # the Vite merge (``--homepage-only``) because that merge
    # overwrites ``index.html`` with the shell.
    home_entries = []
    for article in articles:
        story = by_slug.get(article["slug"])
        if story is None:
            continue
        pub_dt = (article["published_at"]
                  or article["original_published_at"]
                  or article["discovered_at"])
        section = story.get("section") or "world"
        home_entries.append({
            "title": clean_text(article["title"]) or article["slug"],
            "url": _article_page_url(site_url, article["slug"]),
            "published": _fmt_date(pub_dt),
            "published_dt": pub_dt,
            "dek": clean_text(story.get("dek")),
            # Phase 8 (A4.11): same byline + read time as the
            # section cards (see the hub entry above).
            "read_mins": story.get("readMins"),
            "author_name": story.get("author_name"),
            "image": story.get("image"),
            "image_alt": story.get("imageAlt"),
            # Design audit 2026-12-03 (L-19/R-11): measured
            # dimensions + thumb variant, carried through so the
            # feature/card emitters can emit width/height + srcset.
            "image_thumb": story.get("imageThumb"),
            "image_width": story.get("imageWidth"),
            "image_height": story.get("imageHeight"),
            "thumb_width": story.get("thumbWidth"),
            "section": section,
            "section_label": SECTION_INFO.get(
                section, (section, ""))[0],
            "section_url": f"/{section}/",
            "major": story.get("major", True),
            # Design/layout L-13: topic filing rides along so the
            # homepage rule can recognise war stories.
            "topics": list(story.get("topics") or []),
        })
    home_major = ([e for e in home_entries if e.get("major", True)]
                  or home_entries)
    # Design/layout L-13: major news only from Politics, US and
    # War. When no story qualifies (e.g. a fixture build with
    # only World stories) fall back to major-only, so a build
    # never ships an empty homepage.
    home_pool = ([e for e in home_major if _is_homepage_story(e)]
                 or home_major)
    # Design/layout L-07: the homepage paginates like the hubs —
    # 21 stories a page, page 1 at / and page 2+ at /page/<n>/.
    home_pages = [home_pool[i:i + HOMEPAGE_MAX_STORIES]
                  for i in range(0, len(home_pool),
                                 HOMEPAGE_MAX_STORIES)] or [[]]
    home_stories = home_pages[0]
    homepage_total_pages = len(home_pages)
    # Lastmod per homepage pagination page (page 2+ only — page 1
    # joins the sitemap with the homepage URL below): newest story
    # ON THAT PAGE.
    homepage_page_lastmods: dict[str, object] = {}
    # Fix #64: WebSite JSON-LD on the pre-rendered homepage,
    # injected into the rendered page's <head> here (and in
    # build_homepage_only, the deploy's last writer of
    # index.html — the renderer itself belongs to another worker).
    for home_page_no, home_chunk in enumerate(home_pages, start=1):
        if home_page_no == 1:
            home_path = out_dir / "index.html"
        else:
            home_path = (out_dir / "page" / str(home_page_no)
                         / "index.html")
            if home_chunk:
                homepage_page_lastmods[
                    f"{site_url}/page/{home_page_no}/"] = \
                    home_chunk[0]["published_dt"]
        _write(home_path,
               _inject_json_ld(
                   _render_homepage(stories=home_chunk, site_url=site_url,
                                    brand=brand,
                                    spa_tags=_spa_tags(vite_dist)
                                    if home_page_no == 1 else "",
                                    page=home_page_no,
                                    total_pages=homepage_total_pages),
                   _website_json_ld(
                       site_url=site_url, brand=brand,
                       description=_HOMEPAGE_DESCRIPTION.format(
                           brand=brand))))

    # sitemap.xml — homepage + articles + the real section/topic
    # pages (Phase 30, E6). Article URLs are the full static pages
    # above (real URLs that resolve); SPA fragment routes
    # (/#story-<slug>) are not sitemap entries — fragments are not
    # separate URLs for crawlers. Category URLs are gone: the
    # sections live inside the SPA.
    # W1 (Phase 30): <lastmod> is a FULL ISO datetime, never
    # date-only — the site publishes a new story every few minutes
    # and Google could not tell which entries were newest. The
    # homepage lastmod is the newest go-live time across articles
    # (the homepage changes whenever a story publishes); a section
    # / topic lastmod is its newest story's go-live time.
    homepage_lastmod = None
    for article in articles:
        dt = (article["published_at"]
              or article["original_published_at"]
              or article["discovered_at"])
        if dt is not None and (homepage_lastmod is None
                               or dt > homepage_lastmod):
            homepage_lastmod = dt
    sitemap_urls: list[tuple[str, str | None]] = [
        (site_url + "/", _iso_dt(homepage_lastmod))]
    for article in articles:
        lastmod = _iso_dt(article["published_at"]
                          or article["original_published_at"]
                          or article["discovered_at"])
        sitemap_urls.append((_article_page_url(site_url, article["slug"]),
                             lastmod))
    # A section / topic page joins the sitemap only once it has a
    # story to list — an empty page is a real page (direct loads
    # work, same honest empty state as the SPA) but there is
    # nothing for Google to index on it yet; the next build adds
    # it automatically once its first story publishes.
    for sid in SECTION_ORDER:
        group = section_groups[sid]
        if not group:
            continue
        sitemap_urls.append(
            (f"{site_url}/{sid}/", _iso_dt(group[0]["published_dt"])))
    for slug in TOPIC_PAGES:
        group = topic_groups[slug]
        if not group:
            continue
        sitemap_urls.append(
            (f"{site_url}/topic/{slug}/",
             _iso_dt(group[0]["published_dt"])))
    # Hub pagination pages (GRAPE #5): every paginated hub page is
    # a real indexable page, listed with the newest story ON THAT
    # PAGE as lastmod (recorded when the pages were written above).
    for url in sorted(hub_page_lastmods):
        sitemap_urls.append((url, _iso_dt(hub_page_lastmods[url])))
    # Homepage pagination pages (design/layout L-07): same
    # treatment — every /page/<n>/ is a real indexable page.
    for url in sorted(homepage_page_lastmods):
        sitemap_urls.append((url, _iso_dt(homepage_page_lastmods[url])))
    # The trust pages (Fix #60) are real indexable pages too.
    for page_slug, *_rest in _STATIC_PAGES:
        sitemap_urls.append((f"{site_url}/{page_slug}/", None))
    sitemap = ("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
               "<urlset xmlns=\"http://www.sitemaps.org/schemas/sitemap/0.9\">\n")
    for url, lastmod in sitemap_urls:
        sitemap += f"  <url><loc>{esc(url)}</loc>"
        if lastmod:
            sitemap += f"<lastmod>{esc(lastmod)}</lastmod>"
        sitemap += "</url>\n"
    sitemap += "</urlset>\n"
    _write(out_dir / "sitemap.xml", sitemap)

    # news-sitemap.xml — Google News sitemap (Phase 29, 2026-12-02):
    # the old /news-sitemap.xml was listed in Search Console but the
    # file was never generated (404, "Couldn't fetch"). Every entry
    # is a full live article — the gate above already excluded short
    # / imageless ones — published in the last 2 days (Google's
    # limit), newest first, capped at 1000 URLs. Commerce / shopping
    # stories are excluded (Google News is news, not deals).
    # <loc> is the static article page; publication_date is a full
    # ISO datetime (never date-only) matching the article page's own
    # datePublished (source date first); title is the article's real
    # title, kept verbatim per owner law.
    news_cutoff = datetime.now(timezone.utc) - timedelta(
        days=NEWS_SITEMAP_MAX_AGE_DAYS)
    news_urls: list[tuple[str, str, str]] = []
    for article in articles:
        pub_dt = (article["original_published_at"]
                  or article["published_at"]
                  or article["discovered_at"])
        if pub_dt is None:
            continue
        pub_aware = (pub_dt if pub_dt.tzinfo is not None
                     else pub_dt.replace(tzinfo=timezone.utc))
        if pub_aware < news_cutoff:
            continue
        if is_commerce(article["title"],
                       url=article["original_url"]
                       or article["published_url"]):
            continue
        title = clean_text(article["title"]) or article["slug"]
        news_urls.append((_article_page_url(site_url, article["slug"]),
                          _iso_dt(pub_dt), title))
        if len(news_urls) >= NEWS_SITEMAP_MAX_URLS:
            break
    news_sitemap = (
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
        "<urlset xmlns=\"http://www.sitemaps.org/schemas/sitemap/0.9\"\n"
        "        xmlns:news=\"http://www.google.com/schemas/sitemap-news/0.9\">\n")
    for url, pub, title in news_urls:
        news_sitemap += (
            "  <url>\n"
            f"    <loc>{esc(url)}</loc>\n"
            "    <news:news>\n"
            "      <news:publication>\n"
            f"        <news:name>{esc(brand)}</news:name>\n"
            "        <news:language>en</news:language>\n"
            "      </news:publication>\n"
            f"      <news:publication_date>{esc(pub)}</news:publication_date>\n"
            f"      <news:title>{esc(title)}</news:title>\n"
            "    </news:news>\n"
            "  </url>\n")
    news_sitemap += "</urlset>\n"
    _write(out_dir / "news-sitemap.xml", news_sitemap)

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

    # llms.txt (Fix #18 GEO-30 / #70 LLM-LOOPHOLE): the site map
    # for language models — sections, topics, trust pages, newest
    # stories. Written on every build so the newest-stories list
    # stays fresh.
    _write(out_dir / "llms.txt",
           _render_llms_txt(site_url=site_url, brand=brand,
                            articles=articles))

    _ai_bots = ("GPTBot", "ChatGPT-User", "OAI-SearchBot", "ClaudeBot",
                "anthropic-ai", "Claude-Web", "PerplexityBot",
                "Perplexity-User", "Google-Extended", "CCBot",
                "Applebot-Extended", "Meta-ExternalAgent",
                "Meta-ExternalFetcher", "Amazonbot", "cohere-ai",
                "Applebot", "DuckAssistBot", "YouBot", "AI2Bot",
                "Diffbot", "Timpibot", "Webzio-Extended")
    _write(out_dir / "robots.txt",
           "User-agent: *\nAllow: /\n\n"
           + "".join(f"User-agent: {b}\nAllow: /\n\n" for b in _ai_bots)
           + f"Sitemap: {site_url}/sitemap.xml\n"
           f"Sitemap: {site_url}/news-sitemap.xml\n"
           f"# llms.txt: {site_url}/llms.txt\n")

    # 404.html — a real "page not found" page in the site's shared
    # chrome (masthead, nav, footer — design audit 2026-12-03,
    # S-02), self-contained (the chrome CSS is inlined, no
    # external stylesheet), written on every build. Cloudflare Pages
    # serves dist/404.html for unknown paths once the dashboard-side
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

    # Categories present in the built site are the computed sections
    # of the newsroom stories (the classifier's sections, not the
    # legacy engine-category column, which the classifier replaced).
    categories = {story["section"] for story in newsroom["stories"]}

    return {"articles": len(articles),
            "pages": pages,
            "section_pages": section_pages,
            "hub_pagination_pages": hub_pagination_pages,
            "static_pages": static_pages,
            "images_rehosted": images_rehosted,
            "homepage_stories": len(home_stories),
            "homepage_pages": homepage_total_pages,
            "categories": sorted(categories, key=slugify),
            "newsroom_stories": len(newsroom["stories"]),
            "sitemap_entries": len(sitemap_urls),
            "news_sitemap_entries": len(news_urls),
            "feed_items": len(feed_items),
            "images_copied": len(copied),
            "gate_excluded": sorted(set(gate_excluded)),
            "admin_pages": (len(admin_stats["pages"])
                            if admin_stats is not None else 0),
            "out_dir": str(out_dir)}


def main(argv: list[str] | None = None) -> int:
    """``python -m backend.app.sitegen.build --db <path> --out <dist/>
    [--site-url ...] [--brand ...] [--images-dir ...]``. Exit 0 on a
    clean build; exit 2 when the build itself fails (a systemic
    newsroom-gate failure that names no single article — see
    :func:`build_site`); prints the build stats as JSON. Articles
    that fail their mode's bar are excluded from the build (logged
    as JSON ERROR lines, listed under ``gate_excluded`` in the
    stats) instead of failing it.

    ``--homepage-only`` regenerates ONLY the homepage pages from the
    already-built ``<out>/data/newsroom.json`` (no database
    access): the deploy workflow runs it after merging the Vite
    build, because that merge overwrites ``index.html`` with the
    JS-only shell. ``--vite-dist`` points at a Vite build dir
    (e.g. ``frontend/dist``) whose bundle tags are carried onto the
    pre-rendered homepage so the SPA still boots."""
    parser = argparse.ArgumentParser(
        description="Generate the USNews7 static site data + article "
                    "pages (Phase 8; React frontend in Phase 15).")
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
    parser.add_argument("--vite-dist", type=Path, default=None,
                        help="Vite build dir (e.g. frontend/dist): its "
                             "bundle tags are carried onto the "
                             "pre-rendered homepage (Phase 40, E3)")
    parser.add_argument("--homepage-only", action="store_true",
                        help="Regenerate ONLY index.html from the "
                             "already-built <out>/data/newsroom.json "
                             "(no database access; Phase 40, E3)")
    args = parser.parse_args(argv)
    settings = load_settings()
    out_dir = args.out or settings.dist_dir
    if args.homepage_only:
        try:
            stats = build_homepage_only(
                out_dir, site_url=args.site_url, brand=args.brand,
                vite_dist=args.vite_dist)
        except FileNotFoundError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        print(json.dumps(stats, indent=2, sort_keys=True))
        return 0
    db_path = args.db or settings.db_path
    try:
        stats = build_site(db_path, out_dir, site_url=args.site_url,
                           brand=args.brand, images_dir=args.images_dir,
                           settings=settings, with_admin=args.with_admin,
                           vite_dist=args.vite_dist)
    except SiteGateError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(stats, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
