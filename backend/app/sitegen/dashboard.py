"""Admin dashboard generator (Phase 10, spec section 21).

Generates a static admin dashboard from the live database into
``dist/admin/`` — the same stdlib-only template approach as the
Phase 8 site generator (plain Python string templates, no Jinja2,
every value HTML-escaped). There is no live server, so the
dashboard is generated, not interactive.

Pages:

* ``admin/index.html`` — overview figures + source manager table.
* ``admin/articles.html`` — article manager, grouped by status.
* ``admin/article/<public_id>.html`` — one inspect page per
  article (extracted text, image metadata, permission records,
  job attempts, version history). The key is ``public_id`` when
  present, else the integer id.
* ``admin/monitoring.html`` — every collection execution
  (``source_checks`` rows + ``system_logs`` cycle summaries),
  feed-request outcomes, new articles, job counts, durations.

EVERY figure comes from real database records, computed here from
the database at generation time — never hardcoded, never invented.
Empty states are honest ("No articles published yet.", "No failed
jobs.", ...) and a database with no rows at all still builds
without crashing.

Action buttons — honest design (see PHASE10-REPORT.md): there is
no live server, so no button can execute an action from the
browser. Every action is a link to the REAL GitHub Actions
``manual.yml`` workflow dispatch page, authenticated by GitHub
(owner-only), labelled exactly as what it does, e.g. "Retry failed
jobs — opens Actions dispatch". Buttons that would do nothing are
NOT rendered. No fake controls anywhere.

CLI::

    python -m backend.app.sitegen.dashboard --db <path> --out <dist/>

The site generator also regenerates the dashboard when called
with ``--with-admin`` (``python -m backend.app.sitegen.build
--db <path> --out <dist/> --with-admin``).
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.app.config import PROJECT_ROOT, Settings, load_settings
from backend.app.database import get_engine, get_session
from backend.app.migrate import migrate as run_migrations
from backend.app.models import (
    Article,
    ArticleImage,
    ArticleMetadata,
    ArticleVersion,
    Image,
    ProcessingAttempt,
    ProcessingJob,
    PublicationLog,
    Source,
    SourceCheck,
    SourcePermission,
    SystemLog,
)
from backend.app.services.permission_manager import mode_for
from backend.app.services.monitoring import health_check
from backend.app.sitegen.build import (
    _fmt_date,
    _iso_dt,
    clean_text,
    esc,
)

#: The real GitHub Actions manual-operations workflow dispatch page.
#: Every dashboard action links here — GitHub authenticates the
#: owner; there is no public admin endpoint and no live server.
MANUAL_DISPATCH_URL = (
    "https://github.com/lawmint2018-commits/autonomous-news-engine"
    "/actions/workflows/manual.yml"
)

#: Collection cadence (minutes) — the next scheduled collection is
#: the next cadence boundary after "now".
COLLECTION_INTERVAL_MINUTES = 15

#: Row caps for the monitoring tables (the aggregates always cover
#: every row; only the rendered row lists are capped, and the cap is
#: stated on the page).
MONITORING_CHECK_ROWS = 500
MONITORING_LOG_ROWS = 100

ADMIN_CSS = """
/* Base light theme (was /styles.css; the public site no longer
   ships a stylesheet, so the admin pages carry their own copy —
   self-contained, no external dependency). */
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
main { max-width: 760px; margin: 0 auto; padding: 20px; }
footer.site { border-top: 1px solid var(--line); color: var(--muted);
  font-family: Arial, Helvetica, sans-serif; font-size: 13px;
  padding: 16px 20px; text-align: center; }
h1 { font-size: 32px; line-height: 1.25; margin: 0 0 8px; }
h2 { font-size: 22px; margin: 28px 0 10px; }
.admin-nav { font-family: Arial, Helvetica, sans-serif; font-size: 14px;
  margin-top: 6px; }
.admin-nav a { margin-right: 14px; }
table.admin { border-collapse: collapse; width: 100%;
  font-family: Arial, Helvetica, sans-serif; font-size: 13px;
  margin: 12px 0 24px; }
table.admin th, table.admin td { border: 1px solid var(--line);
  padding: 6px 8px; text-align: left; vertical-align: top; }
table.admin th { background: var(--soft); }
table.admin tr:nth-child(even) td { background: #fcfaf8; }
.stat-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px;
  font-family: Arial, Helvetica, sans-serif; font-size: 14px;
  margin: 12px 0 24px; }
.stat-grid div { background: var(--soft); border: 1px solid var(--line);
  padding: 10px 12px; }
.stat-grid strong { display: block; font-size: 24px; }
.stat-grid span { color: var(--muted); font-size: 13px; }
.action { display: inline-block; background: var(--accent); color: #fff;
  font-family: Arial, Helvetica, sans-serif; font-size: 13px;
  padding: 8px 12px; margin: 4px 8px 4px 0; border-radius: 3px; }
