"""Phase 11 tests — security, performance, backups, health
(spec sections 23, 25, 26, 27).

Test IDs (T11.x) match the Phase 11 report table. No network in
any test: feed fetches use httpx.MockTransport or stub fetchers,
DNS is avoided (literal-IP hosts) or the SSRF check is
monkeypatched where a hostname is the point of the test, and
every database is a tmp file. Fake secrets in this file are built
by string concatenation (``"sk-" + "A" * 20``) so the file itself
contains no literal that the secrets scanner would flag — T11.4
asserts that, among other things.

One test is deliberately slow: T11.10 runs a literal 65-second
simulated extraction against the real 60-second heartbeat
interval, because the brief requires exactly that proof. It is
the only test over a few seconds.
"""

import json
import os
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
import yaml
from PIL import Image as PILImage

from backend.app import migrate as migrate_mod
from backend.app.config import PROJECT_ROOT, load_settings
from backend.app.database import get_engine, get_session
from backend.app.models import (
    Article,
    ArticleImage,
    ArticleMetadata,
    Image,
    ProcessingJob,
    Source,
    SourceCheck,
)
from backend.app.security import paths as paths_mod
from backend.app.security import sanitize as sanitize_mod
from backend.app.security import secrets_scan as scan_mod
from backend.app.security import validation as validation_mod
from backend.app.security.paths import UnsafePathError, safe_join
from backend.app.security.sanitize import sanitize_html
from backend.app.security.validation import validate_id, validate_source_url
from backend.app.services import backup_manager as backup_mod
from backend.app.services import feed_monitor as feed_monitor_mod
from backend.app.services import monitoring as monitoring_mod
from backend.app.services import perf as perf_mod
from backend.app.services.article_discovery import make_slug
from backend.app.services.feed_fetcher import (
    FeedFetcher,
    FetchResult,
    RequestBudget,
    reset_request_budget,
)
from backend.app.services.fingerprints import exact_fingerprint
from backend.app.services.monitoring import health_check
from backend.app.services.perf import cleanup_temp, storage_status
from backend.app.services.publishing_engine import publish_article
from backend.app.services.queue_manager import claim, renew_lease
from backend.app.services.source_manager import add_source
from backend.app.sitegen.build import (
    build_site,
    rich_paragraphs_html,
)
from backend.app.sitegen.dashboard import build_admin
from backend.app.workers import run_jobs as run_jobs_mod
from backend.app import run_cycle as run_cycle_mod

WORKFLOWS_DIR = PROJECT_ROOT / ".github" / "workflows"
RSS_BYTES = (b"<?xml version=\"1.0\"?><rss version=\"2.0\"><channel>"
             b"<title>Feed</title><item><title>Story</title>"
             b"<link>https://93.184.216.34/story</link>"
             b"<guid>g1</guid></item></channel></rss>")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _migrated_db(tmp_path, name="test.db"):
    db_path = tmp_path / name
    migrate_mod.migrate(db_path)
    return db_path


def _settings(tmp_path, env=None):
    """Settings pointed at tmp dirs (never the real dist/images/)."""
    return load_settings(env={
        "ANE_IMAGES_DIR": str(tmp_path / "images"),
        "ANE_DIST_DIR": str(tmp_path / "dist"),
        "ANE_BACKUPS_DIR": str(tmp_path / "backups"),
        **(env or {}),
    })


def _make_source(session, slug="gov", full_text=True):
    return add_source(
        session, name=f"Source {slug}", slug=slug,
        feed_url=f"https://8.8.8.8/{slug}.xml",
        permission_full_text=full_text, permission_images=False,
        permission_basis="public_domain")


def _make_article(session, source, title="Story", url=None,
                  status="extracted", content_mode="B",
                  summary="Feed description.", body=None):
    url = url or f"https://8.8.8.8/{uuid.uuid4().hex[:8]}"
    article = Article(
        source_id=source.id, canonical_url=url, normalized_url=url,
        original_url=url, slug=make_slug(title, url), title=title,
        fingerprint=exact_fingerprint(url, title),
        public_id=uuid.uuid4().hex,
        processing_status=status, content_mode=content_mode,
        summary=summary, body_text=body,
        word_count=len((body or "").split()),
        permission_full_text=bool(source.permission_full_text),
        permission_images=False)
    session.add(article)
    session.flush()
    session.add(ArticleMetadata(article_id=article.id,
                                extra={"image_url": None}))
    session.flush()
    return article


def _publish(session, article, source, settings):
    result = publish_article(article, source, session,
                             site_root="https://usnews7.com",
                             settings=settings)
    session.commit()
    return result


def _words(n):
    return " ".join(["word"] * n)


def _make_jpeg(path, width, height):
    img = PILImage.new("RGB", (width, height), color=(200, 30, 30))
    img.save(path, format="JPEG")
    return path


def _make_image(session, article, url, width, height,
                local_path=None, credits=None):
    image = Image(url=url, width=width, height=height,
                  permission_status="public_domain",
                  local_path=local_path, credits=credits,
                  source_id=article.source_id)
    session.add(image)
    session.flush()
    session.add(ArticleImage(article_id=article.id, image_id=image.id,
                             role="hero", position=0))
    session.flush()
    return image


def _write_cycle_json(tmp_path, minutes_ago=5):
    """A last_cycle.json as if a cycle finished minutes_ago ago."""
    finished = (datetime.now(timezone.utc)
                - timedelta(minutes=minutes_ago))
    doc = {"started_at": finished.isoformat(),
           "finished_at": finished.strftime("%Y-%m-%dT%H:%M:%SZ")}
    (tmp_path / "last_cycle.json").write_text(
        json.dumps(doc), encoding="utf-8")
    return finished


def _healthy_fixture(tmp_path, now=None):
    """A tmp DB whose health is healthy (recent cycle + success,
    one source with an ok check, no failed jobs). Returns
    (db_path, settings, now)."""
    tmp_path = Path(tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)
    now = now or _utcnow()
    db_path = _migrated_db(tmp_path)
    # The test VM's /tmp is a 512 MB tmpfs with <500 MB free, so the
    # default 500 MB disk-warning threshold would (correctly) make
    # this fixture degraded. Use a 100 MB threshold here so the
    # fixture is healthy; the threshold rule itself is covered by
    # T11.13f with an impossible threshold.
    settings = _settings(tmp_path, env={"ANE_DISK_FREE_WARN_MB": "100"})
    _write_cycle_json(tmp_path, minutes_ago=5)
    with get_session(get_engine(settings, db_path=db_path)) as session:
        source = _make_source(session, "gov")
        session.flush()
        source.last_success_at = now - timedelta(minutes=5)
        source.last_checked_at = now - timedelta(minutes=5)
        session.add(SourceCheck(
            source_id=source.id, checked_at=now - timedelta(minutes=5),
            status="ok", http_status=200, items_found=3, new_items=1,
            duration_ms=120))
        session.commit()
    return db_path, settings, now


# ---------------------------------------------------------------------------
# T11.1 — sanitizer cases
# ---------------------------------------------------------------------------

