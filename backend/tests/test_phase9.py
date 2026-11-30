"""Phase 9 tests — scheduling (spec 8 + 9).

Test IDs (T9.x) match the Phase 9 report table. All tests are local:
no network calls anywhere — feed fetches use a stub fetcher,
article extraction is monkeypatched, the Cloudflare deploy script is
tested with a mocked urlopen (and with no token at all), and every
database is a tmp file. Workflow YAML is parsed with PyYAML
(``yaml.safe_load``) — PyYAML is a test-only dependency, see
``backend/requirements-test.txt`` for the justification.
"""

import importlib.util
import json
import re
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from backend.app import migrate as migrate_mod
from backend.app.config import load_settings
from backend.app.database import get_engine, get_session
from backend.app.models import (
    Article,
    ArticleImage,
    ArticleMetadata,
    Image,
    ProcessingJob,
    SystemLog,
)
from backend.app.services import feed_monitor as feed_monitor_mod
from backend.app.services.article_discovery import make_slug
from backend.app.services.feed_fetcher import FetchResult
from backend.app.services.fingerprints import exact_fingerprint
from backend.app.services.source_manager import add_source
from backend.app.workers import run_jobs as run_jobs_mod
from backend.app import run_cycle
from backend.app import run_cycle as run_cycle_mod

PROJECT_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS_DIR = PROJECT_ROOT / ".github" / "workflows"
DEPLOY_SCRIPT = PROJECT_ROOT / "scripts" / "cf_pages_deploy.py"

