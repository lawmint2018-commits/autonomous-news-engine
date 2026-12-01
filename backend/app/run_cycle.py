"""One full collection cycle (Phase 9, spec sections 8-9).

The single local entry point for a complete run of the pipeline,
used by the 15-minute GitHub Actions workflow (``collect.yml``) and
by local/manual runs. It wires together the pieces built in earlier
phases — it does not reimplement any of them:

1. **Migrations** — ``backend.app.migrate.migrate`` (idempotent).
2. **Monitor** — Phase 3 ``feed_monitor.run_cycle``: fetch due feeds,
   discover new articles, enqueue ``extract`` jobs. Bounded by
   ``settings.max_feeds_per_run`` (``--max-feeds`` overrides).
3. **Jobs** — Phase 7 ``run_jobs.run_worker``: recover stuck jobs,
   claim and run ``extract`` jobs. Bounded by ``settings``
   ``max_extractions_per_run`` (``--max-jobs``) and 240 s
   (``--max-seconds``).
4. **Rewrite-fresh** — Phase 22 ``rewrite_worker.run_rewrite_step``:
   rewrite fresh extracted Mode B big-four articles BEFORE they
   publish (50 workers, newest first, no per-source cap, 150 s
   budget, pace cap 3 — Phase 25, owner order 2026-12-01:
   10-minute sync bar), so they go live as full articles, never
   as excerpts. A fresh article whose rewrite fails waits in queue
   for the next cycle.
5. **Publish** — Phase 8 ``publish_ready.publish_ready``: publish
   ``extracted`` articles. Bounded by ``settings.max_publish_per_run``
   (``--limit``). A big-four Mode B article whose rewrite is not
   done is HELD (``held_for_rewrite``), never published as an
   excerpt; Mode A still publishes immediately. Articles older
   than the newest-only cutoff are refused (``too_old``).
5b. **Retire** — Mode C summaries leave the published set, and
   articles older than the newest-only cutoff are rejected
   (``retire_old_articles``), so the site stays newest-only and
   the backlog cannot re-accumulate.
5c. **Image rescue** — extracted Mode A articles whose only
   blocker is a missing stored HD image get one from the real-photo
   image chain (Commons, then Openverse).
6. **Sitegen** — Phase 8 ``sitegen.build.build_site``: regenerate
   ``dist/`` from the published articles.

Isolation rule: **a failure in one step never stops the later
steps.** Each step runs in its own ``try/except``; a failure is
recorded in the summary (``steps[<name>].status == "failed"`` with
the error), written as a ``system_logs`` row (component
``run_cycle``, level ``ERROR``), and the cycle continues with the
next step. The process exit code stays 0 in that case — the failure
is data, visible in ``data/last_cycle.json`` and in the logs, not a
crashed run.

Exit codes: **0** = the cycle ran (even with step failures or zero
new articles). **1** = the cycle itself could not start: migrations
failed, the settings are invalid, or the database could not be
opened at all.

``--dry-run`` fetches and parses feeds but writes nothing to the
database (the monitor's dry-run mode). The jobs and publish steps
are inherently writes, so in dry-run mode they are skipped (recorded
as ``skipped: "dry_run"``); sitegen still runs — it only reads the
database and writes ``dist/``.

Usage::

    python -m backend.app.run_cycle --db <path> [--dry-run]
        [--skip-monitor] [--skip-jobs] [--skip-publish] [--skip-sitegen]
        [--max-feeds N] [--max-jobs N] [--max-seconds S] [--limit N]

The summary is printed as JSON on stdout and written to
``<db-parent>/last_cycle.json`` (``data/last_cycle.json`` for the
production ``data/ane.db``)::

    {"started_at": ..., "finished_at": ..., "sources_checked": ...,
     "sources_ok": ..., "sources_failed": ..., "discovered": ...,
     "extracted": ..., "published": ..., "refused": ...,
     "jobs_failed": ..., "duration_s": ..., "steps": {...},
     "errors": {...}, "dry_run": false, "migrations_applied": [...]}
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from backend.app.config import Settings, load_settings
from backend.app.database import get_engine, get_session
from backend.app.migrate import migrate as run_migrations
from backend.app.models import Article, SystemLog
from backend.app.services import feed_monitor as feed_monitor_mod
from backend.app.services.monitoring import health_check
from backend.app.services.perf import cleanup_temp, storage_status
from backend.app.sitegen import build as sitegen_mod
from backend.app.workers import publish_ready as publish_ready_mod
from backend.app.workers import run_jobs as run_jobs_mod

#: Wall-clock budget for the jobs step (seconds). Matches the Phase 7
#: worker default: inside the ~4-minute Actions budget with room for
#: the monitor before it and publish/sitegen after it.
DEFAULT_MAX_SECONDS = 240.0

#: Rewrite budget (Phase 25, owner order 2026-12-01: 10-minute sync
#: bar): the fresh rewrite-before-publish step gets 150 s — the
#: whole cycle is ~3 minutes, so the chain cadence is ~6 minutes
#: instead of ~10. The pace cap follows from the budget
#: (``_pace_cap``): 150 s -> cap 3. Same Pollinations 45 s/call
#: pace (the binding limit); fewer jobs per cycle, but the
#: freshest 3 always go first (pure newest-first, no round-robin),
#: and the hourly throughput is unchanged because the cadence
#: doubles (3/cycle x ~10 cycles/hour ~= 5/cycle x 6 cycles/hour).
#: The old-page backfill stays removed (Phase 24).
REWRITE_FRESH_MAX_SECONDS = 150.0


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _log_db(engine, level: str, message: str,
            context: dict | None = None) -> None:
    """Best-effort ``system_logs`` row (component ``run_cycle``).

    Never raises: if the database is unusable the cycle is already
    failing, and a logging failure must not mask the real error.
    """
    try:
        with get_session(engine) as session:
            session.add(SystemLog(level=level, component="run_cycle",
                                  message=message, context=context or {}))
    except Exception:
        pass


def run_full_cycle(db_path: Path, settings: Settings, *,
                   dry_run: bool = False,
                   skip_monitor: bool = False,
                   skip_jobs: bool = False,
                   skip_publish: bool = False,
                   skip_sitegen: bool = False,
                   max_feeds: int | None = None,
                   max_jobs: int | None = None,
                   max_seconds: float | None = None,
                   publish_limit: int | None = None) -> dict:
    """Run one full cycle. Returns the summary dict.

    Raises only when the cycle itself cannot start (migrations fail
    or the database cannot be opened); step failures are recorded in
    the summary and the cycle continues.
    """
    started = time.monotonic()
    started_at = _utcnow_iso()
    if max_feeds is not None:
        settings = replace(settings, max_feeds_per_run=max_feeds)
    summary: dict = {
        "started_at": started_at,
        "finished_at": None,
        "dry_run": dry_run,
        "sources_checked": 0,
        "sources_ok": 0,
        "sources_failed": 0,
        "discovered": 0,
        "extracted": 0,
        "published": 0,
        "retired": 0,
        "rewritten": 0,
        "rewritten_fresh": 0,
        "refused": 0,
        "jobs_failed": 0,
        "duration_s": 0.0,
        "migrations_applied": [],
        "steps": {},
        "errors": {},
    }

    # Step 0 — migrations. This is the only fatal step: without a
    # usable schema nothing else can run.
    applied = run_migrations(db_path)
    summary["migrations_applied"] = applied

    engine = get_engine(settings, db_path=db_path)
    out_dir = settings.dist_dir
    try:
        # Step 1 — monitor (Phase 3).
        if skip_monitor:
            summary["steps"]["monitor"] = {"status": "skipped"}
        else:
            try:
                mon = feed_monitor_mod.run_cycle(
                    engine=engine, settings=settings, dry_run=dry_run)
                summary["sources_checked"] = mon["sources_checked"]
                summary["sources_ok"] = mon["sources_ok"]
                summary["sources_failed"] = mon["sources_failed"]
                summary["discovered"] = mon["articles_new"]
                summary["steps"]["monitor"] = {
                    "status": "ok",
                    "sources_checked": mon["sources_checked"],
                    "sources_ok": mon["sources_ok"],
                    "sources_failed": mon["sources_failed"],
                    "discovered": mon["articles_new"],
                    "jobs_enqueued": mon["jobs_enqueued"],
                }
            except Exception as exc:  # noqa: BLE001 - isolation rule
                summary["steps"]["monitor"] = {"status": "failed",
                                               "error": repr(exc)}
                summary["errors"]["monitor"] = repr(exc)
                _log_db(engine, "ERROR",
                        f"run_cycle: monitor step failed: {exc!r}",
                        {"step": "monitor", "error": repr(exc)})

        # Step 2 — jobs (Phase 7). In dry-run mode this step is a
        # write by definition, so it is skipped, not faked.
        if skip_jobs or dry_run:
            summary["steps"]["jobs"] = {
                "status": "skipped",
                "reason": "dry_run" if dry_run else "flag"}
        else:
            try:
                worker_id = f"run_cycle-{os.getpid()}"
                jobs = run_jobs_mod.run_worker(
                    engine, settings, worker_id,
                    max_jobs=(max_jobs if max_jobs is not None
                              else settings.max_extractions_per_run),
                    max_seconds=(max_seconds if max_seconds is not None
                                 else DEFAULT_MAX_SECONDS))
                summary["extracted"] = jobs["completed"]
                summary["jobs_failed"] = jobs["failed"]
                summary["steps"]["jobs"] = {
                    "status": "ok",
                    "claimed": jobs["claimed"],
                    "completed": jobs["completed"],
                    "failed": jobs["failed"],
                    "recovered": jobs["recovered"],
                }
            except Exception as exc:  # noqa: BLE001 - isolation rule
                summary["steps"]["jobs"] = {"status": "failed",
                                            "error": repr(exc)}
                summary["errors"]["jobs"] = repr(exc)
                _log_db(engine, "ERROR",
                        f"run_cycle: jobs step failed: {exc!r}",
                        {"step": "jobs", "error": repr(exc)})

        # Shared rewrite image state (Phase 22): one lock for the
        # whole cycle, so parallel workers never fire two Openverse
        # searches at once (anonymous tier 20/min).
        rewrite_image_state = {"image_lock": threading.Lock()}

        # Step 2.5 — rewrite-fresh (Phase 22, owner order
        # 2026-12-01). Rewrite BEFORE publish: fresh extracted
        # Mode B big-four articles are rewritten first (50
        # workers, newest first, no per-source cap, 150 s budget,
        # pace cap 3 — Phase 25, 10-minute sync bar) and only then
        # published as full articles by Step 3. A fresh article
        # whose rewrite fails waits in queue for the next cycle — it
        # never goes live as a 1–2 line excerpt. Also a write:
        # skipped in dry-run (same gate as publish).
        if skip_publish or dry_run:
            summary["steps"]["rewrite_fresh"] = {
                "status": "skipped",
                "reason": "dry_run" if dry_run else "flag"}
        else:
            try:
                from backend.app.services.rewrite_worker import (
                    run_rewrite_step)
                rwf = run_rewrite_step(
                    engine, settings,
                    max_seconds=REWRITE_FRESH_MAX_SECONDS,
                    state=rewrite_image_state)
                summary["rewritten_fresh"] = rwf["done"]
                summary["steps"]["rewrite_fresh"] = {
                    "status": "ok",
                    "attempted": rwf["attempted"],
                    "done": rwf["done"],
                    "failed": rwf["failed"],
                    "image_pending": rwf["image_pending"],
                    "pace_cap": rwf.get("pace_cap"),
                    "pace_capped": rwf.get("pace_capped", 0),
                    "by_kind": rwf["by_kind"],
                    "by_source": rwf["by_source"],
                    "errors": rwf["errors"][:5],
                    "duration_s": rwf.get("duration_s"),
                    # Per-job wall time: the speed evidence for the
                    # owner's ~10-minute feed-to-live bar.
                    "max_job_s": rwf.get("max_job_s"),
                    "job_durations_s": rwf.get("job_durations_s"),
                }
            except Exception as exc:  # noqa: BLE001 - isolation rule
                summary["steps"]["rewrite_fresh"] = {
                    "status": "failed", "error": repr(exc)}
                summary["errors"]["rewrite_fresh"] = repr(exc)
                _log_db(engine, "ERROR",
                        f"run_cycle: rewrite-fresh step failed: {exc!r}",
                        {"step": "rewrite_fresh", "error": repr(exc)})

        # Step 3 — publish (Phase 8). Also a write: skipped in dry-run.
        if skip_publish or dry_run:
            summary["steps"]["publish"] = {
                "status": "skipped",
                "reason": "dry_run" if dry_run else "flag"}
        else:
            try:
                pub = publish_ready_mod.publish_ready(
                    db_path, out_dir,
                    limit=(publish_limit if publish_limit is not None
                           else settings.max_publish_per_run),
                    site_url=settings.site_url, settings=settings)
                summary["published"] = pub["published"]
                summary["refused"] = pub["refused"]
                summary["steps"]["publish"] = {
                    "status": "ok",
                    "published": pub["published"],
                    "refused": pub["refused"],
                    "failed": pub["failed"],
                    "skipped_no_image": pub["skipped_no_image"],
                    "held_for_rewrite": pub.get("held_for_rewrite", 0),
                }
            except Exception as exc:  # noqa: BLE001 - isolation rule
                summary["steps"]["publish"] = {"status": "failed",
                                               "error": repr(exc)}
                summary["errors"]["publish"] = repr(exc)
                _log_db(engine, "ERROR",
                        f"run_cycle: publish step failed: {exc!r}",
                        {"step": "publish", "error": repr(exc)})

        # Step 3.5 — retire summaries (owner decision 2026-11-30).
        # After publishing, before sitegen: once the verbatim pool
        # is verified publishing, published Mode C summaries leave
        # the published set (back to review as extracted; the gate
        # refuses Mode C, so they cannot be re-published). The
        # records are kept, nothing is deleted. Runs in the same
        # cycle as the new Mode A publishing, so the site never goes
        # empty in a deployed state — sitegen runs after this step.
        # Also a write: skipped in dry-run.
        if skip_publish or dry_run:
            summary["steps"]["retire"] = {
                "status": "skipped",
                "reason": "dry_run" if dry_run else "flag"}
            summary["retired"] = 0
        else:
            try:
                from backend.app.services.publishing_engine import (
                    retire_summaries)
                with get_session(engine) as session:
                    ret = retire_summaries(session, settings)
                    session.commit()
                summary["retired"] = ret["retired"]
                summary["steps"]["retire"] = {
                    "status": "ok",
                    "retired": ret["retired"],
                    "gated": ret["gated"],
                    "reason": ret.get("reason"),
                }
            except Exception as exc:  # noqa: BLE001 - isolation rule
                summary["retired"] = 0
                summary["steps"]["retire"] = {
                    "status": "failed", "error": repr(exc)}
                summary["errors"]["retire"] = repr(exc)
                _log_db(engine, "ERROR",
                        f"run_cycle: retire step failed: {exc!r}",
                        {"step": "retire", "error": repr(exc)})

        # Step 3.5b — retire old articles (newest-only rule, owner
        # order 2026-12-01). Published articles older than the
        # cutoff are rejected (terminal) and extracted ones waiting
        # in the queue are rejected too, so the backlog cannot
        # re-accumulate. Normally finds nothing (the one-time purge
        # removed them all); a hit here is loud in the summary.
        # Also a write: skipped in dry-run.
        if skip_publish or dry_run:
            summary["steps"]["retire_old"] = {
                "status": "skipped",
                "reason": "dry_run" if dry_run else "flag"}
            summary["retired_old"] = 0
            summary["retired_extracted"] = 0
        else:
            try:
                from backend.app.services.publishing_engine import (
                    retire_old_articles)
                with get_session(engine) as session:
                    ret_old = retire_old_articles(session)
                    session.commit()
                summary["retired_old"] = ret_old["retired_old"]
                summary["retired_extracted"] = ret_old["retired_extracted"]
                summary["steps"]["retire_old"] = {
                    "status": "ok",
                    "retired_old": ret_old["retired_old"],
                    "retired_extracted": ret_old["retired_extracted"],
                    "slugs": ret_old["slugs"][:10],
                }
            except Exception as exc:  # noqa: BLE001 - isolation rule
                summary["retired_old"] = 0
                summary["retired_extracted"] = 0
                summary["steps"]["retire_old"] = {
                    "status": "failed", "error": repr(exc)}
                summary["errors"]["retire_old"] = repr(exc)
                _log_db(engine, "ERROR",
                        f"run_cycle: retire_old step failed: {exc!r}",
                        {"step": "retire_old", "error": repr(exc)})

        # Step 3.7 — image rescue (2026-11-30). Extracted Mode A
        # articles whose only blocker is a missing stored HD image
        # get one from the rewrite image chain (Commons photo, else
        # Openverse real photo), so they can publish in a later
        # cycle instead of being refused every cycle and clogging
        # the publish queue. A failure here is recorded, never
        # fatal, and sitegen still runs after it.
        if skip_publish or dry_run:
            summary["steps"]["image_rescue"] = {
                "status": "skipped",
                "reason": "dry_run" if dry_run else "flag"}
            summary["image_rescued"] = 0
        else:
            try:
                from backend.app.services.image_rescue import (
                    run_image_rescue_step)
                res = run_image_rescue_step(engine, settings)
                summary["image_rescued"] = res["rescued"]
                summary["steps"]["image_rescue"] = {
                    "status": "ok",
                    "attempted": res["attempted"],
                    "rescued": res["rescued"],
                    "failed": res["failed"],
                    "errors": res["errors"][:5],
                }
            except Exception as exc:  # noqa: BLE001 - isolation rule
                summary["image_rescued"] = 0
                summary["steps"]["image_rescue"] = {
                    "status": "failed", "error": repr(exc)}
                summary["errors"]["image_rescue"] = repr(exc)
                _log_db(engine, "ERROR",
                        f"run_cycle: image_rescue step failed: {exc!r}",
                        {"step": "image_rescue", "error": repr(exc)})

        # Step 4 — sitegen (Phase 8). Reads the DB, writes dist/ only;
        # safe to run even in dry-run mode. Also writes the live
        # (fast-path) newsroom to data/newsroom.json next to the DB,
        # so a Mode B story published in this cycle reaches the repo
        # (and the frontend's raw-GitHub fetch) without waiting for
        # the next batched Pages deploy. The collect workflow commits
        # data/, so the live file lands in the same cycle.
        if skip_sitegen:
            summary["steps"]["sitegen"] = {"status": "skipped"}
        else:
            try:
                stats = sitegen_mod.build_site(
                    db_path, out_dir, site_url=settings.site_url,
                    brand=settings.project_name, settings=settings,
                    live_json_path=Path(db_path).parent / "newsroom.json")
                summary["steps"]["sitegen"] = {
                    "status": "ok",
                    "articles": stats["articles"],
                    "pages": stats["pages"],
                    "gate_excluded": stats.get("gate_excluded", []),
                }
            except Exception as exc:  # noqa: BLE001 - isolation rule
                summary["steps"]["sitegen"] = {"status": "failed",
                                               "error": repr(exc)}
                summary["errors"]["sitegen"] = repr(exc)
                _log_db(engine, "ERROR",
                        f"run_cycle: sitegen step failed: {exc!r}",
                        {"step": "sitegen", "error": repr(exc)})

        # Latency evidence (owner bar: a story live within ~10 min
        # of feed publication): age of the newest published story
        # at the end of this cycle, measured from its source-stated
        # publication time. Best-effort; a failure here never fails
        # the cycle.
        try:
            with get_session(engine) as session:
                newest = (session.query(Article.original_published_at)
                          .filter(
                              Article.processing_status == "published",
                              Article.original_published_at.is_not(None))
                          .order_by(Article.original_published_at.desc())
                          .first())
            if newest and newest[0]:
                pub = newest[0]
                if pub.tzinfo is None:
                    pub = pub.replace(tzinfo=timezone.utc)
                summary["newest_story_latency_s"] = round(
                    (datetime.now(timezone.utc) - pub).total_seconds(), 1)
        except Exception:
            pass

        # Step 5 — Phase 11: storage + health + temp cleanup. This
        # block is best-effort and never fails the cycle: a failure
        # here is recorded in the summary, not raised. The health
        # check is computed with this cycle's own finish time (the
        # cycle record is written after this function returns, so
        # reading last_cycle.json here would be one cycle stale).
        try:
            storage = storage_status(db_path, settings=settings)
            summary["storage"] = storage
            if not storage["ok"]:
                summary.setdefault("warnings", []).append(
                    f"disk free {storage['disk_free_mb']} MB below "
                    f"{storage['disk_free_warn_mb']} MB")
                _log_db(engine, "WARNING",
                        f"run_cycle: disk free "
                        f"{storage['disk_free_mb']} MB below "
                        f"{storage['disk_free_warn_mb']} MB",
                        {"step": "storage", "storage": storage})
            else:
                _log_db(engine, "INFO",
                        f"run_cycle: storage ok "
                        f"(db {storage['db_size_mb']} MB, images "
                        f"{storage['images_size_mb']} MB, disk free "
                        f"{storage['disk_free_mb']} MB)",
                        {"step": "storage", "storage": storage})
            summary["temp_cleaned"] = cleanup_temp(
                settings.images_dir.parent)
            health = health_check(
                db_path, settings=settings,
                last_cycle_at=_utcnow_iso())
            summary["health"] = health
            health_path = Path(db_path).parent / "health.json"
            health_path.parent.mkdir(parents=True, exist_ok=True)
            health_path.write_text(
                json.dumps(health, indent=2, sort_keys=True) + "\n",
                encoding="utf-8")
            summary["health_path"] = str(health_path)
        except Exception as exc:  # noqa: BLE001 - health must not fail the cycle
            summary["health_error"] = repr(exc)
            _log_db(engine, "ERROR",
                    f"run_cycle: health/storage step failed: {exc!r}",
                    {"step": "health", "error": repr(exc)})
    finally:
        engine.dispose()

    summary["finished_at"] = _utcnow_iso()
    summary["duration_s"] = round(time.monotonic() - started, 3)
    return summary


def write_last_cycle(db_path: Path, summary: dict) -> Path:
    """Write the cycle summary to ``<db-parent>/last_cycle.json``.

    For the production database that is ``data/last_cycle.json``; for
    a test database it lands next to that database. Returns the path
    written.
    """
    path = Path(db_path).parent / "last_cycle.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    """CLI entry point (see the module docstring).

    Exit 0 = the cycle ran (step failures recorded, not crashes).
    Exit 1 = the cycle could not start (migrations / DB unusable).
    """
    parser = argparse.ArgumentParser(
        description="Run one full collection cycle: monitor, jobs, "
                    "publish, sitegen (Phase 9).")
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite DB path (default: ANE_DB_PATH / "
                             "data/ane.db)")
    parser.add_argument("--dry-run", action="store_true",
                        help="monitor fetches/parses only; jobs and "
                             "publish steps are skipped (they are writes)")
    parser.add_argument("--skip-monitor", action="store_true",
                        help="skip the feed-monitor step")
    parser.add_argument("--skip-jobs", action="store_true",
                        help="skip the job-worker step")
    parser.add_argument("--skip-publish", action="store_true",
                        help="skip the publish step")
    parser.add_argument("--skip-sitegen", action="store_true",
                        help="skip the site-regeneration step")
    parser.add_argument("--max-feeds", type=int, default=None,
                        help="override settings.max_feeds_per_run")
    parser.add_argument("--max-jobs", type=int, default=None,
                        help="override settings.max_extractions_per_run")
    parser.add_argument("--max-seconds", type=float, default=None,
                        help="wall-clock budget for the jobs step "
                             f"(default {DEFAULT_MAX_SECONDS})")
    parser.add_argument("--limit", type=int, default=None,
                        help="override settings.max_publish_per_run")
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
    except Exception as exc:
        print(f"run_cycle: cannot start: invalid settings: {exc!r}",
              file=sys.stderr)
        return 1
    db_path = args.db or settings.db_path
    try:
        summary = run_full_cycle(
            db_path, settings, dry_run=args.dry_run,
            skip_monitor=args.skip_monitor, skip_jobs=args.skip_jobs,
            skip_publish=args.skip_publish, skip_sitegen=args.skip_sitegen,
            max_feeds=args.max_feeds, max_jobs=args.max_jobs,
            max_seconds=args.max_seconds, publish_limit=args.limit)
    except Exception as exc:  # noqa: BLE001 - cycle could not start
        print(f"run_cycle: cycle could not start: {exc!r}", file=sys.stderr)
        return 1
    try:
        written = write_last_cycle(db_path, summary)
    except Exception as exc:  # noqa: BLE001 - summary write is best-effort
        print(f"run_cycle: warning: could not write last_cycle.json: "
              f"{exc!r}", file=sys.stderr)
        written = None
    print(json.dumps(summary, indent=2, sort_keys=True))
    if written is not None:
        print(f"run_cycle: summary written to {written}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
