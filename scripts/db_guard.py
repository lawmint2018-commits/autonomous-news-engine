#!/usr/bin/env python3
"""DB-size guard for the versioned SQLite database (data/ane.db).

Root cause this guards against: the repo IS the datastore, so every
collect/opinion run commits ``data/ane.db`` back to GitHub. GitHub
rejects any single file over 100 MiB. At ~99.91 MiB the collect
commit-back push started being rejected and fresh news stalled
(2026-12-18) while opinions (small inserts, no growth spurt) kept
publishing. This guard runs after the cycle, before the commit step,
in both commit-back workflows.

Behaviour:

* At or under ``--max-mib`` (default 92 MiB, leaving headroom under
  GitHub's 100 MiB limit): print the size and exit 0. No prunes run,
  so quiet cycles produce no churn in the binary DB.
* Over the threshold: prune, in ONE transaction, only rows that are
  safe to lose, then VACUUM and verify with ``integrity_check``:

  - ``system_logs`` / ``source_checks`` / ``processing_attempts`` /
    ``publication_logs`` older than 7 days (date column picked per
    table from what actually exists: ``checked_at`` for
    source_checks, ``started_at`` for processing_attempts — it has
    no ``created_at`` — ``created_at`` for the other two).
  - ``processing_jobs`` in ``failed`` / ``cancelled`` older than
    3 days (by ``completed_at``, falling back to ``created_at``),
    with their ``processing_attempts``.
  - ``article_versions``: keep only the highest ``version_number``
    per article.
  - ``articles.extraction_evidence`` set to NULL where published
    (audit trail for a gate already passed).
  - ``articles.body_text`` set to NULL where the shipped text is the
    rewrite: ``rewrite_status='done'`` AND
    ``processing_status='published'`` AND a non-empty
    ``rewrite_text`` AND ``content_mode`` in ('B', 'R'). NOTE the
    real schema (backend/app/models.py, migration 0009): there is
    no ``content_mode='R'`` value — CHECK allows only 'A'/'B'/'C',
    and "Mode R" is a published Mode B article whose rewrite is
    done (sitegen computes effective mode 'R' from exactly that).
    Matching only 'R' would prune nothing. Mode A bodies (public
    domain full text, shipped as-is) are never nulled.
  - ``articles`` in ``rejected`` / ``failed`` discovered more than
    7 days ago, with dependent rows deleted explicitly first
    (article_versions, article_metadata, article_images,
    article_tags, story_articles, publication_logs, and
    processing_jobs — by ``article_id`` column if one exists, else
    by the ``article_id`` inside the JSON ``payload``, which is how
    the real schema references articles). Explicit deletes mean the
    guard does not depend on ON DELETE CASCADE being declared,
    though ``PRAGMA foreign_keys=ON`` is set regardless.

* Still over the threshold after pruning: print WARNING and exit 0.
  The commit must still be attempted — a loud warning in the run log
  beats silently dropping a cycle. Exit 1 only on a real error
  (missing file, SQL failure, integrity_check not ok); the prune
  transaction rolls back on any error, so the DB is never left
  half-pruned.

WAL: the app runs SQLite in WAL mode and ``data/*.db-wal`` is
git-ignored, so the guard checkpoints (TRUNCATE) before measuring —
the size that matters is the main file GitHub will receive, and any
un-checkpointed cycle writes must be folded into it before commit.

Stdlib only (sqlite3), so it runs on the bare runner python.

Usage::

    python scripts/db_guard.py --db data/ane.db [--max-mib 92]
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

MIB = 1024 * 1024

# Log-like tables pruned after 7 days, with date-column candidates in
# priority order (first one present in the table wins).
LOG_TABLES: dict[str, tuple[str, ...]] = {
    "system_logs": ("created_at",),
    "source_checks": ("checked_at", "created_at"),
    "processing_attempts": ("started_at", "created_at", "completed_at"),
    "publication_logs": ("created_at",),
}

# Tables holding rows that reference articles.id via an article_id
# column; deleted explicitly before their rejected/failed articles.
ARTICLE_DEPENDENTS = (
    "article_versions",
    "article_metadata",
    "article_images",
    "article_tags",
    "story_articles",
    "publication_logs",
)


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _pick(columns: set[str], candidates: tuple[str, ...]) -> str | None:
    for candidate in candidates:
        if candidate in columns:
            return candidate
    return None


def _delete(conn: sqlite3.Connection, counts: dict[str, int],
            label: str, sql: str, params: tuple = ()) -> None:
    cursor = conn.execute(sql, params)
    counts[label] = counts.get(label, 0) + max(cursor.rowcount, 0)


def prune(conn: sqlite3.Connection) -> dict[str, int]:
    """Run every prune inside the caller's transaction.

    Returns per-table/label row counts (deleted or nulled).
    Tables/columns that do not exist are skipped, never assumed.
    """
    counts: dict[str, int] = {}
    tables = _tables(conn)
    columns = {t: _columns(conn, t) for t in tables}

    # 1. Old log rows (> 7 days). Timestamps are naive-UTC strings
    #    ('YYYY-MM-DD HH:MM:SS[.ffffff]'), so lexical comparison
    #    against datetime('now', ...) is correct.
    for table, candidates in LOG_TABLES.items():
        if table not in tables:
            continue
        date_col = _pick(columns[table], candidates)
        if date_col is None:
            continue
        _delete(conn, counts, table,
                f"DELETE FROM {table} "
                f"WHERE {date_col} < datetime('now', '-7 days')")

    # 2. Terminal failed/cancelled jobs (> 3 days), attempts first so
    #    the count is honest even where CASCADE would have taken them.
    if "processing_jobs" in tables and "status" in columns["processing_jobs"]:
        job_cols = columns["processing_jobs"]
        if "completed_at" in job_cols and "created_at" in job_cols:
            age_expr = "COALESCE(completed_at, created_at)"
        else:
            age_expr = _pick(job_cols, ("completed_at", "created_at"))
        if age_expr is not None:
            doomed = ("SELECT id FROM processing_jobs "
                      "WHERE status IN ('failed', 'cancelled') "
                      f"AND {age_expr} < datetime('now', '-3 days')")
            if ("processing_attempts" in tables
                    and "job_id" in columns["processing_attempts"]):
                _delete(conn, counts, "processing_attempts",
                        "DELETE FROM processing_attempts "
                        f"WHERE job_id IN ({doomed})")
            _delete(conn, counts, "processing_jobs",
                    "DELETE FROM processing_jobs "
                    "WHERE status IN ('failed', 'cancelled') "
                    f"AND {age_expr} < datetime('now', '-3 days')")

    # 3. Article versions: keep only the newest version per article.
    if "article_versions" in tables and {
            "article_id", "version_number"} <= columns["article_versions"]:
        _delete(conn, counts, "article_versions",
                "DELETE FROM article_versions WHERE EXISTS ("
                "  SELECT 1 FROM article_versions newer"
                "  WHERE newer.article_id = article_versions.article_id"
                "    AND newer.version_number >"
                "        article_versions.version_number)")

    # 4 + 5. Article column nulling and rejected/failed deletion.
    if "articles" in tables:
        art = columns["articles"]

        if {"extraction_evidence", "processing_status"} <= art:
            _delete(conn, counts, "articles.extraction_evidence_nulled",
                    "UPDATE articles SET extraction_evidence = NULL "
                    "WHERE processing_status = 'published' "
                    "AND extraction_evidence IS NOT NULL")

        # Shipped text is rewrite_text; body_text is the commercial
        # source text. Require a non-empty rewrite so a published
        # row can never be left with no text at all. Mode A excluded.
        if {"body_text", "rewrite_text", "rewrite_status",
                "processing_status"} <= art:
            mode_clause = ("AND content_mode IN ('B', 'R') "
                           if "content_mode" in art else "")
            _delete(conn, counts, "articles.body_text_nulled",
                    "UPDATE articles SET body_text = NULL "
                    "WHERE rewrite_status = 'done' "
                    "AND processing_status = 'published' "
                    "AND body_text IS NOT NULL "
                    "AND rewrite_text IS NOT NULL "
                    "AND trim(rewrite_text) <> '' "
                    f"{mode_clause}")

        if {"processing_status", "discovered_at"} <= art:
            doomed_articles = (
                "SELECT id FROM articles "
                "WHERE processing_status IN ('rejected', 'failed') "
                "AND discovered_at < datetime('now', '-7 days')")

            for table in ARTICLE_DEPENDENTS:
                if table in tables and "article_id" in columns[table]:
                    _delete(conn, counts, table,
                            f"DELETE FROM {table} "
                            f"WHERE article_id IN ({doomed_articles})")

            if "processing_jobs" in tables:
                job_cols = columns["processing_jobs"]
                if "article_id" in job_cols:
                    job_filter = f"article_id IN ({doomed_articles})"
                elif "payload" in job_cols:
                    # Real schema: no article_id column; the job
                    # payload JSON carries {"article_id": <id>}.
                    job_filter = (
                        "json_valid(payload) "
                        "AND CAST(json_extract(payload, '$.article_id')"
                        "         AS INTEGER) "
                        f"IN ({doomed_articles})")
                else:
                    job_filter = None
                if job_filter is not None:
                    if ("processing_attempts" in tables
                            and "job_id" in columns["processing_attempts"]):
                        _delete(conn, counts, "processing_attempts",
                                "DELETE FROM processing_attempts "
                                "WHERE job_id IN (SELECT id FROM "
                                f"processing_jobs WHERE {job_filter})")
                    _delete(conn, counts, "processing_jobs",
                            f"DELETE FROM processing_jobs WHERE {job_filter}")

            _delete(conn, counts, "articles",
                    "DELETE FROM articles "
                    "WHERE processing_status IN ('rejected', 'failed') "
                    "AND discovered_at < datetime('now', '-7 days')")

    return counts


def run(db_path: Path, max_mib: float) -> int:
    if not db_path.is_file():
        print(f"db_guard: ERROR: database not found: {db_path}",
              file=sys.stderr)
        return 1
    max_bytes = int(max_mib * MIB)

    conn = sqlite3.connect(str(db_path))
    conn.isolation_level = None  # explicit BEGIN/COMMIT below
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")
        # Fold any WAL content into the main file: that file (not
        # the git-ignored -wal) is what gets committed and measured
        # against GitHub's limit.
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

        before = db_path.stat().st_size
        print(f"db_guard: {db_path} is {before} bytes "
              f"({before / MIB:.2f} MiB), limit {max_mib:g} MiB")
        if before <= max_bytes:
            print("db_guard: under limit, no pruning needed")
            return 0

        print("db_guard: over limit, pruning")
        conn.execute("BEGIN IMMEDIATE")
        try:
            counts = prune(conn)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise

        for label in sorted(counts):
            print(f"db_guard: pruned {counts[label]} row(s) from {label}")

        conn.execute("VACUUM")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            print(f"db_guard: ERROR: integrity_check: {integrity}",
                  file=sys.stderr)
            return 1
        fk_violations = conn.execute(
            "PRAGMA foreign_key_check").fetchall()
        if fk_violations:
            print(f"db_guard: WARNING: {len(fk_violations)} foreign-key "
                  "violation(s) present after pruning")

        after = db_path.stat().st_size
        print(f"db_guard: size {before} -> {after} bytes "
              f"({before / MIB:.2f} -> {after / MIB:.2f} MiB)")
        if after > max_bytes:
            print(f"db_guard: WARNING: still over the {max_mib:g} MiB "
                  "limit after pruning; committing anyway so the "
                  "cycle is not lost, but the DB needs deeper "
                  "retention cuts before it hits GitHub's 100 MiB "
                  "file limit")
        return 0
    except sqlite3.Error as exc:
        print(f"db_guard: ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Prune the versioned SQLite DB when it grows "
                    "toward GitHub's 100 MiB file limit.")
    parser.add_argument("--db", default="data/ane.db",
                        help="path to the SQLite database "
                             "(default: data/ane.db)")
    parser.add_argument("--max-mib", type=float, default=92,
                        help="prune when the DB exceeds this many MiB "
                             "(default: 92)")
    args = parser.parse_args(argv)
    return run(Path(args.db), args.max_mib)


if __name__ == "__main__":
    sys.exit(main())