RSS_B = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Mode B Feed</title>
<link>https://example.com/</link>
<item><title>Mode B Story</title>
<link>https://example.com/b-first</link><guid>b-1</guid>
<pubDate>Sat, 29 Nov 2026 12:00:00 GMT</pubDate>
<description>Mode B story description, commercial publisher.</description>
</item>
</channel></rss>"""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _migrated_db(tmp_path, name="test.db"):
    db_path = tmp_path / name
    migrate_mod.migrate(db_path)
    return db_path


def _settings(tmp_path):
    """Settings pointed at tmp dirs (never the real dist/ or images/)."""
    return load_settings(env={
        "ANE_IMAGES_DIR": str(tmp_path / "images"),
        "ANE_DIST_DIR": str(tmp_path / "dist"),
    })


def _make_source(session, slug="mode-b", full_text=False):
    return add_source(
        session, name=f"Source {slug}", slug=slug,
        feed_url=f"https://example.com/{slug}.xml",
        permission_full_text=full_text, permission_images=False,
        permission_basis="terms")


def _make_article(session, source, title="Mode B Story",
                  url="https://example.com/b-first",
                  status="discovered", content_mode="B"):
    article = Article(
        source_id=source.id, canonical_url=url, normalized_url=url,
        original_url=url, slug=make_slug(title, url), title=title,
        fingerprint=exact_fingerprint(url, title),
        public_id=uuid.uuid4().hex,
        processing_status=status, content_mode=content_mode,
        summary="Mode B story description, commercial publisher.",
        permission_full_text=bool(source.permission_full_text),
        permission_images=False)
    session.add(article)
    session.flush()
    session.add(ArticleMetadata(article_id=article.id,
                                extra={"image_url": None}))
    session.flush()
    return article


def _make_job(session, article, job_type="extract", status="failed",
              attempts=3, max_attempts=3):
    job = ProcessingJob(
        job_type=job_type, priority="normal", status=status,
        attempts=attempts, max_attempts=max_attempts,
        payload={"article_id": article.id if article else None,
                 "source_id": article.source_id if article else None},
        last_error="boom")
    session.add(job)
    session.flush()
    return job


class _StubFetcher:
    """Fetcher stub: canned bytes per URL, no network."""

    def __init__(self, settings=None):
        self.mapping = {"https://example.com/mode-b.xml":
                        (200, RSS_B.encode(), {})}

    def fetch(self, url, etag=None, last_modified=None):
        status, content, _headers = self.mapping.get(url, (404, b"", {}))
        return FetchResult(url=url, final_url=url, http_status=status,
                           content=content if status == 200 else b"",
                           error=None if status == 200 else f"HTTP {status}",
                           bytes_received=len(content))

    def close(self):
        pass


def _words(n):
    """Exactly n words of plain text."""
    return ("word " * n).strip()


def _fake_extract(article, source, session, settings=None):
    """Fake Phase 5 extraction: Mode B article, excerpt only, no body
    (so no image fetch and no network). Returns the real result shape
    the worker dispatches on, and — like the real extractor — marks
    the article row `extracted` so the publish step can find it."""
    article.processing_status = "extracted"
    session.flush()
    return {
        "url": article.original_url, "text": "", "words": 0,
        "extractor": "stub", "trafilatura_words": 0,
        "readability_words": 0, "jina_raw_words": 0,
        "jina_cleaned_words": 0, "fetch_status": 200, "error": None,
        "image": None, "image_tried": [], "html": "",
        "final_url": article.original_url, "author": None,
        "entities": None, "status": "extracted", "mode": "B",
    }


def _fake_extract_mode_a(article, source, session, settings=None):
    """Fake Phase 5 extraction for a Mode A article: a full 300-word
    body plus a stored HD hero image (file + Image row + hero link),
    i.e. the DB effects the real extractor + worker image store
    would produce — so the publish step can publish it and the
    sitegen deploy-time gate passes. No network."""
    from PIL import Image as PILImage

    article.processing_status = "extracted"
    article.content_mode = "A"
    article.body_text = _words(300)
    article.word_count = 300
    session.flush()
    images_dir = Path(settings.images_dir)
    images_dir.mkdir(parents=True, exist_ok=True)
    path = images_dir / "mode-a-hero.jpg"
    PILImage.new("RGB", (1200, 675), (200, 30, 30)).save(path, format="JPEG")
    row = Image(url="https://example.com/mode-a-hero.jpg", width=1200,
                height=675, permission_status="public_domain",
                local_path=str(path), source_id=source.id)
    session.add(row)
    session.flush()
    session.add(ArticleImage(article_id=article.id, image_id=row.id,
                             role="hero", position=0))
    session.flush()
    return {
        "url": article.original_url, "text": article.body_text, "words": 300,
        "extractor": "stub", "trafilatura_words": 300,
        "readability_words": 0, "jina_raw_words": 0,
        "jina_cleaned_words": 0, "fetch_status": 200, "error": None,
        "image": None, "image_tried": [], "html": "",
        "final_url": article.original_url, "author": None,
        "entities": None, "status": "extracted", "mode": "A",
    }


def _load_workflow(name):
    path = WORKFLOWS_DIR / name
    assert path.is_file(), f"missing workflow file: {path}"
    return yaml.safe_load(path.read_text(encoding="utf-8")), path


def _on_value(doc):
    """The `on:` trigger value. PyYAML parses unquoted `on` as the
    boolean True (YAML 1.1), so check both keys; the value is a
    mapping for collect/deploy/manual and a list for tests.yml."""
    on = doc.get(True, doc.get("on"))
    assert on is not None, "`on` trigger missing"
    return on


def _on_schedule(doc):
    """The `on:` mapping's schedule list (collect/deploy only)."""
    on = _on_value(doc)
    assert isinstance(on, dict), f"`on` is not a mapping: {on!r}"
    return on


# ---------------------------------------------------------------------------
# T9.1 — every workflow YAML parses
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["collect.yml", "deploy.yml",
                                  "tests.yml", "manual.yml"])
def test_T91_workflows_parse(name):
    """T9.1: every workflow file parses with yaml.safe_load into a
    mapping with a `name` and an `on` trigger."""
    doc, _path = _load_workflow(name)
    assert isinstance(doc, dict)
    assert isinstance(doc.get("name"), str) and doc["name"]
    assert _on_value(doc) is not None


# ---------------------------------------------------------------------------
# T9.2 — required keys present
# ---------------------------------------------------------------------------

