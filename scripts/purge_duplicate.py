#!/usr/bin/env python3
"""Remove duplicate live articles: one page per cluster (#51
CLUSTER-1PAGE, owner order 2026-12-03).

A second published page for the same event is a cannibalisation
failure (live: the Kim pair — identical title published twice,
slugs ``...-treatment-in/`` and ``...-treatment-in-2/`` — and the
Warren Buffett death reports split across World and Business).
The publish gate now refuses a second page for an event, but
the rows already live need removing by hand.

What the script does (in order):

1. **Find** — groups of ``published`` articles that are the same
   event, by bucketing on the grouping keys (identical
   normalised title, or same lead name + event verb — see
   :func:`backend.app.services.fingerprints.event_group_key`)
   and verifying each bucket pairwise with
   :func:`backend.app.services.fingerprints.same_event`
   (48-hour window). Tributes, profiles and analyses of the same
   person do NOT group — they are different angles, not the same
   event report. Within each group the KEEP is the earliest
   published article (then the lowest id); the rest are REMOVEs.
2. **Dry-run (default)** — report only: the groups, the keep,
   the removes, and the 410-vs-301 question left open for the
   owner (see below). Nothing is changed.
3. **Apply with ``--disposition 301``** — delete the REMOVE rows
   from the DB (ORM delete, cascades apply; pending jobs for
   them are cancelled first, as in ``purge_commerce``), rebuild
   the site, verify the removed slugs are absent from
   newsroom.json and BOTH sitemaps and the keep slugs are still
   present, and write a ``_redirects`` fragment mapping each
   removed URL to its keep URL (``/article/<remove>/`` ->
   ``/article/<keep>/ 301``) for the deploy to pick up.
4. **``--disposition 410``** — NOT applied by this script. A 410
   cannot be expressed in a Cloudflare Pages ``_redirects``
   file (301/302/303/307/308 only); it needs a Pages Function,
   which does not exist yet. The script writes the 410 manifest
   (one slug per line) and exits 2, so the choice stays with the
   owner and the implementation stays with the coordinator. The
   rows are left untouched.

Titles are NEVER touched. Article bodies are never touched —
only whole duplicate rows are deleted, and only with an
explicit ``--apply --disposition 301``.

Idempotency: re-running after a partial run finds only what is
left (already-deleted rows are gone). A second run reports 0
groups and rebuilds + verifies the same clean state.

Usage::

    python scripts/purge_duplicate.py --db /tmp/ane-copy.db --dry-run
    python scripts/purge_duplicate.py --db /tmp/ane-copy.db --apply --disposition 301
    python scripts/purge_duplicate.py --db /tmp/ane-copy.db --apply --disposition 410

Safety: the script REFUSES to run against the repo's own
``data/ane.db`` unless the environment variable
``ANE_PURGE_DUPLICATE_ALLOW_PROD=1`` is set. Local runs must use
a COPY of the DB. Exit 0 when the run completes (even when
nothing was left to purge), 1 on a script crash or a failed
post-purge verification, 2 when the production guard refuses or
when ``--disposition 410`` is asked to apply (not implemented).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path

# The script lives in scripts/; the repo root is its parent, and
# the package import path is the repo root.
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from backend.app.config import load_settings  # noqa: E402
from backend.app.database import get_engine, get_session  # noqa: E402
from backend.app.migrate import migrate as run_migrations  # noqa: E402
from backend.app.models import Article, ProcessingJob  # noqa: E402
from backend.app.services.fingerprints import normalize_title  # noqa: E402
from backend.app.sitegen.build import build_site  # noqa: E402

#: Set this in the workflow only. A local run against the repo's
#: own production DB is refused without it.
ALLOW_PROD_ENV = "ANE_PURGE_DUPLICATE_ALLOW_PROD"

#: Delete in batches of this size (one commit per batch).
_BATCH = 100


def _resolve_db(db_arg: Path | None, settings) -> Path:
    """The DB to run against, resolved against the repo root."""
    db_path = db_arg or settings.db_path
    db_path = Path(db_path)
    if not db_path.is_absolute():
        db_path = (REPO_ROOT / db_path).resolve()
    return db_path


def _effective_time(article: Article):
    return (article.original_published_at or article.published_at
            or article.discovered_at)


def find_duplicate_groups(session) -> list[dict]:
    """Groups of published articles that are the same event.

    Bucketed, not pairwise: each published article's grouping
    keys (identical normalised title, and the (lead name, event
    verbs) core key) are computed once, articles sharing a key
    are unioned, and each union is verified pairwise with
    :func:`fingerprints.same_event` (the 48-hour window still
    applies — the same person dying twice a decade apart is
    not one event). Calling :func:`find_same_event` once per
    published row costs ~3.6 s per call on the live DB
    (~40 minutes for the corpus); bucketing finds the same
    groups in seconds. Only the strong reasons
    (``identical_title`` / ``same_event``) group here — a bare
    headline similarity never groups, for the same reason it
    never blocks a publish. Returns a list of::

        {"members": [Article, ...], "keep": Article,
         "remove": [Article, ...], "reasons": [str, ...]}

    with members in publish order (earliest first). Groups of
    one are dropped. No writes."""
    from backend.app.services.fingerprints import (
        event_group_key,
        normalize_title as _norm_title,
    )
    from backend.app.services.fingerprints import (
        same_event as _same_event,
    )
    published = (session.query(Article)
                 .filter(Article.processing_status == "published")
                 .order_by(Article.id.asc()).all())
    parent = list(range(len(published)))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[rb] = ra

    buckets: dict[tuple, list[int]] = {}
    for i, article in enumerate(published):
        title = article.title or ""
        if _norm_title(title):
            buckets.setdefault(("title", _norm_title(title)),
                               []).append(i)
        key = event_group_key(title)
        if key is not None:
            buckets.setdefault(("core", key), []).append(i)
    for members in buckets.values():
        for a_pos in range(len(members)):
            for b_pos in range(a_pos + 1, len(members)):
                i, j = members[a_pos], members[b_pos]
                if _find(i) == _find(j):
                    continue
                a, b = published[i], published[j]
                if _same_event(a.title or "", b.title or "",
                               _effective_time(a), _effective_time(b)):
                    _union(i, j)
    groups: dict[int, list[int]] = {}
    for i in range(len(published)):
        groups.setdefault(_find(i), []).append(i)
    out: list[dict] = []
    for members in groups.values():
        if len(members) < 2:
            continue
        rows = [published[i] for i in members]
        rows.sort(key=lambda a: (_effective_time(a) is None,
                                 _effective_time(a), a.id))
        keep = rows[0]
        remove = rows[1:]
        reasons = set()
        for a in rows:
            for b in rows:
                if a.id == b.id:
                    continue
                if _norm_title(a.title or "") and (
                        _norm_title(a.title or "")
                        == _norm_title(b.title or "")):
                    reasons.add("identical_title")
                elif event_group_key(a.title or "") is not None and (
                        event_group_key(a.title or "")
                        == event_group_key(b.title or "")):
                    reasons.add("same_event")
        out.append({"members": rows, "keep": keep, "remove": remove,
                    "reasons": sorted(reasons)})
    out.sort(key=lambda g: g["keep"].id)
    return out


def _group_report(groups: list[dict]) -> list[dict]:
    """JSON-serialisable group report (no ORM objects)."""
    report = []
    for group in groups:
        report.append({
            "keep": {"id": group["keep"].id,
                     "slug": group["keep"].slug,
                     "title": group["keep"].title,
                     "published_at": str(_effective_time(group["keep"])),
                     "url": group["keep"].published_url},
            "remove": [{"id": a.id, "slug": a.slug, "title": a.title,
                        "published_at": str(_effective_time(a)),
                        "url": a.published_url}
                       for a in group["remove"]],
            "reasons": group["reasons"],
            "identical_title": bool(
                len({normalize_title(a.title or "") for a in
                     group["members"]}) == 1),
        })
    return report


def _delete_batch(session, ids: list[int]) -> int:
    """Delete one batch of articles (ORM delete, cascades apply)."""
    count = 0
    for article_id in ids:
        article = session.get(Article, article_id)
        if article is None:
            continue
        session.delete(article)
        count += 1
    session.commit()
    return count


def purge(session, drop: list[Article]) -> dict:
    """Delete the duplicate articles; cancel their pending jobs
    first (same shape as purge_commerce.purge)."""
    ids = [a.id for a in drop]
    id_set = set(ids)
    cancelled = 0
    if id_set:
        pending = (session.query(ProcessingJob)
                   .filter(ProcessingJob.status.in_(
                       ("pending", "queued", "processing",
                        "retry_scheduled")))
                   .all())
        for job in pending:
            payload = job.payload or {}
            if payload.get("article_id") in id_set:
                job.status = "cancelled"
                cancelled += 1
        session.commit()
    deleted = 0
    for start in range(0, len(ids), _BATCH):
        deleted += _delete_batch(session, ids[start:start + _BATCH])
    return {"deleted": deleted, "jobs_cancelled": cancelled}


def verify_outputs(out_dir: Path, live_json_path: Path | None,
                   removed_slugs: list[str],
                   keep_slugs: list[str]) -> dict:
    """Verify the removed slugs are absent from the rebuilt site
    outputs (newsroom stories, BOTH sitemaps) and the keep slugs
    are still present. Returns the check dict; ``ok`` is False
    when any check fails."""
    newsroom_path = out_dir / "data" / "newsroom.json"
    newsroom = json.loads(newsroom_path.read_text(encoding="utf-8"))
    live_slugs = {s.get("id") for s in newsroom.get("stories") or []}
    sitemap = (out_dir / "sitemap.xml").read_text(encoding="utf-8")
    news_sitemap = (out_dir / "news-sitemap.xml").read_text(
        encoding="utf-8")
    leaked_newsroom = sorted(set(removed_slugs) & live_slugs)
    leaked_sitemap = sorted(s for s in removed_slugs if s in sitemap)
    leaked_news_sitemap = sorted(
        s for s in removed_slugs if s in news_sitemap)
    keep_missing = sorted(s for s in keep_slugs if s not in live_slugs)
    live_leaked: list[str] = []
    if live_json_path is not None and live_json_path.is_file():
        live = json.loads(live_json_path.read_text(encoding="utf-8"))
        live_story_slugs = {s.get("id")
                            for s in live.get("stories") or []}
        live_leaked = sorted(set(removed_slugs) & live_story_slugs)
    ok = (not leaked_newsroom and not leaked_sitemap
          and not leaked_news_sitemap and not keep_missing
          and not live_leaked)
    return {
        "ok": ok,
        "newsroom_stories": len(live_slugs),
        "leaked_newsroom": leaked_newsroom,
        "leaked_sitemap": leaked_sitemap,
        "leaked_news_sitemap": leaked_news_sitemap,
        "keep_missing": keep_missing,
        "live_json_leaked": live_leaked,
    }


def run(db_path: Path, settings, *, dry_run: bool,
        disposition: str | None = None,
        out_dir: Path | None = None,
        live_json_path: Path | None = None,
        redirects_path: Path | None = None,
        manifest_path: Path | None = None,
        exclude_ids: frozenset[int] | None = None) -> dict:
    """Run the duplicate purge. Returns the JSON report.

    ``exclude_ids``: article ids to keep even when the
    fingerprint groups them as duplicates — a human-reviewed
    false positive (e.g. 3942, a fire at a Russian nuclear
    research centre, grouped with a Kharkiv strike because both
    are "Russian + killed" inside the 48-hour window). Excluded
    ids are dropped from their group's remove list; a group left
    with no removals is dropped outright.
    """
    out_dir = out_dir or Path(settings.dist_dir)
    live_json_path = (live_json_path
                      if live_json_path is not None
                      else Path(db_path).parent / "newsroom.json")
    engine = get_engine(settings, db_path=db_path)
    report: dict = {
        "dry_run": dry_run,
        "db": str(db_path),
        "out_dir": str(out_dir),
        "disposition": disposition,
    }
    try:
        with get_session(engine) as session:
            groups = find_duplicate_groups(session)
            if exclude_ids:
                kept = []
                for group in groups:
                    group["remove"] = [
                        a for a in group["remove"]
                        if a.id not in exclude_ids]
                    if group["remove"]:
                        kept.append(group)
                report["excluded_ids"] = sorted(exclude_ids)
                groups = kept
            report["groups"] = _group_report(groups)
            report["group_count"] = len(groups)
            report["remove_total"] = sum(
                len(g["remove"]) for g in groups)
            report["remove_slugs"] = sorted(
                a.slug for g in groups for a in g["remove"])
            report["keep_slugs"] = sorted(
                g["keep"].slug for g in groups)
            if dry_run:
                report["action"] = ("dry-run only, nothing changed; "
                                    "410 vs 301 is an owner decision")
                return report
            if disposition == "410":
                # A 410 needs a Pages Function; _redirects cannot
                # express it. Write the manifest and stop: the
                # rows stay live until the owner picks 410 AND
                # the function exists.
                manifest_path = (manifest_path
                                 or Path(db_path).parent
                                 / "duplicate-410-manifest.txt")
                manifest_path.write_text(
                    "\n".join(report["remove_slugs"]) + "\n",
                    encoding="utf-8")
                report["manifest_path"] = str(manifest_path)
                report["action"] = ("410 requested: manifest written, "
                                    "nothing deleted — a 410 needs a "
                                    "Pages Function, which does not "
                                    "exist yet")
                return report
            drop = [a for g in groups for a in g["remove"]]
            purged = purge(session, drop)
            report.update(purged)
        engine.dispose()
        # Rebuild the site from the purged DB and verify.
        stats = build_site(
            db_path, out_dir, site_url=settings.site_url,
            brand=settings.project_name, settings=settings,
            live_json_path=live_json_path)
        report["site"] = {
            "sitegen_articles": stats["articles"],
            "gate_excluded": stats.get("gate_excluded", []),
        }
        report["verification"] = verify_outputs(
            out_dir, live_json_path, report["remove_slugs"],
            report["keep_slugs"])
        if disposition == "301":
            redirects_path = (redirects_path
                              or Path(db_path).parent
                              / "duplicate-redirects.txt")
            lines = []
            for group in groups:
                keep_url = (f"/article/{group['keep'].slug}/")
                for removed in group["remove"]:
                    lines.append(f"/article/{removed.slug}/ "
                                 f"{keep_url} 301")
            redirects_path.write_text("\n".join(lines) + "\n",
                                      encoding="utf-8")
            report["redirects_path"] = str(redirects_path)
            report["redirects"] = lines
        return report
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description="Remove duplicate live articles: one page per "
                    "cluster (#51). Titles and bodies are never "
                    "touched — whole duplicate rows are deleted, "
                    "only with --apply --disposition 301.")
    parser.add_argument("--db", type=Path, default=None,
                        help="SQLite DB path (default: ANE_DB_PATH / "
                             "data/ane.db)")
    parser.add_argument("--dry-run", action="store_true",
                        help="report only; change nothing (default)")
    parser.add_argument("--apply", action="store_true",
                        help="actually delete the REMOVE rows")
    parser.add_argument("--disposition", choices=("301", "410"),
                        default=None,
                        help="what happens to a removed URL: 301 to "
                             "its keep URL (applies), or 410 "
                             "(manifest only, never applies here)")
    parser.add_argument("--out-dir", type=Path, default=None,
                        help="site output dir for the rebuild "
                             "(default: settings.dist_dir)")
    parser.add_argument("--live-json-path", type=Path, default=None,
                        help="live fast-path newsroom.json path "
                             "(default: newsroom.json next to the DB)")
    parser.add_argument("--redirects-path", type=Path, default=None,
                        help="where to write the 301 _redirects "
                             "fragment (default: duplicate-redirects"
                             ".txt next to the DB)")
    parser.add_argument("--manifest-path", type=Path, default=None,
                        help="where to write the 410 manifest "
                             "(default: duplicate-410-manifest.txt "
                             "next to the DB)")
    parser.add_argument("--exclude-ids", type=str, default="",
                        help="comma-separated article ids to KEEP even "
                             "when grouped as duplicates (human-reviewed "
                             "false positives, e.g. 3942)")
    args = parser.parse_args(argv)
    settings = load_settings()
    db_path = _resolve_db(args.db, settings)
    if (db_path.resolve() == (REPO_ROOT / "data" / "ane.db").resolve()
            and os.environ.get(ALLOW_PROD_ENV) != "1"):
        print(f"purge_duplicate: refusing to run against the repo's "
              f"own data/ane.db without {ALLOW_PROD_ENV}=1 "
              f"(run against a COPY of the DB)",
              file=sys.stderr)
        return 2
    if not db_path.is_file():
        print(f"purge_duplicate: no such DB file: {db_path}",
              file=sys.stderr)
        return 1
    dry_run = not args.apply
    if args.apply and args.disposition is None:
        print("purge_duplicate: --apply needs --disposition 301 "
              "or 410 (410 writes a manifest and deletes nothing)",
              file=sys.stderr)
        return 2
    if args.apply and args.disposition == "410":
        print("purge_duplicate: --disposition 410 cannot apply — "
              "a 410 needs a Pages Function, which does not exist "
              "yet; writing the manifest only",
              file=sys.stderr)
    run_migrations(db_path)
    exclude_ids = frozenset(
        int(x) for x in args.exclude_ids.split(",") if x.strip())
    try:
        report = run(db_path, settings, dry_run=dry_run,
                     disposition=args.disposition,
                     out_dir=args.out_dir,
                     live_json_path=args.live_json_path,
                     redirects_path=args.redirects_path,
                     manifest_path=args.manifest_path,
                     exclude_ids=exclude_ids or None)
    except Exception as exc:  # noqa: BLE001 - crash is exit 1
        print(f"purge_duplicate: crashed: {exc!r}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, sort_keys=True, default=str))
    if args.apply and args.disposition == "410":
        return 2
    if (not dry_run
            and not report.get("verification", {}).get("ok", False)):
        print("purge_duplicate: post-purge verification FAILED",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