.action:hover { color: #fff; }
.action-note { font-family: Arial, Helvetica, sans-serif; font-size: 13px;
  color: var(--muted); }
h2 { font-size: 22px; margin: 28px 0 10px; }
h3 { font-size: 18px; margin: 22px 0 8px; }
pre.detail { background: var(--soft); border: 1px solid var(--line);
  padding: 12px; overflow-x: auto; font-size: 13px; white-space: pre-wrap;
  word-break: break-word; }
main.admin-main { max-width: 980px; }
"""


def _page(title: str, body: str, *, brand: str, site_url: str) -> str:
    """Admin page shell (same light theme as the public site).
    Self-contained: the theme is inlined in ADMIN_CSS, no external
    stylesheet."""
    return ("<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
            f"<title>{esc(title)}</title>\n"
            f"<style>{ADMIN_CSS}</style>\n</head>\n<body>\n"
            f"<header class=\"site\"><div class=\"brand\">"
            f"<a href=\"/\">{esc(brand)}</a></div>\n"
            "<nav class=\"admin-nav\"><a href=\"/admin/\">Dashboard</a>"
            "<a href=\"/admin/articles.html\">Articles</a>"
            "<a href=\"/admin/monitoring.html\">Monitoring</a>"
            "<a href=\"/\">Public site</a></nav></header>\n"
            f"<main class=\"admin-main\">\n{body}\n</main>\n"
            f"<footer class=\"site\">{esc(brand)} admin — generated "
            f"from the database. Actions run via GitHub Actions "
            f"workflow dispatch (owner-only).</footer>\n</body>\n</html>\n")


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _dt(value: datetime | None) -> str:
    """Display form of a stored datetime, or an honest dash."""
    if value is None:
        return "—"
    return value.strftime("%Y-%m-%d %H:%M UTC")


def _next_collection(now: datetime | None = None) -> datetime:
    """Next 15-minute cadence boundary after ``now`` (UTC)."""
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    step = timedelta(minutes=COLLECTION_INTERVAL_MINUTES)
    boundary = now.replace(second=0, microsecond=0)
    boundary += timedelta(minutes=(-boundary.minute % COLLECTION_INTERVAL_MINUTES))
    if boundary <= now:
        boundary += step
    return boundary


def _today_utc(now: datetime | None = None) -> datetime:
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    return datetime.combine(now.date(), time.min)


def _article_key(article: Article) -> str:
    return article.public_id or str(article.id)


def _article_page_url(article: Article) -> str | None:
    if article.processing_status != "published":
        return None
    return article.published_url or f"/article/{article.slug}/"


def _image_state(session: Session, article_id: int) -> str:
    """Hero-image state for one article: stored / measured only /
    none — from real ``article_images`` + ``images`` rows."""
    links = (session.query(ArticleImage)
             .filter(ArticleImage.article_id == article_id).all())
    if not links:
        return "no image"
    for link in links:
        image = session.get(Image, link.image_id)
        if image is not None and image.local_path:
            return "stored"
    return "measured only"


# ---------------------------------------------------------------------------
# Statistics — every figure computed from the database
# ---------------------------------------------------------------------------

def collect_stats(session: Session, db_path: Path,
                  now: datetime | None = None) -> dict:
    """All dashboard figures, computed from real DB records.

    ``now`` (naive UTC) is injectable for tests; defaults to the
    current time. Returns a plain dict — the tests recompute the
    same counts with independent queries and compare.
    """
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    today = _today_utc(now)

    sources = session.query(Source).order_by(Source.id).all()
    total_sources = len(sources)
    active_sources = sum(1 for s in sources if s.is_active)
    healthy = failed = never_checked = 0
    for source in sources:
        last = (session.query(SourceCheck)
                .filter(SourceCheck.source_id == source.id)
                .order_by(SourceCheck.checked_at.desc()).first())
        if last is None:
            never_checked += 1
        elif last.status == "ok":
            healthy += 1
        elif last.status in ("error", "timeout", "blocked"):
            failed += 1
        # "empty" counts as neither healthy nor failed: the feed
        # answered but carried no items.

    articles = session.query(Article).all()
    by_status: dict[str, int] = {}
    for article in articles:
        by_status[article.processing_status] = \
            by_status.get(article.processing_status, 0) + 1
    discovered_today = sum(
        1 for a in articles
        if a.discovered_at is not None and a.discovered_at >= today)
    published_today = sum(
        1 for a in articles
        if a.processing_status == "published"
        and a.published_at is not None and a.published_at >= today)
    awaiting_processing = sum(
        by_status.get(s, 0) for s in
        ("discovered", "queued", "extracting", "image_pending"))
    awaiting_publish = sum(
        by_status.get(s, 0) for s in ("extracted", "ready"))
    published_total = by_status.get("published", 0)

    jobs = session.query(ProcessingJob).all()
    jobs_by_status: dict[str, int] = {}
    for job in jobs:
        jobs_by_status[job.status] = jobs_by_status.get(job.status, 0) + 1
    failed_jobs = jobs_by_status.get("failed", 0)

    checks = session.query(SourceCheck).all()
    checks_by_status: dict[str, int] = {}
    items_found = new_items = total_duration_ms = 0
    for check in checks:
        checks_by_status[check.status] = \
            checks_by_status.get(check.status, 0) + 1
        items_found += check.items_found or 0
        new_items += check.new_items or 0
        total_duration_ms += check.duration_ms or 0

    images_total = session.query(Image).count()
    images_stored = session.query(Image).filter(
        Image.local_path.is_not(None)).count()

    last_success = session.query(func.max(Source.last_success_at)).scalar()
    last_check = session.query(func.max(Source.last_checked_at)).scalar()

    deploy_path = Path(db_path).parent / "last_deploy.json"
    deploy_status: dict | None = None
    if deploy_path.is_file():
        try:
            deploy_status = json.loads(
                deploy_path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            deploy_status = {"error": "unreadable last_deploy.json"}

    return {
        "generated_at": now,
        "sources": {
            "total": total_sources,
            "active": active_sources,
            "inactive": total_sources - active_sources,
            "healthy": healthy,
            "failed": failed,
            "never_checked": never_checked,
        },
        "articles": {
            "total": len(articles),
            "by_status": dict(sorted(by_status.items())),
            "discovered_today": discovered_today,
            "published_today": published_today,
            "published_total": published_total,
            "awaiting_processing": awaiting_processing,
            "awaiting_publish": awaiting_publish,
        },
        "jobs": {
            "total": len(jobs),
            "by_status": dict(sorted(jobs_by_status.items())),
            "failed": failed_jobs,
        },
        "checks": {
            "total": len(checks),
            "by_status": dict(sorted(checks_by_status.items())),
            "items_found": items_found,
            "new_items": new_items,
            "total_duration_ms": total_duration_ms,
        },
        "images": {"total": images_total, "stored": images_stored},
        "last_collection_time": last_success,
        "last_check_time": last_check,
        "next_collection_time": _next_collection(now),
        "deploy": deploy_status,
    }


def _action_link(label: str, operation: str, hint: str) -> str:
    """One honest action link: it opens the real Actions dispatch
    page; the label says what it does and that dispatch is where it
    runs. ``hint`` names the dispatch inputs the owner picks there
    (operations needing an id cannot be prefilled from a static
    page, and the link does not pretend otherwise)."""
    return (f"<a class=\"action\" href=\"{esc(MANUAL_DISPATCH_URL)}\">"
            f"{esc(label)} — opens Actions dispatch</a>"
            f"<span class=\"action-note\">Dispatch: choose "
            f"<code>{esc(operation)}</code>{esc(hint)}</span><br>")


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def _render_health(health: dict | None) -> str:
    """System-health section (Phase 11): the overall status from
    :func:`monitoring.health_check` plus the per-section figures.
    The rules are stated on the page, not hidden: failed = DB
    unreadable, stuck jobs, or no successful collection in 24 h;
    degraded = a source failed, failed jobs exist, or disk free
    below 500 MB; disabled = the scheduler has never run."""
    if health is None:
        return ("<h2>System health</h2>\n"
                "<p>Health not computed for this build.</p>\n")
    checks = health.get("checks", {})
    db = checks.get("database", {})
    sched = checks.get("scheduler", {})
    queue = checks.get("queue", {})
    srcs = checks.get("sources", {})
    imgs = checks.get("images", {})
    pub = checks.get("publishing", {})
    disk = checks.get("disk", {})
    return (
        "<h2>System health</h2>\n"
        f"<p>Overall status: <strong>{esc(str(health.get('status')))}</strong> "
        f"(checked {esc(str(health.get('checked_at')))})</p>\n"
        f"<p>Database: {'ok' if db.get('ok') else 'NOT OK'} "
        f"({esc(str(db.get('tables')))} tables, "
        f"{esc(str(db.get('size_bytes')))} bytes, integrity "
        f"{esc(str(db.get('integrity')))})<br>"
        f"Scheduler: last cycle "
        f"{esc(str(sched.get('last_cycle_at') or 'never'))} "
        f"(age {esc(str(sched.get('age_min')))} min)<br>"
        f"Queue: {esc(str(queue.get('pending')))} pending, "
        f"{esc(str(queue.get('processing')))} processing, "
        f"{esc(str(queue.get('failed')))} failed, "
        f"{esc(str(queue.get('stuck')))} stuck<br>"
        f"Sources: {esc(str(srcs.get('total')))} total, "
        f"{esc(str(srcs.get('healthy')))} healthy, "
        f"{esc(str(srcs.get('failed')))} failed, "
        f"{esc(str(srcs.get('never_checked')))} never checked<br>"
        f"Images: {esc(str(imgs.get('count')))} rows, "
        f"{esc(str(imgs.get('dir_size_mb')))} MB on disk<br>"
        f"Publishing: {esc(str(pub.get('published_total')))} published, "
        f"last deploy {esc(str(pub.get('last_deploy_at') or 'never'))}<br>"
        f"Disk free: {esc(str(disk.get('free_mb')))} MB</p>\n"
        "<p class=\"action-note\">Rules: failed = database unreadable, "
        "stuck jobs, or no successful collection in 24 hours; "
        "degraded = a source failed, failed jobs exist, or disk free "
        "below 500 MB; disabled = the scheduler has never run; "
        "otherwise healthy. A valid empty feed response is not a "
        "failure.</p>\n")


def _render_overview(stats: dict, brand: str) -> str:
    s = stats["sources"]
    a = stats["articles"]
    j = stats["jobs"]
    c = stats["checks"]
    im = stats["images"]
    deploy = stats["deploy"]
    if deploy is None:
        deploy_text = "Never deployed — no deployment record yet."
    elif deploy.get("error"):
        deploy_text = "Deployment record unreadable."
    else:
        deploy_text = (f"Last deploy {esc(str(deploy.get('deployed_at', 'unknown')))} — "
                       f"{esc(str(deploy.get('url', '')))}"
                       f"{' (id ' + esc(str(deploy.get('id'))) + ')' if deploy.get('id') else ''}")
    cards = [
        (str(s["total"]), "sources total"),
        (str(s["active"]), "sources active"),
        (str(s["inactive"]), "sources inactive"),
        (str(s["healthy"]), "sources healthy (last check ok)"),
        (str(s["failed"]), "sources failed (last check error/timeout/blocked)"),
        (str(s["never_checked"]), "sources never checked"),
        (str(a["discovered_today"]), "articles discovered today (UTC)"),
        (str(a["published_today"]), "articles published today (UTC)"),
        (str(a["published_total"]), "articles published (total)"),
        (str(a["awaiting_processing"]), "articles awaiting processing"),
        (str(a["awaiting_publish"]), "articles extracted, awaiting publish"),
        (str(j["failed"]), "failed jobs"),
        (str(im["stored"]), "images stored (local files)"),
        (str(im["total"]), "images measured (total rows)"),
    ]
    grid = "".join(
        f"<div><strong>{esc(v)}</strong><span>{esc(label)}</span></div>"
        for v, label in cards)
    if c["total"]:
        feed_line = (
            f"Feed requests: <strong>{c['total']}</strong> total — "
            + ", ".join(f"{esc(k)}: {v}"
                        for k, v in sorted(c["by_status"].items()))
            + f"<br>Items found: <strong>{c['items_found']}</strong> · "
            f"new articles: <strong>{c['new_items']}</strong></p>\n")
    else:
        feed_line = ("Feed requests: <strong>0</strong> total. "
                     "No feed requests recorded yet.</p>\n")
    return (
        "<h1>Admin dashboard</h1>\n"
        f"<p class=\"meta\">Generated {esc(_iso_dt(stats['generated_at']))} "
        "from the live database. Every figure below is computed from "
        "real records — nothing is hardcoded.</p>\n"
        f"<div class=\"stat-grid\">{grid}</div>\n"
        + _render_health(stats.get("health"))
        + "<h2>Collection</h2>\n"
        f"<p>Last collection time: <strong>{esc(_dt(stats['last_collection_time']))}</strong><br>"
        f"Last source check: <strong>{esc(_dt(stats['last_check_time']))}</strong><br>"
        f"Next scheduled collection: <strong>{esc(_dt(stats['next_collection_time']))}</strong> "
        "(15-minute cadence)<br>"
        + feed_line
        + f"<p>Latest deployment status: <strong>{deploy_text}</strong></p>\n"
        "<h2>Actions</h2>\n"
        "<p>There is no live server, so no action runs from this page. "
        "Each link below opens the real GitHub Actions manual-operations "
        "dispatch page (owner-only, authenticated by GitHub). Choose the "
        "named operation there and run it.</p>\n"
        + _action_link("Fetch now", "fetch_now", "")
        + _action_link("Retry failed jobs", "retry_failed_jobs", "")
        + _action_link("Publish ready articles", "requeue_review", "")
        + _action_link("Rebuild site", "rebuild_site", "")
    )


def _render_sources(session: Session) -> str:
    sources = session.query(Source).order_by(Source.id).all()
    if not sources:
        return ("<h2>Sources</h2>\n<p>No sources registered yet.</p>\n")
    rows = []
    for source in sources:
        last = (session.query(SourceCheck)
                .filter(SourceCheck.source_id == source.id)
                .order_by(SourceCheck.checked_at.desc()).first())
        error_count = (session.query(SourceCheck)
                       .filter(SourceCheck.source_id == source.id,
                               SourceCheck.status.in_(
                                   ("error", "timeout", "blocked")))
                       .count())
        mode = mode_for(source, session)
        if last is None:
            health = "never checked"
        elif last.status == "ok":
            health = "healthy"
        elif last.status in ("error", "timeout", "blocked"):
            health = "failed"
        else:
            health = f"last check: {last.status}"
        rows.append(
            "<tr>"
            f"<td>{esc(source.name)}<br><span class=\"meta\">{esc(source.slug)}</span></td>"
            f"<td>{esc('active' if source.is_active else 'inactive')}</td>"
            f"<td>{esc(health)}</td>"
            f"<td>{esc(_dt(source.last_checked_at))}</td>"
            f"<td>{esc(_dt(source.last_success_at))}</td>"
            f"<td>{esc(source.last_error or '—')}"
            f"<br><span class=\"meta\">recent errors: {error_count}</span></td>"
            f"<td>{esc(str(source.collection_interval_minutes))} min</td>"
            f"<td>Mode {esc(mode)}</td>"
            "<td>"
            f"<a href=\"{esc(MANUAL_DISPATCH_URL)}\">Toggle source — opens Actions dispatch</a><br>"
            f"<span class=\"action-note\">choose <code>toggle_source</code>, "
            f"<code>source_id</code> {source.id}</span><br>"
            f"<a href=\"{esc(MANUAL_DISPATCH_URL)}\">Test feed — opens Actions dispatch</a><br>"
            f"<span class=\"action-note\">choose <code>test_feed</code>, "
            f"<code>source_id</code> {source.id}</span>"
            "</td></tr>")
    return (
        "<h2>Sources</h2>\n"
        f"<p>{len(sources)} source(s). Health is the most recent check: "
        "ok = healthy, error/timeout/blocked = failed.</p>\n"
        "<table class=\"admin\"><tr><th>Source</th><th>Status</th>"
        "<th>Health</th><th>Last check</th><th>Last success</th>"
        "<th>Recent errors</th><th>Interval</th><th>Permission mode</th>"
        "<th>Actions</th></tr>\n" + "\n".join(rows) + "\n</table>\n")


def _article_row(session: Session, article: Article) -> str:
    url = _article_page_url(article)
    link = (f"<a href=\"{esc(url)}\">view article</a>"
            if url else "—")
    return (
        "<tr>"
        f"<td><a href=\"/admin/article/{esc(_article_key(article))}.html\">"
        f"{esc(clean_text(article.title) or '(no title)')}</a></td>"
        f"<td>{esc(article.source.name if article.source else '—')}</td>"
        f"<td>Mode {esc(article.content_mode)}</td>"
        f"<td>{article.word_count}</td>"
        f"<td>{esc(_image_state(session, article.id))}</td>"
        f"<td>{esc(_dt(article.discovered_at))}</td>"
        f"<td>{link}</td></tr>")


def _render_articles(session: Session) -> str:
    statuses = ("discovered", "queued", "extracting", "extracted",
                "image_pending", "ready", "published", "failed",
                "rejected", "duplicate", "updated", "flagged")
    # "updated" and "flagged" are review states with no dedicated
    # status value in this schema; they are shown as empty sections
    # with an honest note rather than omitted or faked.
    parts = ["<h1>Article manager</h1>\n"
             "<p>Articles grouped by status. Click a title to inspect "
             "an article: extracted text, image metadata, permission "
             "records, job attempts and version history.</p>\n"]
    for status in statuses:
        if status in ("updated", "flagged"):
            parts.append(
                f"<h2>{esc(status.title())}</h2>\n"
                "<p>No articles in this state. (This schema has no "
                f"dedicated <code>{esc(status)}</code> status value — "
                "articles are listed under their real status above; "
                "flagged articles would appear here once a flagging "
                "step exists.)</p>\n")
            continue
        rows = (session.query(Article)
                .filter(Article.processing_status == status)
                .order_by(Article.discovered_at.desc(), Article.id.desc())
                .all())
        parts.append(f"<h2>{esc(status.title())} ({len(rows)})</h2>\n")
        if not rows:
            parts.append(f"<p>No {esc(status)} articles.</p>\n")
            continue
        parts.append(
            "<table class=\"admin\"><tr><th>Title</th><th>Source</th>"
            "<th>Mode</th><th>Words</th><th>Image</th><th>Discovered</th>"
            "<th>Published page</th></tr>\n"
            + "\n".join(_article_row(session, a) for a in rows)
            + "\n</table>\n")
    return "".join(parts)


def _render_article_detail(session: Session, article: Article) -> str:
    source = session.get(Source, article.source_id)
    metadata = (session.query(ArticleMetadata)
                .filter(ArticleMetadata.article_id == article.id).first())
    links = (session.query(ArticleImage)
             .filter(ArticleImage.article_id == article.id).all())
    image_rows = []
    for link in links:
        image = session.get(Image, link.image_id)
        if image is None:
            continue
        image_rows.append(
            f"<tr><td>{esc(image.url)}</td><td>{esc(link.role)}</td>"
            f"<td>{image.width or '—'} × {image.height or '—'}</td>"
            f"<td>{esc(image.permission_status)}</td>"
            f"<td>{esc(image.local_path or 'not stored')}</td></tr>")
    permissions = (session.query(SourcePermission)
                   .filter(SourcePermission.source_id == article.source_id)
                   .order_by(SourcePermission.permission_kind).all())
    perm_rows = "".join(
        f"<tr><td>{esc(p.permission_kind)}</td>"
        f"<td>{'allowed' if p.allowed else 'not allowed'}</td>"
        f"<td>{esc(p.basis or '—')}</td>"
        f"<td>{esc(p.notes or '—')}</td>"
        f"<td>{esc(_dt(p.checked_at))}</td></tr>"
        for p in permissions)
    jobs = (session.query(ProcessingJob).all())
    job_rows = []
    for job in jobs:
        payload = job.payload or {}
        if payload.get("article_id") != article.id:
            continue
        attempts = (session.query(ProcessingAttempt)
                    .filter(ProcessingAttempt.job_id == job.id)
                    .order_by(ProcessingAttempt.attempt_number).all())
        attempt_text = "; ".join(
            f"#{a.attempt_number} {a.status}"
            + (f" ({esc(a.error)})" if a.error else "")
            for a in attempts) or "no attempts recorded"
        job_rows.append(
            f"<tr><td>{job.id}</td><td>{esc(job.job_type)}</td>"
            f"<td>{esc(job.status)}</td><td>{job.attempts}/{job.max_attempts}</td>"
            f"<td>{esc(job.last_error or '—')}</td>"
            f"<td>{esc(attempt_text)}</td></tr>")
    versions = (session.query(ArticleVersion)
                .filter(ArticleVersion.article_id == article.id)
                .order_by(ArticleVersion.version_number).all())
    version_rows = "".join(
        f"<tr><td>{v.version_number}</td><td>{v.word_count}</td>"
        f"<td>{esc(v.extractor or '—')}</td>"
        f"<td>{esc(_dt(v.created_at))}</td></tr>"
        for v in versions)
    logs = (session.query(PublicationLog)
            .filter(PublicationLog.article_id == article.id)
            .order_by(PublicationLog.created_at.desc()).all())
    log_rows = "".join(
        f"<tr><td>{esc(log.action)}</td>"
        f"<td>{esc(log.destination or '—')}</td>"
        f"<td>{esc(log.detail or '—')}</td>"
        f"<td>{esc(_dt(log.created_at))}</td></tr>"
        for log in logs)
    body = article.body_text or ""
    summary_text = ""
    if metadata is not None and metadata.extra:
        summary_text = metadata.extra.get("independent_summary") or ""
    content = (
        f"<h1>{esc(clean_text(article.title) or '(no title)')}</h1>\n"
        f"<p class=\"meta\">Article {article.id} · "
        f"public id {esc(_article_key(article))} · "
        f"status {esc(article.processing_status)} · "
        f"Mode {esc(article.content_mode)} · "
        f"source {esc(source.name if source else '—')}</p>\n"
        "<p><a href=\"/admin/articles.html\">← Back to article manager</a></p>\n"
        f"<p>Original URL: <a href=\"{esc(article.original_url or article.canonical_url)}\">"
        f"{esc(article.original_url or article.canonical_url)}</a><br>"
        f"Canonical URL: {esc(article.canonical_url)}<br>"
        f"Discovered: {esc(_dt(article.discovered_at))} · "
        f"Published: {esc(_dt(article.published_at))} · "
        f"Words (stored): {article.word_count}</p>\n"
        "<h2>Actions</h2>\n"
        + (_action_link("Unpublish article", "unpublish_article",
                        f", <code>article_id</code> {article.id}")
           if article.processing_status == "published" else
           "<p class=\"action-note\">Unpublish is available only for "
           "published articles.</p>\n")
        + "<h2>Extracted text</h2>\n"
        + (f"<pre class=\"detail\">{esc(body)}</pre>\n" if body
           else "<p>No body text stored (Mode B/C articles store no "
                "full body).</p>\n")
        + ("<h2>Independent summary (Mode C)</h2>\n"
           f"<pre class=\"detail\">{esc(summary_text)}</pre>\n"
           if summary_text else "")
        + "<h2>Excerpt / feed description</h2>\n"
        + (f"<pre class=\"detail\">{esc(article.summary or '')}</pre>\n"
           if article.summary else "<p>No excerpt stored.</p>\n")
        + "<h2>Images</h2>\n"
        + ("<table class=\"admin\"><tr><th>URL</th><th>Role</th>"
           "<th>Measured size</th><th>Permission</th><th>Local file</th></tr>\n"
           + "\n".join(image_rows) + "\n</table>\n" if image_rows
           else "<p>No images linked to this article.</p>\n")
        + "<h2>Permission records (source)</h2>\n"
        + ("<table class=\"admin\"><tr><th>Kind</th><th>Allowed</th>"
           "<th>Basis</th><th>Notes</th><th>Checked</th></tr>\n"
           + perm_rows + "\n</table>\n" if perm_rows
           else "<p>No permission records for this source.</p>\n")
        + "<h2>Job attempts</h2>\n"
        + ("<table class=\"admin\"><tr><th>Job</th><th>Type</th>"
           "<th>Status</th><th>Attempts</th><th>Last error</th>"
           "<th>Attempt history</th></tr>\n"
           + "\n".join(job_rows) + "\n</table>\n" if job_rows
           else "<p>No jobs reference this article.</p>\n")
        + "<h2>Version history</h2>\n"
        + ("<table class=\"admin\"><tr><th>Version</th><th>Words</th>"
           "<th>Extractor</th><th>Created</th></tr>\n"
           + version_rows + "\n</table>\n" if version_rows
           else "<p>No versions stored for this article.</p>\n")
        + "<h2>Publication log</h2>\n"
        + ("<table class=\"admin\"><tr><th>Action</th><th>Destination</th>"
           "<th>Detail</th><th>When</th></tr>\n"
           + log_rows + "\n</table>\n" if log_rows
           else "<p>No publication events for this article.</p>\n")
    )
    return content


def _render_monitoring(session: Session, stats: dict) -> str:
    c = stats["checks"]
    j = stats["jobs"]
    checks = (session.query(SourceCheck)
              .order_by(SourceCheck.checked_at.desc())
              .limit(MONITORING_CHECK_ROWS).all())
    check_rows = "".join(
        "<tr>"
        f"<td>{esc(_dt(ch.checked_at))}</td>"
        f"<td>{esc(ch.source.name if ch.source else '—')}</td>"
        f"<td>{esc(ch.status)}</td>"
        f"<td>{ch.http_status if ch.http_status is not None else '—'}</td>"
        f"<td>{ch.items_found}</td><td>{ch.new_items}</td>"
        f"<td>{ch.duration_ms if ch.duration_ms is not None else '—'}</td>"
        f"<td>{esc(ch.error or '—')}</td></tr>"
        for ch in checks)
    logs = (session.query(SystemLog)
            .order_by(SystemLog.created_at.desc())
            .limit(MONITORING_LOG_ROWS).all())
    log_rows = "".join(
        "<tr>"
        f"<td>{esc(_dt(log.created_at))}</td>"
        f"<td>{esc(log.level)}</td>"
        f"<td>{esc(log.component)}</td>"
        f"<td>{esc(log.message)}</td></tr>"
        for log in logs)
    avg_ms = (c["total_duration_ms"] // c["total"]
              if c["total"] else 0)
    if c["total"]:
        totals_line = (
            f"<p>Feed requests: <strong>{c['total']}</strong> — "
            + ", ".join(f"{esc(k)}: {v}"
                        for k, v in sorted(c["by_status"].items()))
            + f"<br>Items found: <strong>{c['items_found']}</strong> · "
            f"new articles: <strong>{c['new_items']}</strong><br>"
            f"Total fetch time: <strong>{c['total_duration_ms']} ms</strong> "
            f"(average {avg_ms} ms per check)</p>\n")
    else:
        totals_line = ("<p>Feed requests: <strong>0</strong> — "
                       "no feed requests recorded yet.</p>\n")
    if j["total"]:
        jobs_line = (
            f"<p>Jobs total: <strong>{j['total']}</strong> — "
            + ", ".join(f"{esc(k)}: {v}"
                        for k, v in sorted(j["by_status"].items()))
            + "</p>\n")
    else:
        jobs_line = ("<p>Jobs total: <strong>0</strong> — "
                     "no jobs recorded yet.</p>\n")
    return (
        "<h1>Monitoring</h1>\n"
        "<p>Every collection execution recorded in the database: one "
        "<code>source_checks</code> row per feed fetch, plus the "
        "system-log entries the collection cycles wrote.</p>\n"
        "<h2>Totals</h2>\n"
        + totals_line
        + "<h2>Jobs</h2>\n"
        + jobs_line
        + "<h2>Collection executions (newest first)</h2>\n"
        + (f"<p>Showing the {len(checks)} most recent of {c['total']} "
           "check rows.</p>\n" if c["total"] > len(checks) else "")
        + ("<table class=\"admin\"><tr><th>Checked at</th><th>Source</th>"
           "<th>Status</th><th>HTTP</th><th>Items found</th><th>New</th>"
           "<th>Duration (ms)</th><th>Error</th></tr>\n"
           + check_rows + "\n</table>\n" if check_rows
           else "<p>No collection executions recorded yet.</p>\n")
        + "<h2>System log (newest first)</h2>\n"
        + ("<table class=\"admin\"><tr><th>When</th><th>Level</th>"
           "<th>Component</th><th>Message</th></tr>\n"
           + log_rows + "\n</table>\n" if log_rows
           else "<p>No system-log entries recorded yet.</p>\n")
    )


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------

def build_admin(db_path: str | Path, out_dir: str | Path,
                site_url: str = "https://usnews7.com",
                brand: str = "USNews7",
                settings: Settings | None = None,
                now: datetime | None = None) -> dict:
    """Generate the admin dashboard from ``db_path`` into
    ``out_dir/admin/``. Returns a stats dict (the same figures the
    pages show, plus the page list). The database is migrated first
    (idempotent); nothing is ever written to the database."""
    settings = settings or load_settings()
    site_url = (site_url or settings.site_url).rstrip("/")
    db_path = Path(db_path)
    out_dir = Path(out_dir)
    run_migrations(db_path)
    engine = get_engine(settings, db_path=db_path)
    try:
        with get_session(engine) as session:
            stats = collect_stats(session, db_path, now=now)
            # Phase 11: system health (computed from the same DB +
            # filesystem; never raises for a bad DB — it reports
            # "failed" instead).
            stats["health"] = health_check(
                db_path, settings=settings, now=now)
            overview = _render_overview(stats, brand)
            sources_html = _render_sources(session)
            articles_html = _render_articles(session)
            monitoring_html = _render_monitoring(session, stats)
            articles = session.query(Article).order_by(Article.id).all()
            details = {a.id: _render_article_detail(session, a)
                       for a in articles}
    finally:
        engine.dispose()

    admin_dir = out_dir / "admin"
    _write(admin_dir / "index.html",
           _page(f"Admin dashboard — {brand}",
                 overview + sources_html, brand=brand, site_url=site_url))
    _write(admin_dir / "articles.html",
           _page(f"Articles — {brand} admin", articles_html,
                 brand=brand, site_url=site_url))
    _write(admin_dir / "monitoring.html",
           _page(f"Monitoring — {brand} admin", monitoring_html,
                 brand=brand, site_url=site_url))
    pages = ["admin/index.html", "admin/articles.html",
             "admin/monitoring.html"]
    for article_id, html in details.items():
        article = next(a for a in articles if a.id == article_id)
        rel = f"admin/article/{_article_key(article)}.html"
        _write(out_dir / rel,
               _page(f"Article {article_id} — {brand} admin", html,
                     brand=brand, site_url=site_url))
        pages.append(rel)
    stats_out = dict(stats)
    stats_out["pages"] = pages
    stats_out["generated_at"] = _iso_dt(stats["generated_at"])
    stats_out["last_collection_time"] = _iso_dt(stats["last_collection_time"])
    stats_out["last_check_time"] = _iso_dt(stats["last_check_time"])
    stats_out["next_collection_time"] = _iso_dt(stats["next_collection_time"])
    return stats_out


def main(argv: list[str] | None = None) -> int:
    """``python -m backend.app.sitegen.dashboard --db <path>
    --out <dist/>``. Exit 0 on a clean build; prints the dashboard
    stats as JSON."""
    parser = argparse.ArgumentParser(
        description="Generate the USNews7 admin dashboard (Phase 10).")
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite DB path (default: ANE_DB_PATH / data/ane.db)")
    parser.add_argument("--out", type=Path, default=None,
                        help="Output directory (default: ANE_DIST_DIR / dist)")
    parser.add_argument("--site-url", default="https://usnews7.com",
                        help="Canonical site URL (default: https://usnews7.com)")
    parser.add_argument("--brand", default="USNews7",
                        help="Brand name (default: USNews7)")
    args = parser.parse_args(argv)
    settings = load_settings()
    db_path = args.db or settings.db_path
    out_dir = args.out or settings.dist_dir
    stats = build_admin(db_path, out_dir, site_url=args.site_url,
                        brand=args.brand, settings=settings)
    print(json.dumps(stats, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