def test_T92_required_keys():
    """T9.2: collect + deploy have schedule cron, timeout-minutes,
    concurrency and permissions; manual has timeout-minutes,
    concurrency, permissions and workflow_dispatch; tests has
    timeout-minutes, concurrency and permissions."""
    for name in ("collect.yml", "deploy.yml"):
        doc, _ = _load_workflow(name)
        on = _on_schedule(doc)
        assert "schedule" in on and on["schedule"], f"{name}: no schedule"
        assert "concurrency" in doc, f"{name}: no concurrency"
        assert "permissions" in doc, f"{name}: no permissions"
        assert "timeout-minutes" in doc["jobs"]["collect" if name == "collect.yml" else "deploy"], \
            f"{name}: no timeout-minutes"
    doc, _ = _load_workflow("manual.yml")
    on = _on_value(doc)
    assert "workflow_dispatch" in on, "manual.yml: no workflow_dispatch"
    assert "concurrency" in doc and "permissions" in doc
    assert "timeout-minutes" in doc["jobs"]["operate"]
    doc, _ = _load_workflow("tests.yml")
    on = _on_value(doc)
    assert "push" in on and "pull_request" in on
    assert "concurrency" in doc and "permissions" in doc
    assert "timeout-minutes" in doc["jobs"]["test"]


# ---------------------------------------------------------------------------
# T9.3 — exact cron expressions
# ---------------------------------------------------------------------------

def test_T93_cron_expressions_exact():
    """T9.3: collect cron is exactly `0,30 * * * *` (a sparse BACKUP
    since 2026-11-30 Phase 19 — the self-chaining loop is the driver
    and the cron only restarts it if it dies; the old */5 schedule
    would queue a second lineage next to the chain); deploy cron is
    exactly `0 */2 * * *`."""
    doc, _ = _load_workflow("collect.yml")
    crons = [row["cron"] for row in _on_schedule(doc)["schedule"]]
    assert crons == ["0,30 * * * *"], crons
    doc, _ = _load_workflow("deploy.yml")
    crons = [row["cron"] for row in _on_schedule(doc)["schedule"]]
    assert crons == ["0 */2 * * *"], crons


# ---------------------------------------------------------------------------
# T9.4 — collect uses no secrets
# ---------------------------------------------------------------------------

def test_T94_collect_has_no_secrets():
    """T9.4: collect.yml references exactly one secret —
    `${{ secrets.GITHUB_TOKEN }}` — in the guard, the cycle step
    (Mode R rewrites: GitHub Models needs the token in the process
    env), the deploy-dispatch and the chain-dispatch steps
    (collection itself needs no credential; the token also drives
    the self-chaining loop). No other secret is referenced
    anywhere in the file."""
    _doc, path = _load_workflow("collect.yml")
    text = path.read_text(encoding="utf-8")
    assert text.count("secrets.GITHUB_TOKEN") == 4, text.count("secrets.")
    assert text.count("secrets.") == 4
    assert "CLOUDFLARE_API_TOKEN" not in text


# ---------------------------------------------------------------------------
# T9.5 — deploy references the token only via ${{ secrets... }}
# ---------------------------------------------------------------------------

def test_T95_deploy_token_only_via_secrets():
    """T9.5: deploy.yml mentions CLOUDFLARE_API_TOKEN only inside
    `${{ secrets.CLOUDFLARE_API_TOKEN }}`; CF_ACCOUNT_ID only via
    `${{ vars.CF_ACCOUNT_ID }}`."""
    _doc, path = _load_workflow("deploy.yml")
    text = path.read_text(encoding="utf-8")
    assert "${{ secrets.CLOUDFLARE_API_TOKEN }}" in text
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue  # comments may name the secret; only code counts
        if "CLOUDFLARE_API_TOKEN" in line:
            assert "${{ secrets.CLOUDFLARE_API_TOKEN }}" in line, line
        if "CF_ACCOUNT_ID" in line:
            assert "${{ vars.CF_ACCOUNT_ID }}" in line, line


# ---------------------------------------------------------------------------
# T9.6 — full run_cycle on a tmp DB with stub feeds
# ---------------------------------------------------------------------------

