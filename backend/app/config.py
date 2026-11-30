"""Typed configuration for the Autonomous News Engine.

Every setting comes from an environment variable (prefix ``ANE_``) with a
sensible default. No secrets live in code: the only credential this system
needs (the Cloudflare API token) is a GitHub Secret, never read here.

Usage::

    from backend.app.config import load_settings
    settings = load_settings()          # reads os.environ
    settings = load_settings(env={...}) # explicit mapping (tests)

Relative paths in the environment are resolved against the project root
(the directory containing ``backend/``), so the same settings work on a
developer machine and on a GitHub Actions runner.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

# Project root = directory containing backend/, data/, public/, dist/.
PROJECT_ROOT = Path(__file__).resolve().parents[2]

ENV_PREFIX = "ANE_"

# --- User-agents -----------------------------------------------------------
# The salvaged extraction worker (backend/worker/extractor.py) defines its
# own agents; these defaults match it so behaviour stays consistent.
# The worker identity is USNews7-Extractor/1.0 (usnews7.com) (brand
# decision D2, 2026-11-29: USNews7 / usnews7.com — new build, not a
# restore); override with ANE_WORKER_USER_AGENT.
DEFAULT_WORKER_UA = "USNews7-Extractor/1.0 (usnews7.com)"
DEFAULT_BROWSER_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
DEFAULT_FEED_UA = "USNews7-feed-reader/1.0 (+https://usnews7.com)"
DEFAULT_JINA_UA = "curl/8.5.0"


def _env(env: Mapping[str, str], name: str) -> str | None:
    value = env.get(ENV_PREFIX + name)
    if value is None or value == "":
        return None
    return value


def _get_str(env: Mapping[str, str], name: str, default: str) -> str:
    return _env(env, name) or default


def _get_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = _env(env, name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"Environment variable {ENV_PREFIX}{name}={raw!r} "
                         f"is not a valid integer") from exc


def _get_float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = _env(env, name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"Environment variable {ENV_PREFIX}{name}={raw!r} "
                         f"is not a valid number") from exc


def _get_bool(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = _env(env, name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _get_path(env: Mapping[str, str], name: str, default: Path) -> Path:
    raw = _env(env, name)
    if raw is None:
        return default
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path


@dataclass(frozen=True)
class Settings:
    """All runtime settings. Frozen: read once at startup, never mutated."""

    # -- Identity ----------------------------------------------------------
    project_name: str = "USNews7"
    """Public brand name (decided by the owner, decision D2, 2026-11-29:
    USNews7 / usnews7.com — new build, not a restore).
    Also the default Cloudflare Pages project name."""
    environment: str = "development"
    """One of development / production. Only affects log verbosity."""
    log_level: str = "INFO"
    """Python logging level: DEBUG, INFO, WARNING, ERROR."""

    # -- Storage paths ------------------------------------------------------
    db_path: Path = field(default_factory=lambda: PROJECT_ROOT / "data" / "ane.db")
    """SQLite database file. Committed to the repo; the repo is the backup."""
    data_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "data")
    """Directory holding the DB and generated JSON exports."""
    images_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "storage" / "images")
    """Downloaded, resized article images live here (in the repo).

    Phase 6 default (spec section 13): ``storage/images``. This
    supersedes the Phase 1/2 default ``public/images`` — the Phase 6
    brief names ``storage/images`` explicitly. Override with
    ``ANE_IMAGES_DIR``. Files are content-hash named (see
    :mod:`backend.app.services.image_store`)."""
    dist_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "dist")
    """Static-site generator output, uploaded to Cloudflare Pages."""

    # -- Collection cadence and per-run budgets ------------------------------
    collection_interval_minutes: int = 15
    """GitHub Actions cron cadence (*/15). Also the default per-source
    re-check interval; a source may override it in the registry."""
    max_feeds_per_run: int = 60
    """Upper bound on feeds fetched in one collection run. Keeps a run
    inside the ~4-minute Actions budget (Phase 1 minutes math); 60
    leaves headroom over the 55-source registry so no source is cut
    by the per-run bound (cycle 2026-11-29 14:46 UTC took 137s for
    50 feeds)."""
    max_new_articles_per_run: int = 48
    """Upper bound on new articles discovered per run (same budget).
    Raised 2026-11-30 from 8: at 8/cycle the first sources in
    staleness order consumed every slot and sources with id >= 9
    never contributed a single article, so the published set was
    BBC-only. 24 with the per-source cap below spreads the budget
    across sources; cycles still run in ~1 minute, far under the
    15-minute workflow timeout. Raised again 2026-11-30 to 48 for
    Mode B real-time sync: BBC + Guardian + Al Jazeera publish
    ~30-40 new items/hour combined, and a cycle must be able to
    discover a full cycle's worth in one pass — otherwise fresh
    items queue behind older ones and fall off the feeds before
    they are ever discovered."""
    max_new_articles_per_source_per_run: int = 12
    """Per-source share of the per-run discovery budget. No single
    source may contribute more than this many new articles in one
    run, so a fast-publishing source cannot starve the rest of the
    registry (the BBC-dominance root cause, 2026-11-30). With 24
    total and 3 per source, at least 8 sources contribute per cycle
    when they have new items. Raised 2026-11-30 to 12 for Mode B
    real-time sync: a fast wire (BBC News) publishes ~10-14 items
    per ~55-minute cycle, and a cap of 3 let it ingest only a
    quarter of its output — the rest fell off the feed undiscovered.
    The global cap above still bounds the total per cycle, and
    Mode B items skip extraction entirely, so the extra share costs
    the cycle almost nothing."""
    max_extractions_per_run: int = 24
    """Upper bound on full-text extractions per run. Raised
    2026-11-30 from 8 to match the discovery budget: extraction is
    the step that turns a discovered item into a publishable
    article, and 8 extractions/cycle was a second choke point on
    source diversity."""
    max_jina_calls_per_run: int = 3
    """Hard cap on Jina Reader fallback calls per run. Jina is a free,
    rate-limited third party (per-domain abuse blocks observed); it is a
    fallback rung, never a dependency. Never raise without cause."""
    max_deploys_per_day: int = 16
    """Cloudflare Pages free tier allows 500 deploys/month; batched deploys
    stay well under it at ~12-16/day."""
    max_publish_per_run: int = 48
    """Upper bound on articles published in one publish_ready run
    (Phase 8). Raised 2026-11-30 from 20 to match the discovery /
    extraction budgets. Keeps a run inside the Actions budget;
    individual refusals are recorded, not crashes, so the bound is a
    throughput cap, not a correctness gate. Raised again 2026-11-30
    to 48 for Mode B real-time sync, to match the discovery budget:
    a cycle's discoveries must all be able to publish in the same
    cycle, or a fresh item waits a whole extra cycle for its turn."""
    site_url: str = "https://usnews7.com"
    # -- Phase 11: security / performance bounds (spec sections 23, 25) --
    max_requests_per_cycle: int = 500
    """GLOBAL per-run HTTP request budget (Phase 11). The fetcher
    refuses new fetches past this count in one process run with a
    clear ``budget_exceeded`` error, never silently. 500 is far
    above a normal cycle (~50 feed fetches + a handful of image
    fetches) and far below anything that looks like a runaway loop.
    """
    min_seconds_between_requests_per_domain: float = 2.0
    """Minimum seconds between two fetches to the same domain
    (Phase 11). Enforced per fetcher instance (the monitor uses one
    fetcher per cycle, so the bound holds across a cycle); one-shot
    ``fetch_feed`` calls create a fresh fetcher each time and so
    cannot pace across calls — see feed_fetcher.py."""
    fetch_concurrency: int = 8
    """Bounded fetch concurrency for the future async path
    (Phase 11). The Phase 3 monitor fetches SEQUENTIALLY (one
    request in flight at a time), which is itself the bound today —
    see feed_monitor.py; this setting is the documented cap the
    async fetcher must respect when it exists. It is NOT a licence
    to raise concurrency without re-proving the budgets."""
    disk_free_warn_mb: int = 500
    """Warn (in system_logs) when free disk falls below this many
    MB (Phase 11, perf)."""
    lease_heartbeat_seconds: int = 60
    """Lease-renewal interval for the run_jobs heartbeat thread
    (Phase 11): the worker renews the lease of the job it is
    currently processing this often (daemon thread, stops when the
    job finishes)."""
    backups_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "data" / "backups")
    """Snapshot backups live here (Phase 11, backup_manager). These
    are a second layer only — the primary backup is the versioned
    DB in git history. Snapshots are NOT committed to the repo."""
    """Canonical public site URL (Phase 8). Article URLs are
    ``{site_url}/article/<slug>/``. No trailing slash."""

    # -- Quality gates -------------------------------------------------------
    hd_min_width: int = 1130
    """HD bar: an article image must measure >= this many pixels wide
    (true pixels measured with Pillow; claimed dimensions never trusted).
    Carried over from the USNews7 owner law via the salvaged worker."""
    min_word_count: int = 200
    """Word gate: a full-text article needs >= this many cleaned words
    (boilerplate stripped first; Jina raw counts never used)."""
    max_image_width_px: int = 1200
    """Downloaded images are resized down to at most this width (Pillow)."""
    image_jpeg_quality: int = 80
    """JPEG quality for resized images (size vs. fidelity trade-off)."""

    # -- Network -------------------------------------------------------------
    feed_timeout_s: float = 20.0
    """Timeout for fetching a feed (RSS/Atom/JSON)."""
    page_timeout_s: float = 25.0
    """Timeout for fetching an article page (matches the worker)."""
    image_timeout_s: float = 15.0
    """Timeout for downloading one image (matches the worker)."""
    jina_pacing_s: float = 20.0
    """Minimum seconds between Jina Reader calls (worker pacing rule)."""
    jina_backoff_s: float = 90.0
    """Backoff after a Jina 429 before the next Jina call is attempted."""
    max_retries: int = 3
    """Retries for a transient fetch failure before the source/item is
    recorded as failed for this run."""
    retry_backoff_s: float = 5.0
    """Base seconds between retries (multiplied by attempt number)."""

    # -- SQLite ---------------------------------------------------------------
    sqlite_busy_timeout_ms: int = 30_000
    """How long a writer waits for a lock before raising 'database is
    locked'. Generous: Actions runs are sequential, readers concurrent."""

    # -- User-agents -----------------------------------------------------------
    worker_user_agent: str = DEFAULT_WORKER_UA
    """Agent for article-page fetches by the extraction worker."""
    browser_user_agent: str = DEFAULT_BROWSER_UA
    """Full browser agent, used only where a site blocks the worker agent."""
    feed_user_agent: str = DEFAULT_FEED_UA
    """Agent for feed fetches."""
    jina_user_agent: str = DEFAULT_JINA_UA
    """Neutral agent for Jina Reader calls (matches the worker: curl)."""

    # -- Mode R rewrite (2026-11-30, Phase 22: 2026-12-01) ------------
    # Per-cycle caps keep the rewrite step inside the collect
    # chain's time budget. Rewrite-before-publish (Phase 22, owner
    # order 2026-12-01): a fresh commercial-source article is
    # rewritten FIRST and only then published as a full article;
    # it never goes live as an excerpt. The fresh step has no
    # per-source cap and runs before publish; the backfill step
    # (after publish) keeps its per-source cap. Total rewrite
    # budget is still 300 s (fresh 180 s + backfill 120 s). 50
    # parallel workers: threads inside the step, not separate
    # workflow runs — the single-run guard and the shared DB
    # forbid concurrent runs. The binding limit is the providers'
    # pace (Pollinations 1 text call/45 s/IP, GitHub Models 1
    # start/3 s), not CPU. The AI-image cap is 6/cycle: the
    # 45 s pace allows ~6 per 300 s budget (the image-rescue step
    # has its own 2-per-cycle).
    rewrite_enabled: bool = True
    """Master switch for the rewrite step (ANE_REWRITE_ENABLED)."""
    rewrite_max_seconds: float = 300.0
    """Wall-clock budget for the rewrite step in one cycle."""
    rewrite_per_source_per_cycle: int = 5
    """Max rewrite jobs finished per source per cycle (backfill cap)."""
    rewrite_max_workers: int = 50
    """Parallel rewrite worker threads inside one step."""
    rewrite_max_images_per_cycle: int = 6
    """Max AI-generated images per cycle (Pollinations pacing)."""
    rewrite_max_attempts: int = 3
    """Failed rewrite attempts before a job is parked as failed."""
    rewrite_min_width_px: int = 1000
    """Minimum measured width for a rewrite image to ship."""
    rewrite_model: str = "openai/gpt-4o-mini"
    """GitHub Models model id for rewrites."""

    def validate(self) -> None:
        """Raise ValueError on any setting that cannot work. Called by
        load_settings(); also callable directly in tests."""
        checks = [
            ("collection_interval_minutes", self.collection_interval_minutes, 1, None),
            ("max_feeds_per_run", self.max_feeds_per_run, 1, None),
            ("max_new_articles_per_run", self.max_new_articles_per_run, 0, None),
            ("max_new_articles_per_source_per_run",
             self.max_new_articles_per_source_per_run, 0, None),
            ("max_extractions_per_run", self.max_extractions_per_run, 0, None),
            ("max_jina_calls_per_run", self.max_jina_calls_per_run, 0, None),
            ("max_deploys_per_day", self.max_deploys_per_day, 0, 500),
            ("max_publish_per_run", self.max_publish_per_run, 0, None),
            ("max_requests_per_cycle", self.max_requests_per_cycle, 0, None),
            ("fetch_concurrency", self.fetch_concurrency, 1, None),
            ("disk_free_warn_mb", self.disk_free_warn_mb, 0, None),
            ("lease_heartbeat_seconds", self.lease_heartbeat_seconds, 1, None),
            ("hd_min_width", self.hd_min_width, 1, None),
            ("min_word_count", self.min_word_count, 1, None),
            ("max_image_width_px", self.max_image_width_px, 1, None),
            ("image_jpeg_quality", self.image_jpeg_quality, 1, 100),
            ("max_retries", self.max_retries, 0, None),
            ("sqlite_busy_timeout_ms", self.sqlite_busy_timeout_ms, 0, None),
        ]
        for name, value, low, high in checks:
            if low is not None and value < low:
                raise ValueError(f"{name}={value} is below the minimum {low}")
            if high is not None and value > high:
                raise ValueError(f"{name}={value} is above the maximum {high}")
        for name in ("feed_timeout_s", "page_timeout_s", "image_timeout_s",
                     "jina_pacing_s", "jina_backoff_s", "retry_backoff_s"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name}={getattr(self, name)} must be > 0")
        if self.min_seconds_between_requests_per_domain < 0:
            raise ValueError(
                "min_seconds_between_requests_per_domain="
                f"{self.min_seconds_between_requests_per_domain} must be >= 0")
        if self.log_level not in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
            raise ValueError(f"log_level={self.log_level!r} is not a valid level")
        if not self.site_url or "://" not in self.site_url:
            raise ValueError(f"site_url={self.site_url!r} must be an absolute URL")
        if self.site_url.endswith("/"):
            raise ValueError(f"site_url={self.site_url!r} must not end with '/'")


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Build Settings from the environment (``os.environ`` by default).

    Every value has a default, so a bare ``load_settings()`` always works;
    any ``ANE_*`` variable present overrides its default. Raises
    ValueError on a malformed or out-of-range value.
    """
    env = os.environ if env is None else env
    settings = Settings(
        project_name=_get_str(env, "PROJECT_NAME", "USNews7"),
        environment=_get_str(env, "ENVIRONMENT", "development"),
        log_level=_get_str(env, "LOG_LEVEL", "INFO").upper(),
        db_path=_get_path(env, "DB_PATH", PROJECT_ROOT / "data" / "ane.db"),
        data_dir=_get_path(env, "DATA_DIR", PROJECT_ROOT / "data"),
        images_dir=_get_path(env, "IMAGES_DIR", PROJECT_ROOT / "storage" / "images"),
        dist_dir=_get_path(env, "DIST_DIR", PROJECT_ROOT / "dist"),
        collection_interval_minutes=_get_int(env, "COLLECTION_INTERVAL_MINUTES", 15),
        max_feeds_per_run=_get_int(env, "MAX_FEEDS_PER_RUN", 60),
        max_new_articles_per_run=_get_int(env, "MAX_NEW_ARTICLES_PER_RUN", 48),
        max_new_articles_per_source_per_run=_get_int(
            env, "MAX_NEW_ARTICLES_PER_SOURCE_PER_RUN", 12),
        max_extractions_per_run=_get_int(env, "MAX_EXTRACTIONS_PER_RUN", 24),
        max_jina_calls_per_run=_get_int(env, "MAX_JINA_CALLS_PER_RUN", 3),
        max_deploys_per_day=_get_int(env, "MAX_DEPLOYS_PER_DAY", 16),
        max_publish_per_run=_get_int(env, "MAX_PUBLISH_PER_RUN", 48),
        max_requests_per_cycle=_get_int(env, "MAX_REQUESTS_PER_CYCLE", 500),
        min_seconds_between_requests_per_domain=_get_float(
            env, "MIN_SECONDS_BETWEEN_REQUESTS_PER_DOMAIN", 2.0),
        fetch_concurrency=_get_int(env, "FETCH_CONCURRENCY", 8),
        disk_free_warn_mb=_get_int(env, "DISK_FREE_WARN_MB", 500),
        lease_heartbeat_seconds=_get_int(env, "LEASE_HEARTBEAT_SECONDS", 60),
        backups_dir=_get_path(env, "BACKUPS_DIR",
                              PROJECT_ROOT / "data" / "backups"),
        site_url=_get_str(env, "SITE_URL", "https://usnews7.com"),
        hd_min_width=_get_int(env, "HD_MIN_WIDTH", 1130),
        min_word_count=_get_int(env, "MIN_WORD_COUNT", 200),
        max_image_width_px=_get_int(env, "MAX_IMAGE_WIDTH_PX", 1200),
        image_jpeg_quality=_get_int(env, "IMAGE_JPEG_QUALITY", 80),
        feed_timeout_s=_get_float(env, "FEED_TIMEOUT_S", 20.0),
        page_timeout_s=_get_float(env, "PAGE_TIMEOUT_S", 25.0),
        image_timeout_s=_get_float(env, "IMAGE_TIMEOUT_S", 15.0),
        jina_pacing_s=_get_float(env, "JINA_PACING_S", 20.0),
        jina_backoff_s=_get_float(env, "JINA_BACKOFF_S", 90.0),
        max_retries=_get_int(env, "MAX_RETRIES", 3),
        retry_backoff_s=_get_float(env, "RETRY_BACKOFF_S", 5.0),
        sqlite_busy_timeout_ms=_get_int(env, "SQLITE_BUSY_TIMEOUT_MS", 30_000),
        worker_user_agent=_get_str(env, "WORKER_USER_AGENT", DEFAULT_WORKER_UA),
        browser_user_agent=_get_str(env, "BROWSER_USER_AGENT", DEFAULT_BROWSER_UA),
        feed_user_agent=_get_str(env, "FEED_USER_AGENT", DEFAULT_FEED_UA),
        jina_user_agent=_get_str(env, "JINA_USER_AGENT", DEFAULT_JINA_UA),
        rewrite_enabled=_get_bool(env, "REWRITE_ENABLED", True),
        rewrite_max_seconds=_get_float(env, "REWRITE_MAX_SECONDS", 300.0),
        rewrite_per_source_per_cycle=_get_int(
            env, "REWRITE_PER_SOURCE_PER_CYCLE", 5),
        rewrite_max_workers=_get_int(env, "REWRITE_MAX_WORKERS", 50),
        rewrite_max_images_per_cycle=_get_int(
            env, "REWRITE_MAX_IMAGES_PER_CYCLE", 6),
        rewrite_max_attempts=_get_int(env, "REWRITE_MAX_ATTEMPTS", 3),
        rewrite_min_width_px=_get_int(env, "REWRITE_MIN_WIDTH_PX", 1000),
        rewrite_model=_get_str(env, "REWRITE_MODEL", "openai/gpt-4o-mini"),
    )
    settings.validate()
    return settings