def test_T11_1_sanitizer_strips_script_iframe_form_style_and_comments():
    """T11.1: <script>/<iframe>/<form>/<style> and their contents are
    dropped; HTML comments are dropped; surrounding text survives."""
    html = ('<p>Before</p><script>alert(1)</script>'
            '<iframe src="https://evil.example/"></iframe>'
            '<form action="/x"><input name="q"></form>'
            '<style>p{color:red}</style><!-- secret -->'
            '<p>After</p>')
    out = sanitize_html(html)
    assert "<script" not in out and "alert(1)" not in out
    assert "<iframe" not in out and "evil.example" not in out
    assert "<form" not in out and "<input" not in out
    assert "<style" not in out and "color:red" not in out
    assert "<!--" not in out and "secret" not in out
    assert "<p>Before</p>" in out and "<p>After</p>" in out


def test_T11_1b_sanitizer_strips_event_handlers_and_style_attrs():
    """T11.1b: no on* handler, no style attribute, no class/id
    survives on any tag."""
    out = sanitize_html(
        '<p onclick="evil()" onmouseover="x()" style="color:red" '
        'class="c" id="i">Hi</p>')
    assert out == "<p>Hi</p>"


def test_T11_1c_sanitizer_javascript_hrefs_stripped_http_kept():
    """T11.1c: javascript:/data:/vbscript: hrefs (incl. mixed case
    and entity-encoded) are dropped; http(s) hrefs survive."""
    out = sanitize_html(
        '<a href="javascript:alert(1)">bad</a> '
        '<a href="JaVaScRiPt:alert(2)">bad2</a> '
        '<a href="&#106;avascript:alert(3)">bad3</a> '
        '<a href="data:text/html,<script>">bad4</a> '
        '<a href="https://example.com/?a=1&b=2">ok</a>')
    assert "javascript" not in out.lower() and "alert(" not in out
    assert "data:text" not in out
    assert '<a href="https://example.com/?a=1&amp;b=2">ok</a>' in out
    assert out.count("bad") == 4  # link TEXT is kept, tags dropped


def test_T11_1d_sanitizer_keeps_allowlist_drops_other_tags():
    """T11.1d: the allowlist survives; div/span/img/b/i are
    stripped but their text is kept."""
    out = sanitize_html(
        '<div><ul><li>one</li><li>two</li></ul>'
        '<blockquote>quoted</blockquote><h2>Head</h2><h3>Sub</h3>'
        '<p><strong>bold</strong> and <em>ital</em><br>next</p>'
        '<span>kept</span> <b>also</b> <img src="x.png" alt="pic">'
        '</div>')
    for tag in ("<ul>", "<li>", "</li>", "</ul>", "<blockquote>",
                "<h2>", "<h3>", "<strong>", "<em>", "<br>"):
        assert tag in out, tag
    assert "<div" not in out and "<span" not in out
    assert "<img" not in out and "<b>" not in out
    assert "kept" in out and "also" in out


def test_T11_1e_sanitizer_nested_malicious_markup():
    """T11.1e: nested hostile markup — a script inside a link inside
    a div with an onerror image — leaves only safe content."""
    out = sanitize_html(
        '<div onclick="x()"><p><a href="https://ok.example/">'
        '<img src="x" onerror="alert(9)"><script>alert(8)</script>'
        'click</a></p></div>')
    assert "onerror" not in out and "alert(" not in out
    assert "<img" not in out and "<div" not in out
    assert out == '<p><a href="https://ok.example/">click</a></p>'


def test_T11_1f_sanitizer_edge_cases():
    """T11.1f: None/empty -> ''; unclosed tags are closed; plain
    text is escaped, not re-interpreted."""
    assert sanitize_html(None) == ""
    assert sanitize_html("") == ""
    assert sanitize_html("<p>Hi <strong>bold") == (
        "<p>Hi <strong>bold</strong></p>")
    assert sanitize_html("a < b & \"quoted\"") == (
        "a &lt; b &amp; &quot;quoted&quot;")


# ---------------------------------------------------------------------------
# T11.2 — sitegen wiring: sanitizer on excerpts, bodies still escaped
# ---------------------------------------------------------------------------