def test_T96_run_cycle_end_to_end(tmp_path, monkeypatch):
    """T9.6: `run_cycle` on a tmp DB with stub feeds completes all
    steps (monitor -> jobs -> publish -> sitegen) and writes
    last_cycle.json with real counts: 1 discovered, 1 extracted,
    1 published. The stub extraction produces a gate-compliant
    Mode A article (full body + stored HD image), so the sitegen
    deploy-time gate passes and the site is written."""
    db_path = _migrated_db(tmp_path)
    settings = _settings(tmp_path)
    engine = get_engine(settings, db_path=db_path)
    with get_session(engine) as session:
        # Mode A source on the stub feed's URL (slug "mode-b" keeps
        # the _StubFetcher mapping); the fake extraction below
        # produces the full body + stored image for it.
        from backend.app.services.source_manager import add_source
        add_source(session, name="Source mode-b", slug="mode-b",
                   feed_url="https://example.com/mode-b.xml",
                   permission_full_text=True, permission_images=True,
                   permission_basis="public_domain")
    engine.dispose()
    monkeypatch.setattr(feed_monitor_mod, "FeedFetcher", _StubFetcher)
    monkeypatch.setattr(run_jobs_mod, "extract_article",
                        _fake_extract_mode_a)
    # run_cycle reads ANE_DIST_DIR / ANE_IMAGES_DIR from the env in
    # main(); point them at tmp dirs so the real repo dist/ is untouched.
    monkeypatch.setenv("ANE_DIST_DIR", str(tmp_path / "dist"))
    monkeypatch.setenv("ANE_IMAGES_DIR", str(tmp_path / "images"))

    rc = run_cycle.main(["--db", str(db_path), "--max-jobs", "5"])

    assert rc == 0
    summary_path = tmp_path / "last_cycle.json"
    assert summary_path.is_file()
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    for key in ("started_at", "finished_at", "sources_checked",
                "sources_ok", "sources_failed", "discovered", "extracted",
                "published", "refused", "jobs_failed", "duration_s"):
        assert key in summary, f"missing key {key}"
    assert summary["sources_checked"] == 1
    assert summary["sources_ok"] == 1
    assert summary["sources_failed"] == 0
    assert summary["discovered"] == 1
    assert summary["extracted"] == 1
    assert summary["published"] == 1
    assert summary["refused"] == 0
    assert summary["jobs_failed"] == 0
    assert summary["errors"] == {}
    assert all(step["status"] == "ok"
               for step in summary["steps"].values()), summary["steps"]
    assert (tmp_path / "dist" / "data" / "newsroom.json").is_file()
    assert (tmp_path / "dist" / "article").is_dir()


# ---------------------------------------------------------------------------
# T9.7 — --skip-* flags work
# ---------------------------------------------------------------------------

def test_T97_skip_flags(tmp_path, monkeypatch):
    """T9.7: all four --skip-* flags together run a cycle that checks
    nothing, extracts nothing, publishes nothing and builds nothing
    (all counts 0, every step 'skipped', exit 0, summary written);
    --skip-monitor alone still runs the sitegen step."""
    db_path = _migrated_db(tmp_path)
    settings = _settings(tmp_path)
    engine = get_engine(settings, db_path=db_path)
    with get_session(engine) as session:
        _make_source(session)
    engine.dispose()
    monkeypatch.setattr(feed_monitor_mod, "FeedFetcher", _StubFetcher)
    monkeypatch.setattr(run_jobs_mod, "extract_article", _fake_extract)
    monkeypatch.setenv("ANE_DIST_DIR", str(tmp_path / "dist"))
    monkeypatch.setenv("ANE_IMAGES_DIR", str(tmp_path / "images"))

    rc = run_cycle.main(["--db", str(db_path), "--skip-monitor",
                         "--skip-jobs", "--skip-publish", "--skip-sitegen"])
    assert rc == 0
    summary = json.loads((tmp_path / "last_cycle.json").read_text())
    assert summary["sources_checked"] == 0
    assert summary["discovered"] == 0
    assert summary["extracted"] == 0
    assert summary["published"] == 0
    assert all(step["status"] == "skipped"
               for step in summary["steps"].values()), summary["steps"]
    assert not (tmp_path / "dist").exists()

    rc = run_cycle.main(["--db", str(db_path), "--skip-monitor"])
    assert rc == 0
    summary = json.loads((tmp_path / "last_cycle.json").read_text())
    assert summary["sources_checked"] == 0
    assert summary["steps"]["monitor"]["status"] == "skipped"
    assert summary["steps"]["sitegen"]["status"] == "ok"
    assert (tmp_path / "dist" / "data" / "newsroom.json").is_file()