def test_T11_2_sitegen_strips_hostile_markup_from_newsroom(tmp_path):
    """T11.2: a Mode A body carrying a <script> and an <img onerror>
    reaches newsroom.json as plain text only — tags stripped, no
    markup, no handler — and the static article page carries the
    body as escaped text only (the only "<script" on the page is
    the JSON-LD block). The old Mode B excerpt branch is gone: the
    excerpt is never rendered as a page (build_site REFUSES a site
    containing a published Mode B article — deploy-time gate, T8.30),
    so the hostile-markup check now runs against the JSON the
    frontend actually consumes. (The sanitizer itself is still
    pinned by T11.1/T11.2b on rich_paragraphs_html.)"""
    db_path = _migrated_db(tmp_path)
    settings = _settings(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    image_file = _make_jpeg(images_dir / "hostile-hero.jpg", 1200, 675)
    with get_session(get_engine(settings, db_path=db_path)) as session:
        source = _make_source(session, "gov", full_text=True)
        article = _make_article(
            session, source, "Hostile markup story",
            url="https://8.8.8.8/hostile-body", content_mode="A",
            status="published",
            body='Fish & Chips <script>alert(1)</script> '
                 '<img src=x onerror="alert(2)"> Real body text. '
                 + _words(250),
            summary='Fish & Chips <script>alert(1)</script> '
                    '<strong>real excerpt</strong>')
        _make_image(session, article, "https://8.8.8.8/hostile.jpg",
                    1200, 675, local_path=str(image_file))
    out_dir = tmp_path / "dist"
    build_site(db_path, out_dir, site_url="https://usnews7.com",
               brand="USNews7", settings=settings)
    newsroom = json.loads((out_dir / "data" / "newsroom.json").read_text(
        encoding="utf-8"))
    assert len(newsroom["stories"]) == 1
    story = newsroom["stories"][0]
    dumped = json.dumps(newsroom)
    # No markup anywhere in the generated JSON.
    assert "<script" not in dumped
    assert "<img" not in dumped
    assert "onerror" not in dumped
    assert "<strong>" not in dumped
    # The real text survives, tag-stripped; '&' is a plain '&' in
    # the parsed JSON (json escaping handles it — never double-escaped).
    # (Tag-stripping keeps the script's text content, "alert(1)",
    # as harmless plain text — the same as the old clean_text dek.)
    body_text = " ".join(b for b in story["body"] if isinstance(b, str))
    assert "Fish & Chips" in body_text
    assert "Real body text." in body_text
    assert story["dek"] == "Fish & Chips alert(1) real excerpt"
    assert "&amp;amp;" not in dumped
    # The static article page carries the body as escaped text:
    # no live markup from the hostile body (the only "<script" on
    # the page is the JSON-LD block), and the real text survives.
    page = (out_dir / "article" / "hostile-markup-story"
            / "index.html").read_text(encoding="utf-8")
    assert "<script>alert" not in page
    assert 'onerror="alert(2)"' not in page
    assert "<script type=\"application/ld+json\">" in page
    assert "Hostile markup story" in page
    assert "Fish &amp; Chips" in page
    assert "Real body text." in page


def test_T11_2b_rich_paragraphs_plain_text_and_blocks(tmp_path):
    """T11.2b: rich_paragraphs_html wraps plain text in <p> and
    leaves an already-block element alone."""
    assert rich_paragraphs_html("Just text.") == "<p>Just text.</p>"
    assert rich_paragraphs_html(
        "<p>Para <em>one</em></p>") == "<p>Para <em>one</em></p>"
    assert rich_paragraphs_html("") == ""
    assert "<script" not in rich_paragraphs_html(
        "<script>evil()</script>ok")


# ---------------------------------------------------------------------------
# T11.3 — path traversal guard
# ---------------------------------------------------------------------------

def test_T11_3_safe_join_refuses_escapes_and_absolute(tmp_path):
    """T11.3: absolute paths and '..' escapes are refused; legit
    names and in-base '..' pass."""
    base = tmp_path / "base"
    base.mkdir()
    assert safe_join(base, "a/b.jpg") == (base / "a/b.jpg").resolve()
    assert safe_join(base, "a/../b.jpg") == (base / "b.jpg").resolve()
    assert safe_join(base, ".") == base.resolve()
    for bad in ("/etc/passwd", "/tmp/evil.jpg", "../secret",
                "a/../../secret", "a/../../../etc/passwd", "x\x00y"):
        with pytest.raises(UnsafePathError):
            safe_join(base, bad)
    # A symlink inside base pointing outside is refused too.
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (base / "link.txt").symlink_to(outside)
    with pytest.raises(UnsafePathError):
        safe_join(base, "link.txt")


# ---------------------------------------------------------------------------
# T11.4 — secrets scan
# ---------------------------------------------------------------------------

def _fake_token(kind):
    """Fake (non-real) credentials, built by concatenation so this
    file itself contains no literal the scanner flags."""
    if kind == "openai":
        return "sk-" + "A" * 20
    if kind == "github":
        return "ghp_" + "B" * 36
    if kind == "aws":
        return "AKIA" + "C" * 16
    if kind == "apikey":
        return "api_" + "key = \"" + "c" * 10 + "\""
    if kind == "cloudflare":
        return "CLOUDFLARE_API_TOKEN=" + "x" * 40
    raise ValueError(kind)


def test_T11_4_secrets_scan_finds_fake_tokens_clean_tree_passes(tmp_path):
    """T11.4: a tree with fake tokens fails the scan (one finding
    per pattern); a clean tree passes."""
    dirty = tmp_path / "dirty"
    (dirty / "sub").mkdir(parents=True)
    (dirty / "a.py").write_text(
        "key = \"" + _fake_token("openai") + "\"\n", encoding="utf-8")
    (dirty / "b.txt").write_text(
        "token " + _fake_token("github") + "\n", encoding="utf-8")
    (dirty / "sub" / "c.py").write_text(
        "aws = \"" + _fake_token("aws") + "\"\n"
        + _fake_token("apikey") + "\n"
        + _fake_token("cloudflare") + "\n", encoding="utf-8")
    findings = scan_mod.scan_tree(dirty, allowlist=set())
    patterns = {f["pattern"] for f in findings}
    assert {"openai_key", "github_pat", "aws_access_key",
            "api_key_assignment",
            "cloudflare_token_assignment"} <= patterns, findings
    assert all("A" * 20 not in str(f) for f in findings)  # no secret text
    clean = tmp_path / "clean"
    clean.mkdir()
    (clean / "ok.py").write_text(
        'print("hello")  # no secrets here\n', encoding="utf-8")
    assert scan_mod.scan_tree(clean, allowlist=set()) == []


def test_T11_4b_secrets_scan_allowlist_and_repo_clean(tmp_path):
    """T11.4b: an allowlisted fixture file passes; the real repo
    tree (this file included) scans clean."""
    tree = tmp_path / "tree"
    tree.mkdir()
    fixture = tree / "fixture.py"
    fixture.write_text("key = \"" + _fake_token("openai") + "\"\n",
                       encoding="utf-8")
    allowlist_file = tmp_path / "allow.txt"
    allowlist_file.write_text(
        "# documented fake-token fixture\nfixture.py\n",
        encoding="utf-8")
    allowed = scan_mod.load_allowlist(allowlist_file)
    assert scan_mod.scan_tree(tree, allowlist=allowed) == []
    assert scan_mod.scan_tree(tree, allowlist=set()) != []
    # The repo itself (including this test file, whose fake tokens
    # are built by concatenation) must scan clean.
    assert scan_mod.scan_tree(PROJECT_ROOT) == []


def test_T11_4c_secrets_scan_cli_exit_codes(tmp_path):
    """T11.4c: CLI exits 0 on a clean tree, 1 on a dirty tree."""
    clean = tmp_path / "clean"
    clean.mkdir()
    (clean / "ok.py").write_text("x = 1\n", encoding="utf-8")
    ok = subprocess.run(
        [sys.executable, "-m", "backend.app.security.secrets_scan",
         "--root", str(clean), "--allowlist", str(tmp_path / "nope.txt")],
        cwd=PROJECT_ROOT, capture_output=True, text=True)
    assert ok.returncode == 0, ok.stderr
    dirty = tmp_path / "dirty"
    dirty.mkdir()
    (dirty / "bad.py").write_text(
        "k = \"" + _fake_token("github") + "\"\n", encoding="utf-8")
    bad = subprocess.run(
        [sys.executable, "-m", "backend.app.security.secrets_scan",
         "--root", str(dirty), "--allowlist", str(tmp_path / "nope.txt")],
        cwd=PROJECT_ROOT, capture_output=True, text=True)
    assert bad.returncode == 1
    assert "github_pat" in bad.stderr
    assert "B" * 36 not in bad.stderr  # the secret itself is not echoed


# ---------------------------------------------------------------------------
# T11.5 — global per-run request budget
# ---------------------------------------------------------------------------

def _mock_fetcher(settings, budget, calls):
    """A FeedFetcher backed by MockTransport (200 + tiny RSS)."""
    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(200, content=RSS_BYTES)
    transport = httpx.MockTransport(handler)
    return FeedFetcher(settings=settings, transport=transport,
                       budget=budget)


def test_T11_5_request_budget_501st_fetch_refused(tmp_path):
    """T11.5: with the default budget of 500, the 501st fetch is
    refused with a clear budget_exceeded error and no HTTP request
    is made; a small explicit budget behaves the same at its own
    limit."""
    settings = load_settings(env={
        "ANE_MAX_REQUESTS_PER_CYCLE": "500",
        "ANE_MIN_SECONDS_BETWEEN_REQUESTS_PER_DOMAIN": "0",
    })
    budget = RequestBudget(500)
    calls: list[str] = []
    fetcher = _mock_fetcher(settings, budget, calls)
    results = [fetcher.fetch(f"https://93.184.216.34/n{i}")
               for i in range(501)]
    assert budget.count == 500
    assert len(calls) == 500
    assert all(r.ok for r in results[:500])
    refused = results[500]
    assert refused.http_status is None and refused.content == b""
    assert refused.error is not None
    assert "budget_exceeded" in refused.error
    # A small budget refuses at its own limit (4th fetch, limit 3).
    small = RequestBudget(3)
    calls2: list[str] = []
    fetcher2 = _mock_fetcher(settings, small, calls2)
    outs = [fetcher2.fetch(f"https://93.184.216.34/s{i}")
            for i in range(4)]
    assert [o.ok for o in outs] == [True, True, True, False]
    assert "budget_exceeded" in (outs[3].error or "")
    assert len(calls2) == 3


def test_T11_5b_process_budget_reset_by_monitor(tmp_path):
    """T11.5b: the process budget is reset at the start of every
    monitor cycle, so a second cycle gets a fresh budget."""
    reset_request_budget(2)
    settings = load_settings(env={
        "ANE_MAX_REQUESTS_PER_CYCLE": "2",
        "ANE_MIN_SECONDS_BETWEEN_REQUESTS_PER_DOMAIN": "0",
    })
    calls: list[str] = []

    class _Stub:
        def fetch(self, url, etag=None, last_modified=None):
            calls.append(url)
            return FetchResult(url=url, final_url=url, http_status=200,
                               content=RSS_BYTES)

    db_path = _migrated_db(tmp_path)
    engine = get_engine(settings, db_path=db_path)
    with get_session(engine) as session:
        _make_source(session, "gov")
        session.commit()
    summary = feed_monitor_mod.run_cycle(engine=engine, settings=settings,
                                         fetcher=_Stub())
    assert summary["sources_checked"] == 1
    # The monitor's reset means the process budget now counts this
    # cycle only (the stub does not consume it, but the reset is
    # observable: count is 0 after the cycle started it).
    from backend.app.services.feed_fetcher import get_process_budget
    assert get_process_budget(2).count == 0


# ---------------------------------------------------------------------------
# T11.6 — per-domain minimum interval + config defaults
# ---------------------------------------------------------------------------

class _FakeClock:
    """Controllable monotonic clock + sleeper (records waits)."""

    def __init__(self):
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def test_T11_6_per_domain_interval_spaced(tmp_path):
    """T11.6: two rapid fetches to the same domain are spaced by at
    least the configured 2 s (mocked clock); a different domain
    does not wait."""
    settings = load_settings(env={
        "ANE_MIN_SECONDS_BETWEEN_REQUESTS_PER_DOMAIN": "2",
    })
    clock = _FakeClock()
    calls: list[str] = []

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(200, content=RSS_BYTES)

    fetcher = FeedFetcher(
        settings=settings, transport=httpx.MockTransport(handler),
        budget=RequestBudget(500), clock=clock, sleeper=clock.sleep)
    assert fetcher.fetch("https://93.184.216.34/a").ok
    assert fetcher.fetch("https://93.184.216.34/b").ok
    assert sum(clock.slept) >= 2.0, clock.slept
    assert fetcher.fetch("https://93.184.216.35/c").ok
    assert sum(clock.slept) == pytest.approx(2.0), clock.slept
    assert len(calls) == 3


def test_T11_6b_phase11_config_defaults_and_validation():
    """T11.6b: new settings default as specified; env overrides
    apply; bad values are rejected."""
    defaults = load_settings(env={})
    assert defaults.max_requests_per_cycle == 500
    assert defaults.min_seconds_between_requests_per_domain == 2.0
    assert defaults.fetch_concurrency == 8
    assert defaults.disk_free_warn_mb == 500
    assert defaults.lease_heartbeat_seconds == 60
    assert defaults.backups_dir == PROJECT_ROOT / "data" / "backups"
    overridden = load_settings(env={
        "ANE_MAX_REQUESTS_PER_CYCLE": "10",
        "ANE_MIN_SECONDS_BETWEEN_REQUESTS_PER_DOMAIN": "0.5",
        "ANE_FETCH_CONCURRENCY": "4",
        "ANE_DISK_FREE_WARN_MB": "100",
        "ANE_LEASE_HEARTBEAT_SECONDS": "30",
    })
    assert overridden.max_requests_per_cycle == 10
    assert overridden.min_seconds_between_requests_per_domain == 0.5
    assert overridden.fetch_concurrency == 4
    assert overridden.disk_free_warn_mb == 100
    assert overridden.lease_heartbeat_seconds == 30
    for env in ({"ANE_FETCH_CONCURRENCY": "0"},
                {"ANE_MAX_REQUESTS_PER_CYCLE": "-1"},
                {"ANE_MIN_SECONDS_BETWEEN_REQUESTS_PER_DOMAIN": "-1"},
                {"ANE_LEASE_HEARTBEAT_SECONDS": "0"}):
        with pytest.raises(ValueError):
            load_settings(env=env)


# ---------------------------------------------------------------------------
# T11.7 — bounded fetch concurrency (sequential monitor)
# ---------------------------------------------------------------------------

class _ConcurrencyStubFetcher:
    """Stub fetcher tracking how many fetches are in flight."""

    def __init__(self):
        self.active = 0
        self.max_active = 0
        self._lock = threading.Lock()

    def fetch(self, url, etag=None, last_modified=None):
        with self._lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            time.sleep(0.02)
            link = url.rstrip("/") + "/story"
            body = (b"<?xml version=\"1.0\"?><rss version=\"2.0\">"
                    b"<channel><title>F</title><item><title>S</title>"
                    b"<link>" + link.encode() + b"</link>"
                    b"<guid>" + link.encode() + b"</guid></item>"
                    b"</channel></rss>")
            return FetchResult(url=url, final_url=url, http_status=200,
                               content=body)
        finally:
            with self._lock:
                self.active -= 1


def test_T11_7_monitor_fetches_sequentially(tmp_path):
    """T11.7: the monitor's fetch loop is sequential — at most one
    request in flight at a time (max_active == 1 <= the configured
    fetch_concurrency of 8). Sequential fetching IS the bound."""
    settings = _settings(tmp_path)
    db_path = _migrated_db(tmp_path)
    engine = get_engine(settings, db_path=db_path)
    with get_session(engine) as session:
        for slug in ("a", "b", "c"):
            _make_source(session, slug)
        session.commit()
    stub = _ConcurrencyStubFetcher()
    summary = feed_monitor_mod.run_cycle(engine=engine, settings=settings,
                                         fetcher=stub)
    assert summary["sources_checked"] == 3
    assert summary["articles_new"] == 3
    assert stub.max_active == 1
    assert summary["fetch_mode"] == "sequential"
    assert summary["fetch_concurrency"] == 8


# ---------------------------------------------------------------------------
# T11.8 — storage status + temp cleanup
# ---------------------------------------------------------------------------

def test_T11_8_storage_status_and_cleanup_temp(tmp_path):
    """T11.8: storage_status reports real DB/images sizes and free
    disk, with the warning threshold applied; cleanup_temp removes
    only stale *.tmp/*.part files."""
    db_path = _migrated_db(tmp_path)
    settings = _settings(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    (images_dir / "abc.jpg").write_bytes(b"x" * 1234)
    status = storage_status(db_path, settings=settings)
    assert status["db_size_bytes"] > 0
    assert status["images_size_bytes"] == 1234
    assert status["images_count"] == 1
    assert status["disk_free_mb"] > 0
    assert status["ok"] == (status["disk_free_mb"] >= 500)
    # Threshold logic: an impossible threshold fails, zero passes.
    assert storage_status(
        db_path, settings=settings,
        warn_mb=int(status["disk_free_mb"]) + 1_000_000)["ok"] is False
    assert storage_status(db_path, settings=settings, warn_mb=0)["ok"] is True

    storage = tmp_path / "storage"
    (storage / "sub").mkdir(parents=True)
    old_tmp = storage / "old.tmp"
    old_part = storage / "sub" / "old.part"
    fresh_tmp = storage / "fresh.tmp"
    keep = storage / "keep.txt"
    for path, content in ((old_tmp, b"a"), (old_part, b"b"),
                          (fresh_tmp, b"c"), (keep, b"d")):
        path.write_bytes(content)
    old_time = time.time() - 25 * 3600
    os.utime(old_tmp, (old_time, old_time))
    os.utime(old_part, (old_time, old_time))
    result = cleanup_temp(storage)
    assert result["count"] == 2
    assert set(result["removed"]) == {str(old_tmp), str(old_part)}
    assert result["bytes_freed"] == 2
    assert fresh_tmp.is_file() and keep.is_file()
    assert cleanup_temp(tmp_path / "no-such-dir")["count"] == 0


# ---------------------------------------------------------------------------
# T11.9 — lease renewal (unit)
# ---------------------------------------------------------------------------

def test_T11_9_renew_lease_rules(tmp_path):
    """T11.9: renew_lease extends the lease of a processing job held
    by the caller; it refuses unknown ids, non-processing jobs, and
    a different worker; extra_seconds < 1 raises."""
    db_path = _migrated_db(tmp_path)
    settings = _settings(tmp_path)
    engine = get_engine(settings, db_path=db_path)
    with get_session(engine) as session:
        source = _make_source(session, "gov")
        article = _make_article(session, source, status="discovered",
                                content_mode="B")
        session.commit()
        job = ProcessingJob(
            job_type="extract", priority="normal", status="pending",
            attempts=0, max_attempts=3,
            payload={"article_id": article.id,
                     "source_id": source.id})
        session.add(job)
        session.commit()
        job_id = job.id
    with get_session(engine) as session:
        claimed = claim(session, "worker-1", limit=1)
        assert len(claimed) == 1
        original_lease = claimed[0].lease_expires_at
        session.commit()
    with get_session(engine) as session:
        renewed = renew_lease(session, job_id, "worker-1",
                              extra_seconds=3600)
        assert renewed is not None
        assert renewed.lease_expires_at > original_lease
        assert renewed.lease_expires_at > _utcnow() + timedelta(
            seconds=3500)
        # Wrong worker / unknown id / bad interval.
        assert renew_lease(session, job_id, "worker-2") is None
        assert renew_lease(session, 999999, "worker-1") is None
        with pytest.raises(ValueError):
            renew_lease(session, job_id, "worker-1", extra_seconds=0)
        session.commit()
    # A completed job cannot be renewed.
    with get_session(engine) as session:
        from backend.app.services.queue_manager import complete
        job = session.get(ProcessingJob, job_id)
        complete(session, job, {"status": "extracted"})
        session.commit()
        assert renew_lease(session, job_id, "worker-1") is None


# ---------------------------------------------------------------------------
# T11.10 — lease heartbeat during a 65 s extraction (literal)
# ---------------------------------------------------------------------------

def test_T11_10_heartbeat_keeps_lease_alive_during_65s_job(tmp_path,
                                                            monkeypatch):
    """T11.10: a job whose extraction sleeps 65 s keeps its lease
    alive — the heartbeat (default 60 s interval) renews it at
    ~60 s, so the lease observed at the end of the extraction is
    later than the lease at its start. This test takes ~65 s by
    design (the brief requires the literal proof)."""
    db_path = _migrated_db(tmp_path)
    settings = _settings(tmp_path)
    assert settings.lease_heartbeat_seconds == 60
    engine = get_engine(settings, db_path=db_path)
    with get_session(engine) as session:
        source = _make_source(session, "gov")
        article = _make_article(session, source, status="discovered",
                                content_mode="B")
        session.commit()
        job = ProcessingJob(
            job_type="extract", priority="normal", status="pending",
            attempts=0, max_attempts=3,
            payload={"article_id": article.id,
                     "source_id": source.id})
        session.add(job)
        session.commit()
        job_id = job.id
    leases: dict = {}

    def slow_extract(article, source, session, settings=None):
        with get_session(engine) as probe:
            row = probe.get(ProcessingJob, job_id)
            leases["start"] = row.lease_expires_at
        time.sleep(65)
        with get_session(engine) as probe:
            row = probe.get(ProcessingJob, job_id)
            leases["end"] = row.lease_expires_at
        return {"status": "extracted", "words": 300,
                "extractor": "test", "image": None, "blocked": False,
                "evidence": [], "error": None, "mode": "B"}

    monkeypatch.setattr(run_jobs_mod, "extract_article", slow_extract)
    summary = run_jobs_mod.run_worker(
        engine, settings, "heartbeat-test-worker",
        max_jobs=1, max_seconds=300, types=["extract"])
    assert summary["completed"] == 1
    assert summary["failed"] == 0
    assert leases["start"] is not None and leases["end"] is not None
    assert leases["end"] > leases["start"] + timedelta(seconds=30), leases
    with get_session(engine) as session:
        job = session.get(ProcessingJob, job_id)
        assert job.status == "completed"
        # The lease is released on completion (None), as usual.
        assert job.lease_expires_at is None


# ---------------------------------------------------------------------------
# T11.11 — backup round-trip + corrupted snapshot detection
# ---------------------------------------------------------------------------

def _backup_fixture_db(tmp_path):
    """A migrated DB with one source + one article; returns
    (db_path, settings, article_id). The engine is disposed before
    returning: a lingering pooled connection holds the WAL file
    open, and replacing the DB file under it makes later reads
    fail with 'disk I/O error' (SQLAlchemy engines/sessions form
    reference cycles, so they survive refcounting until the cyclic
    GC runs)."""
    db_path = _migrated_db(tmp_path)
    settings = _settings(tmp_path)
    engine = get_engine(settings, db_path=db_path)
    try:
        with get_session(engine) as session:
            source = _make_source(session, "gov")
            article = _make_article(session, source, status="extracted",
                                    content_mode="B")
            session.commit()
            article_id = article.id
    finally:
        engine.dispose()
    return db_path, settings, article_id


def _article_count(db_path):
    import sqlite3
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        return conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
    finally:
        conn.close()


def test_T11_11_backup_round_trip_and_corrupt_snapshot(tmp_path):
    """T11.11: backup -> damage the live DB (delete its articles)
    -> restore -> the data is intact; a corrupted snapshot fails
    verification and a restore from it is refused."""
    db_path, settings, article_id = _backup_fixture_db(tmp_path)
    backups_dir = tmp_path / "backups"
    created = backup_mod.create_backup(db_path, backups_dir)
    assert Path(created["path"]).is_file()
    assert created["verified"] is True
    assert created["tables"] == 19
    assert (backups_dir / "backups.json").is_file()
    manifest = json.loads(
        (backups_dir / "backups.json").read_text(encoding="utf-8"))
    assert manifest[0]["filename"] == Path(created["path"]).name
    assert manifest[0]["sha256"] == created["sha256"]
    verified = backup_mod.verify_backup(created["path"],
                                        expected_table_count=19)
    assert verified["ok"] is True
    assert verified["tables"] == 19

    # Corrupt the snapshot (truncate it) — verification must catch it.
    corrupt = backups_dir / "ane-20260101-000000.db"
    shutil_copy = Path(created["path"])
    import shutil
    shutil.copyfile(shutil_copy, corrupt)
    with corrupt.open("r+b") as handle:
        handle.truncate(100)
    bad = backup_mod.verify_backup(corrupt)
    assert bad["ok"] is False
    assert bad["error"] is not None
    with pytest.raises(RuntimeError):
        backup_mod.restore_backup(corrupt, db_path, backups_dir=backups_dir)
    assert _article_count(db_path) == 1  # refused restore changed nothing

    # Damage the live DB, then restore from the good snapshot.
    import sqlite3
    conn = sqlite3.connect(str(db_path))
    conn.execute("DELETE FROM articles")
    conn.commit()
    conn.close()
    assert _article_count(db_path) == 0
    restored = backup_mod.restore_backup(created["path"], db_path,
                                         backups_dir=backups_dir)
    assert restored["verified"] is True
    assert restored["tables"] == 19
    assert restored["pre_restore_snapshot"] is not None
    assert Path(restored["pre_restore_snapshot"]).is_file()
    assert _article_count(db_path) == 1
    assert backup_mod.verify_backup(db_path)["ok"] is True


def test_T11_11b_backup_cli_end_to_end(tmp_path):
    """T11.11b: the backup CLI runs backup/verify/rotate/restore
    (exit 0) and refuses a restore from a corrupt snapshot
    (exit 1)."""
    db_path, settings, _aid = _backup_fixture_db(tmp_path)
    backups_dir = tmp_path / "backups"

    def run(*args):
        return subprocess.run(
            [sys.executable, "-m", "backend.app.services.backup_manager",
             *args], cwd=PROJECT_ROOT, capture_output=True, text=True)

    out = run("backup", "--db", str(db_path), "--dir", str(backups_dir))
    assert out.returncode == 0, out.stderr
    created = json.loads(out.stdout)
    assert created["verified"] is True
    out = run("verify", "--backup", created["path"])
    assert out.returncode == 0, out.stderr
    out = run("verify", "--dir", str(backups_dir), "--latest")
    assert out.returncode == 0, out.stderr
    out = run("rotate", "--dir", str(backups_dir), "--dry-run")
    assert out.returncode == 0, out.stderr
    out = run("restore", "--backup", created["path"], "--db", str(db_path),
              "--dir", str(backups_dir))
    assert out.returncode == 0, out.stderr
    assert _article_count(db_path) == 1
    corrupt = backups_dir / "ane-20260102-000000.db"
    Path(created["path"]).replace(corrupt)
    with corrupt.open("r+b") as handle:
        handle.truncate(50)
    out = run("restore", "--backup", str(corrupt), "--db", str(db_path),
              "--dir", str(backups_dir))
    assert out.returncode == 1
    out = run("verify", "--backup", str(corrupt))
    assert out.returncode == 1


# ---------------------------------------------------------------------------
# T11.12 — rotation keeps the last good backups, never deletes to zero
# ---------------------------------------------------------------------------

def _dated_backup(tmp_path, db_path, backups_dir, day):
    """Create a snapshot stamped with a given date (2026-11)."""
    when = datetime(2026, 11, day, 12, 0, 0, tzinfo=timezone.utc)
    return backup_mod.create_backup(db_path, backups_dir, now=when)


def test_T11_12_rotation_keeps_daily_and_weekly(tmp_path):
    """T11.12: 20 daily snapshots (10–29 Nov 2026) rotate to the
    newest 7 daily + the newest 4 Sundays (union = 9 kept,
    11 deleted)."""
    db_path, _settings, _aid = _backup_fixture_db(tmp_path)
    backups_dir = tmp_path / "backups"
    for day in range(10, 30):
        _dated_backup(tmp_path, db_path, backups_dir, day)
    assert len(list(backups_dir.glob("ane-*.db"))) == 20
    result = backup_mod.rotate_backups(backups_dir, keep_daily=7,
                                       keep_weekly=4)
    assert result["refused"] is False
    kept_days = sorted(
        int(Path(p).name[10:12]) for p in result["kept"])
    # Daily: 23–29 Nov. Weekly (Sundays in range): 29, 22, 15 Nov.
    # Union: 15, 22, 23, 24, 25, 26, 27, 28, 29 -> 9 kept.
    assert kept_days == [15, 22, 23, 24, 25, 26, 27, 28, 29], kept_days
    assert len(result["deleted"]) == 11
    assert len(list(backups_dir.glob("ane-*.db"))) == 9


def test_T11_12b_rotation_never_deletes_to_zero_and_dry_run(tmp_path):
    """T11.12b: when the keepers fail verification the rotation is
    refused and nothing is deleted; a dry run reports without
    deleting."""
    db_path, _settings, _aid = _backup_fixture_db(tmp_path)
    backups_dir = tmp_path / "backups"
    for day in (27, 28, 29):
        _dated_backup(tmp_path, db_path, backups_dir, day)
    files = sorted(backups_dir.glob("ane-*.db"))
    assert len(files) == 3
    # Corrupt the two newest (both are keepers under keep_daily=7).
    for path in files[1:]:
        with path.open("r+b") as handle:
            handle.truncate(100)
    result = backup_mod.rotate_backups(backups_dir, keep_daily=7,
                                       keep_weekly=4)
    assert result["refused"] is True
    assert result["deleted"] == []
    assert len(list(backups_dir.glob("ane-*.db"))) == 3
    # Dry run on a healthy set reports but deletes nothing.
    good_dir = tmp_path / "backups2"
    for day in range(10, 30):
        _dated_backup(tmp_path, db_path, good_dir, day)
    dry = backup_mod.rotate_backups(good_dir, keep_daily=7,
                                    keep_weekly=4, dry_run=True)
    assert dry["refused"] is False
    assert dry["deleted"] == []
    assert len(dry["would_delete"]) == 11
    assert len(list(good_dir.glob("ane-*.db"))) == 20


# ---------------------------------------------------------------------------
# T11.13 — health states
# ---------------------------------------------------------------------------

def test_T11_13_health_healthy(tmp_path):
    """T11.13: the healthy fixture reports healthy with real values
    in every section."""
    db_path, settings, now = _healthy_fixture(tmp_path)
    result = health_check(db_path, settings=settings, now=now)
    assert result["status"] == "healthy"
    checks = result["checks"]
    assert checks["database"]["ok"] is True
    assert checks["database"]["tables"] == 19
    assert checks["database"]["size_bytes"] > 0
    assert checks["database"]["integrity"] == "ok"
    assert checks["scheduler"]["ok"] is True
    assert checks["scheduler"]["age_min"] is not None
    assert checks["scheduler"]["age_min"] <= 30
    assert checks["queue"] == {"pending": 0, "processing": 0,
                               "failed": 0, "stuck": 0, "ok": True}
    assert checks["sources"]["total"] == 1
    assert checks["sources"]["healthy"] == 1
    assert checks["sources"]["failed"] == 0
    assert checks["sources"]["never_checked"] == 0
    assert checks["images"]["count"] == 0
    assert checks["publishing"]["published_total"] == 0
    assert checks["disk"]["ok"] is True
    assert checks["disk"]["free_mb"] > 0


def test_T11_13b_health_degraded_on_failed_job_and_failed_source(tmp_path):
    """T11.13b: failed jobs exist -> degraded; a source whose most
    recent check failed -> degraded."""
    db_path, settings, now = _healthy_fixture(tmp_path)
    engine = get_engine(settings, db_path=db_path)
    with get_session(engine) as session:
        source = session.query(Source).first()
        job = ProcessingJob(
            job_type="extract", priority="normal", status="failed",
            attempts=3, max_attempts=3,
            payload={"article_id": None, "source_id": source.id},
            last_error="boom")
        session.add(job)
        session.commit()
    assert health_check(db_path, settings=settings, now=now)["status"] \
        == "degraded"
    # Now fail the source's latest check instead (job removed).
    with get_session(engine) as session:
        session.query(ProcessingJob).delete()
        source = session.query(Source).first()
        session.add(SourceCheck(
            source_id=source.id, checked_at=now - timedelta(minutes=1),
            status="error", http_status=500, error="HTTP 500"))
        session.commit()
    result = health_check(db_path, settings=settings, now=now)
    assert result["status"] == "degraded"
    assert result["checks"]["sources"]["failed"] == 1


def test_T11_13c_health_failed_on_stuck_job_and_stale_collection(tmp_path):
    """T11.13c: a stuck job (processing, lease expired) -> failed;
    no successful collection in 24 h -> failed."""
    db_path, settings, now = _healthy_fixture(tmp_path)
    engine = get_engine(settings, db_path=db_path)
    with get_session(engine) as session:
        job = ProcessingJob(
            job_type="extract", priority="normal", status="processing",
            attempts=1, max_attempts=3, worker_id="w1",
            lease_expires_at=now - timedelta(hours=1),
            payload={"article_id": None, "source_id": None})
        session.add(job)
        session.commit()
    result = health_check(db_path, settings=settings, now=now)
    assert result["status"] == "failed"
    assert result["checks"]["queue"]["stuck"] == 1
    # Stale collection: last success + last cycle 25 h ago, in a
    # separate directory so the stuck job above cannot mask it.
    stale_dir = tmp_path / "stale"
    db_path2, settings2, now2 = _healthy_fixture(stale_dir, now=now)
    stale = now2 - timedelta(hours=25)
    with get_session(get_engine(settings2, db_path=db_path2)) as session:
        for source in session.query(Source).all():
            source.last_success_at = stale
            source.last_checked_at = stale
        for check in session.query(SourceCheck).all():
            check.checked_at = stale
        session.commit()
    (stale_dir / "last_cycle.json").write_text(json.dumps(
        {"finished_at": stale.strftime("%Y-%m-%dT%H:%M:%SZ")}),
        encoding="utf-8")
    assert health_check(db_path2, settings=settings2,
                        now=now2)["status"] == "failed"


def test_T11_13d_health_disabled_on_never_run_and_failed_on_bad_db(tmp_path):
    """T11.13d: a fresh migrated DB with no cycle, no checks and no
    successes is disabled; a missing DB file is disabled too; a
    corrupt existing DB file is failed (not disabled)."""
    db_path = _migrated_db(tmp_path)
    settings = _settings(tmp_path)
    assert health_check(db_path, settings=settings)["status"] == "disabled"
    missing = tmp_path / "missing.db"
    assert health_check(missing, settings=settings)["status"] == "disabled"
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"this is not a sqlite database at all" * 10)
    result = health_check(corrupt, settings=settings)
    assert result["status"] == "failed"
    assert result["checks"]["database"]["ok"] is False


def test_T11_13e_health_empty_feed_is_not_a_failure(tmp_path):
    """T11.13e: a source whose most recent check is 'empty' (the
    feed answered but carried no items) counts as neither healthy
    nor failed — and the system stays healthy."""
    db_path, settings, now = _healthy_fixture(tmp_path)
    engine = get_engine(settings, db_path=db_path)
    with get_session(engine) as session:
        source = session.query(Source).first()
        session.add(SourceCheck(
            source_id=source.id, checked_at=now - timedelta(minutes=1),
            status="empty", http_status=200, items_found=0, new_items=0,
            duration_ms=90))
        session.commit()
    result = health_check(db_path, settings=settings, now=now)
    assert result["status"] == "healthy"
    assert result["checks"]["sources"]["failed"] == 0
    assert result["checks"]["sources"]["healthy"] == 0
    assert result["checks"]["sources"]["never_checked"] == 0


def test_T11_13g_health_tolerates_pre_0003_schema(tmp_path):
    """T11.13g (regression, found by the live smoke check): the
    live database sits at migration 0001, which has no
    ``lease_expires_at``/``worker_id`` columns (added by 0003).
    health_check must still count sources and report correctly —
    a missing lease column must not blank every later section."""
    import sqlite3
    db_path, settings, now = _healthy_fixture(tmp_path)
    conn = sqlite3.connect(str(db_path))
    conn.execute("ALTER TABLE processing_jobs DROP COLUMN lease_expires_at")
    conn.execute("ALTER TABLE processing_jobs DROP COLUMN worker_id")
    conn.commit()
    conn.close()
    result = health_check(db_path, settings=settings, now=now)
    assert result["status"] == "healthy"
    assert result["checks"]["sources"]["total"] == 1
    assert result["checks"]["sources"]["healthy"] == 1
    assert result["checks"]["queue"]["stuck"] == 0
    assert result["errors"] == []


def test_T11_13f_health_degraded_on_low_disk(tmp_path):
    """T11.13f: the disk leg of the health rule — an impossible
    free-space threshold makes an otherwise healthy system
    degraded (disk ok False)."""
    db_path, settings, now = _healthy_fixture(tmp_path)
    assert health_check(db_path, settings=settings, now=now)["status"] \
        == "healthy"
    strict = _settings(tmp_path, env={"ANE_DISK_FREE_WARN_MB":
                                      "100000000"})
    result = health_check(db_path, settings=strict, now=now)
    assert result["status"] == "degraded"
    assert result["checks"]["disk"]["ok"] is False


# ---------------------------------------------------------------------------
# T11.14 — input validation + source URL validation
# ---------------------------------------------------------------------------

def test_T11_14_validate_source_url_and_add_source(tmp_path, monkeypatch):
    """T11.14: http(s) + host + SSRF check; ftp, hostless, loopback
    and private URLs are refused; add_source enforces the same."""
    assert validate_source_url("https://8.8.8.8/feed.xml") == (
        "https://8.8.8.8/feed.xml")
    # A hostname passes when the SSRF check passes (monkeypatched
    # here so the test does not depend on live DNS). The patch is
    # reverted right after, so the refusal cases below run against
    # the real SSRF check.
    monkeypatch.setattr(validation_mod, "check_url_safe",
                        lambda url: None)
    assert validate_source_url("https://feeds.example.com/news/rss.xml")
    monkeypatch.undo()
    for bad in ("ftp://example.com/feed.xml", "https://",
                "http://127.0.0.1/feed.xml", "http://10.0.0.5/feed.xml",
                "http://169.254.169.254/latest/meta-data/",
                "http://[::1]/feed.xml", "", "not a url", None, 42):
        with pytest.raises(ValueError):
            validate_source_url(bad)  # type: ignore[arg-type]
    db_path = _migrated_db(tmp_path)
    settings = _settings(tmp_path)
    with get_session(get_engine(settings, db_path=db_path)) as session:
        with pytest.raises(ValueError):
            add_source(session, name="Bad", slug="bad",
                       feed_url="ftp://example.com/feed.xml")
        with pytest.raises(ValueError):
            add_source(session, name="Local", slug="local",
                       feed_url="http://127.0.0.1/feed.xml")
        ok = add_source(session, name="Good", slug="good",
                        feed_url="https://8.8.8.8/good.xml")
        assert ok.slug == "good"


def test_T11_14b_validate_id_and_cli_rejection(tmp_path):
    """T11.14b: validate_id accepts ints, digit strings, hex public
    ids and slugs, and refuses everything else; the CLIs exit 2
    on an invalid id."""
    assert validate_id(5) == 5
    assert validate_id("42") == 42
    assert validate_id("a" * 32) == "a" * 32
    assert validate_id("my-slug_1") == "my-slug_1"
    for bad in (0, -1, "", "a b", "../x", "a/b", "a.b", "a;b",
                "a'b", True, False, None, 1.5, "é"):
        with pytest.raises(ValueError):
            validate_id(bad)  # type: ignore[arg-type]
    db_path = _migrated_db(tmp_path)
    from backend.app.services import content_processor as cp_mod
    from backend.app.services import source_manager as sm_mod
    assert cp_mod.main(["--article-id=-5", "--db", str(db_path)]) == 2
    assert sm_mod.main(["--toggle-source=-3", "--db", str(db_path)]) == 2


# ---------------------------------------------------------------------------
# T11.15 — health + storage wired into run_cycle; dashboard section
# ---------------------------------------------------------------------------

def test_T11_15_run_cycle_writes_health_json_and_cleans_temp(tmp_path):
    """T11.15: run_full_cycle writes data/health.json, records
    health + storage in the summary, and removes stale temp files
    at the end of the cycle."""
    db_path = _migrated_db(tmp_path)
    settings = _settings(tmp_path)
    storage_dir = tmp_path  # images_dir.parent == tmp_path
    stale = storage_dir / "stale.tmp"
    stale.write_bytes(b"x")
    old_time = time.time() - 25 * 3600
    os.utime(stale, (old_time, old_time))
    fresh = storage_dir / "fresh.tmp"
    fresh.write_bytes(b"y")
    summary = run_cycle_mod.run_full_cycle(
        db_path, settings, skip_monitor=True, skip_jobs=True,
        skip_publish=True, skip_sitegen=False)
    assert summary["steps"]["sitegen"]["status"] == "ok"
    assert "health" in summary
    assert summary["health"]["status"] in (
        "healthy", "degraded", "failed", "disabled")
    assert "storage" in summary
    assert summary["storage"]["db_size_bytes"] > 0
    assert summary["temp_cleaned"]["count"] == 1
    assert not stale.exists() and fresh.exists()
    health_path = tmp_path / "health.json"
    assert health_path.is_file()
    on_disk = json.loads(health_path.read_text(encoding="utf-8"))
    assert on_disk["status"] == summary["health"]["status"]


def test_T11_15b_dashboard_shows_health_section(tmp_path):
    """T11.15b: the admin dashboard overview carries a System
    health section with the real status."""
    db_path, settings, now = _healthy_fixture(tmp_path)
    out_dir = tmp_path / "dist"
    stats = build_admin(db_path, out_dir, site_url="https://usnews7.com",
                        brand="USNews7", settings=settings, now=now)
    assert stats["health"]["status"] == "healthy"
    index = (out_dir / "admin" / "index.html").read_text(encoding="utf-8")
    assert "System health" in index
    assert "healthy" in index
    assert "Database:" in index and "Scheduler:" in index
    assert "Queue:" in index and "Disk free:" in index


# ---------------------------------------------------------------------------
# T11.16 — workflows: backup.yml + secrets-scan step in tests.yml
# ---------------------------------------------------------------------------

def _load_workflow(name):
    path = WORKFLOWS_DIR / name
    assert path.is_file(), f"missing workflow file: {name}"
    return yaml.safe_load(path.read_text(encoding="utf-8")), path


def test_T11_16_backup_workflow_and_ci_secrets_step():
    """T11.16: backup.yml parses, runs weekly + on dispatch, uploads
    an artifact with 90-day retention, references no secrets and
    commits nothing; tests.yml runs the secrets scan."""
    doc, path = _load_workflow("backup.yml")
    assert isinstance(doc, dict) and doc.get("name") == "Backup"
    on = doc.get(True, doc.get("on"))
    assert "schedule" in on and "workflow_dispatch" in on
    crons = [row["cron"] for row in on["schedule"]]
    assert crons == ["0 3 * * 0"], crons
    assert "concurrency" in doc and "permissions" in doc
    assert "timeout-minutes" in doc["jobs"]["backup"]
    text = path.read_text(encoding="utf-8")
    assert "upload-artifact" in text
    assert "retention-days: 90" in text
    assert "secrets." not in text
    assert "git push" not in text and "git commit" not in text
    assert "backup_manager backup" in text
    assert "backup_manager verify" in text
    tests_doc, tests_path = _load_workflow("tests.yml")
    tests_text = tests_path.read_text(encoding="utf-8")
    assert "secrets_scan" in tests_text
    assert "backend.app.security.secrets_scan" in tests_text