# ---------------------------------------------------------------------------
# T9.8 — a failing monitor step does not stop the jobs step
# ---------------------------------------------------------------------------

def test_T98_monitor_failure_does_not_stop_jobs(tmp_path, monkeypatch):
    """T9.8: when the monitor step raises, the jobs step still runs
    (the pre-existing extract job completes), the publish step still
    runs, the cycle exits 0, and the failure is recorded in the
    summary and in system_logs. The extracted article is Mode B with
    an excerpt, so publish_ready publishes it (2026-11-30 Mode B
    sync) — published 1, refused 0 — and sitegen builds a site with
    its story (no gate failure)."""
    db_path = _migrated_db(tmp_path)
    settings = _settings(tmp_path)
    engine = get_engine(settings, db_path=db_path)
    with get_session(engine) as session:
        source = _make_source(session)
        article = _make_article(session, source)
        _make_job(session, article, status="pending", attempts=0)
    engine.dispose()

    def _boom(*args, **kwargs):
        raise RuntimeError("feed monitor exploded")

    monkeypatch.setattr(feed_monitor_mod, "run_cycle", _boom)
    monkeypatch.setattr(run_jobs_mod, "extract_article", _fake_extract)
    monkeypatch.setenv("ANE_DIST_DIR", str(tmp_path / "dist"))
    monkeypatch.setenv("ANE_IMAGES_DIR", str(tmp_path / "images"))

    rc = run_cycle.main(["--db", str(db_path), "--max-jobs", "5"])
    assert rc == 0
    summary = json.loads((tmp_path / "last_cycle.json").read_text())
    assert summary["steps"]["monitor"]["status"] == "failed"
    assert "feed monitor exploded" in summary["errors"]["monitor"]
    assert summary["steps"]["jobs"]["status"] == "ok"
    assert summary["extracted"] == 1
    assert summary["steps"]["publish"]["status"] == "ok"
    # The Mode B article has an excerpt, so publish_ready publishes
    # it (2026-11-30) — sitegen builds a site with its story and
    # succeeds.
    assert summary["published"] == 1
    assert summary["refused"] == 0
    assert summary["steps"]["sitegen"]["status"] == "ok"
    assert "sitegen" not in summary["errors"]
    engine = get_engine(settings, db_path=db_path)
    with get_session(engine) as session:
        job = session.query(ProcessingJob).one()
        assert job.status == "completed"
        # The article published (headline + excerpt + link-out).
        assert session.get(Article, article.id).processing_status == "published"
        assert session.get(Article, article.id).published_url is not None
        # One ERROR row for the monitor failure (run_cycle); nothing
        # from publish_ready — the Mode B article published cleanly.
        logs = (session.query(SystemLog)
                .filter(SystemLog.level == "ERROR").all())
        assert any(row.component == "run_cycle"
                   and "monitor step failed" in row.message
                   for row in logs)
        gate_logs = [row for row in logs
                     if row.component == "publish_ready"]
        assert gate_logs == []
    engine.dispose()


# ---------------------------------------------------------------------------
# T9.9 — deploy script fails clearly with no token, no network call
# ---------------------------------------------------------------------------

def _load_deploy_script():
    spec = importlib.util.spec_from_file_location(
        "cf_pages_deploy", DEPLOY_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_T99_deploy_script_no_token_no_network(tmp_path, monkeypatch):
    """T9.9: with CLOUDFLARE_API_TOKEN unset the deploy script exits
    1 with a message naming the variable — and makes no network call
    (urlopen replaced by a stub that would raise if called). Also via
    the real CLI as a subprocess."""
    module = _load_deploy_script()
    calls = []
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)
    monkeypatch.setenv("CF_ACCOUNT_ID", "test-account-id")

    def _no_network(*args, **kwargs):
        calls.append(args)
        raise AssertionError("network call attempted")

    monkeypatch.setattr(module.urllib.request, "urlopen", _no_network)
    rc = module.main(["--project", "usnews7", "--site-dir",
                      str(tmp_path)])
    assert rc == 1
    assert calls == [], "urlopen was called despite the missing token"

    # Subprocess variant: the real CLI, clean env, no token.
    env = {"PATH": "/usr/bin:/bin", "CF_ACCOUNT_ID": "test-account-id"}
    proc = subprocess.run(
        [sys.executable, str(DEPLOY_SCRIPT), "--project", "usnews7",
         "--site-dir", str(tmp_path)],
        capture_output=True, text=True, env=env, timeout=30)
    assert proc.returncode == 1
    assert "CLOUDFLARE_API_TOKEN" in proc.stderr
    assert "not set" in proc.stderr


# ---------------------------------------------------------------------------
# T9.10 — no workflow file contains a literal token
# ---------------------------------------------------------------------------

def test_T910_no_literal_token_in_workflows():
    """T9.10: no workflow file contains a literal credential — no
    ghp_/github_pat_ token, no `Bearer <value>` literal, and the only
    secret references are `${{ secrets.* }}` expressions."""
    for path in sorted(WORKFLOWS_DIR.glob("*.yml")):
        text = path.read_text(encoding="utf-8")
        assert "ghp_" not in text, path.name
        assert "github_pat_" not in text, path.name
        assert not re.search(r"Bearer [A-Za-z0-9._-]{10,}", text), path.name
        for match in re.finditer(r"secrets\.[A-Za-z_]+", text):
            start = text.rfind("${{", 0, match.start())
            assert start != -1, f"{path.name}: bare secrets ref: {match.group(0)}"
    script = DEPLOY_SCRIPT.read_text(encoding="utf-8")
    # The token enters the script only through the _require_env call
    # (which reads os.environ); it is never a literal value.
    assert '_require_env("CLOUDFLARE_API_TOKEN")' in script
    assert "ghp_" not in script and "github_pat_" not in script


# ---------------------------------------------------------------------------
# T9.11 — run_jobs --retry-failed requeues failed jobs
# ---------------------------------------------------------------------------

def test_T911_retry_failed_flag(tmp_path, monkeypatch):
    """T9.11: `run_jobs --retry-failed` requeues a failed job to
    pending (fresh attempt budget); without the flag the failed job
    stays failed."""
    db_path = _migrated_db(tmp_path)
    settings = _settings(tmp_path)
    engine = get_engine(settings, db_path=db_path)
    with get_session(engine) as session:
        source = _make_source(session)
        article = _make_article(session, source)
        job = _make_job(session, article, status="failed", attempts=3)
        job_id = job.id
    engine.dispose()

    # Without the flag: max-jobs 0 (no dispatch) leaves it failed.
    rc = run_jobs_mod.main(["--db", str(db_path), "--max-jobs", "0"])
    assert rc == 0
    engine = get_engine(settings, db_path=db_path)
    with get_session(engine) as session:
        assert session.get(ProcessingJob, job_id).status == "failed"
    engine.dispose()

    # With the flag: requeued to pending, attempts reset.
    rc = run_jobs_mod.main(["--db", str(db_path), "--retry-failed",
                            "--max-jobs", "0"])
    assert rc == 0
    engine = get_engine(settings, db_path=db_path)
    with get_session(engine) as session:
        fresh = session.get(ProcessingJob, job_id)
        assert fresh.status == "pending"
        assert fresh.attempts == 0
        assert fresh.last_error is None
    engine.dispose()


# ---------------------------------------------------------------------------
# T9.12 — run_cycle exit 1 when the cycle cannot start
# ---------------------------------------------------------------------------

def test_T912_cycle_cannot_start_exits_1(tmp_path, monkeypatch):
    """T9.12: when migrations cannot run (migration directory
    missing), run_cycle exits 1 instead of pretending to run."""
    db_path = tmp_path / "test.db"

    def _boom(*args, **kwargs):
        raise RuntimeError("migrations exploded")

    monkeypatch.setattr(run_cycle_mod, "run_migrations", _boom)
    monkeypatch.setenv("ANE_DIST_DIR", str(tmp_path / "dist"))
    monkeypatch.setenv("ANE_IMAGES_DIR", str(tmp_path / "images"))
    rc = run_cycle.main(["--db", str(db_path)])
    assert rc == 1
    assert not (tmp_path / "last_cycle.json").exists()


# ---------------------------------------------------------------------------
# T9.13–T9.14 — deploy trigger + throttle + commit-back fix (2026-11-29)
# ---------------------------------------------------------------------------

def _steps_by_name(doc, job):
    return {s["name"]: s for s in doc["jobs"][job]["steps"]}


def test_T913_collect_dispatches_deploy_when_published():
    """T9.13: collect.yml grants `actions: write` and ends with a
    dispatch step that runs `gh workflow run deploy.yml --ref main`
    only when the cycle published >= 1 article or retired >= 1
    summary (read from data/last_cycle.json)."""
    doc, _path = _load_workflow("collect.yml")
    assert doc["permissions"] == {"contents": "write",
                                  "actions": "write",
                                  "models": "read"}
    steps = _steps_by_name(doc, "collect")
    step = steps["Dispatch deploy when this cycle published or retired"]
    run = step["run"]
    assert "gh workflow run deploy.yml --ref main" in run
    assert "data/last_cycle.json" in run
    assert "published" in run
    assert "retired" in run
    assert "rewritten" in run
    assert step["env"]["GH_TOKEN"] == "${{ secrets.GITHUB_TOKEN }}"


def test_T914_deploy_throttle_guard_and_commit_back_fix():
    """T9.14: deploy.yml starts with a throttle step (id `throttle`,
    90-minute guard via scripts/check_deploy_throttle.py); every
    later step is gated on `throttled != 'true'` (and the deploy /
    commit-back steps additionally on the change flag); and the
    commit-back discards the local data/ane.db change before
    `git pull --rebase` (the migrate step's modification used to
    make the rebase refuse)."""
    doc, _path = _load_workflow("deploy.yml")
    steps = _steps_by_name(doc, "deploy")
    throttle = steps["Check deploy throttle (skip when last deploy < 90 min ago)"]
    assert throttle["id"] == "throttle"
    assert "scripts/check_deploy_throttle.py" in throttle["run"]
    assert "--min-minutes 90" in throttle["run"]
    gated = ["Set up Python 3.12", "Cache pip packages",
             "Install dependencies", "Migrate the database",
             "Regenerate the site from data/ane.db",
             "Check whether dist/ changed since the last deploy"]
    for name in gated:
        assert steps[name]["if"] == \
            "steps.throttle.outputs.throttled != 'true'", name
    for name in ("Deploy to Cloudflare Pages (only when changed)",
                 "Record the new deploy hash and commit it back"):
        assert steps[name]["if"] == (
            "steps.throttle.outputs.throttled != 'true' && "
            "steps.changed.outputs.changed == 'true'"), name
    assert steps["No changes, skipping deploy"]["if"] == (
        "steps.throttle.outputs.throttled != 'true' && "
        "steps.changed.outputs.changed != 'true'")
    assert steps["Throttled, skipping deploy"]["if"] == \
        "steps.throttle.outputs.throttled == 'true'"
    commit_back = steps["Record the new deploy hash and commit it back"]["run"]
    assert "git checkout -- data/ane.db" in commit_back
    # Compare command lines, not substrings: the explanatory comment
    # above the commands also mentions `git pull --rebase`.
    lines = [ln.strip() for ln in commit_back.splitlines()
             if ln.strip() and not ln.strip().startswith("#")]
    assert "git checkout -- data/ane.db" in lines
    assert lines.index("git checkout -- data/ane.db") < \
        lines.index("git pull --rebase")
