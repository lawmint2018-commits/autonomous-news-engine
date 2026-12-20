"""Tests for scripts/db_guard.py (DB-size guard for data/ane.db).

Builds a temp SQLite DB with the minimal tables/columns the guard
queries, mirroring the real schema's shapes (backend/app/models.py):
Mode R is content_mode='B' + rewrite_status='done' (there is no
content_mode='R'), processing_attempts has started_at (no
created_at), source_checks has checked_at, processing_jobs references
articles only via the JSON payload. Foreign keys are declared
WITHOUT ON DELETE CASCADE here, so the test proves the guard deletes
dependent rows explicitly instead of relying on cascade.

Runs under pytest, or directly:  python backend/tests/test_db_guard.py
"""

import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "db_guard.py"


def _ts(days_ago: float) -> str:
    when = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(
        days=days_ago)
    return when.strftime("%Y-%m-%d %H:%M:%S")


SCHEMA = """
CREATE TABLE articles (
    id INTEGER PRIMARY KEY,
    processing_status TEXT NOT NULL,
    content_mode TEXT NOT NULL,
    body_text TEXT,
    rewrite_text TEXT,
    rewrite_status TEXT NOT NULL DEFAULT 'none',
    extraction_evidence TEXT,
    discovered_at TEXT NOT NULL
);
CREATE TABLE article_versions (
    id INTEGER PRIMARY KEY,
    article_id INTEGER NOT NULL REFERENCES articles(id),
    version_number INTEGER NOT NULL,
    body_text TEXT,
    created_at TEXT
);
CREATE TABLE article_metadata (
    id INTEGER PRIMARY KEY,
    article_id INTEGER NOT NULL REFERENCES articles(id)
);
CREATE TABLE article_images (
    id INTEGER PRIMARY KEY,
    article_id INTEGER NOT NULL REFERENCES articles(id),
    image_id INTEGER
);
CREATE TABLE article_tags (
    article_id INTEGER NOT NULL REFERENCES articles(id),
    tag_id INTEGER NOT NULL
);
CREATE TABLE story_articles (
    story_id INTEGER NOT NULL,
    article_id INTEGER NOT NULL REFERENCES articles(id)
);
CREATE TABLE publication_logs (
    id INTEGER PRIMARY KEY,
    article_id INTEGER NOT NULL REFERENCES articles(id),
    created_at TEXT NOT NULL
);
CREATE TABLE system_logs (
    id INTEGER PRIMARY KEY,
    message TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE source_checks (
    id INTEGER PRIMARY KEY,
    checked_at TEXT NOT NULL
);
CREATE TABLE processing_jobs (
    id INTEGER PRIMARY KEY,
    status TEXT NOT NULL,
    payload TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT
);
CREATE TABLE processing_attempts (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES processing_jobs(id),
    started_at TEXT NOT NULL
);
"""


def build_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    conn.executescript(SCHEMA)
    articles = [
        # id, status, mode, body, rewrite, rewrite_status, evidence, age d
        (1, "published", "B", "commercial body", "our rewrite",
         "done", '{"rungs": []}', 1),          # Mode R: body nulled
        (2, "published", "A", "public domain body", "unused rewrite",
         "done", '{"rungs": []}', 1),          # Mode A: body kept
        (3, "published", "B", "only copy", "",
         "done", None, 1),                     # empty rewrite: kept
        (4, "rejected", "B", "junk", None,
         "none", None, 10),                    # old rejected: deleted
        (5, "failed", "B", "recent failure", None,
         "none", None, 1),                     # recent: kept
        (6, "rejected", "B", "recent reject", None,
         "none", None, 2),                     # recent: kept
        (7, "published", "B", "awaiting rewrite", None,
         "pending", '{"rungs": []}', 1),       # not done: body kept
    ]
    conn.executemany(
        "INSERT INTO articles VALUES (?,?,?,?,?,?,?,?)",
        [(a[0], a[1], a[2], a[3], a[4], a[5], a[6], _ts(a[7]))
         for a in articles])
    conn.executemany(
        "INSERT INTO article_versions VALUES (?,?,?,?,?)",
        [(1, 1, 1, "v1", _ts(2)), (2, 1, 2, "v2", _ts(1)),
         (3, 1, 3, "v3", _ts(0)), (4, 4, 1, "doomed", _ts(10))])
    for table, rows in [
        ("article_metadata", [(1, 1), (2, 4)]),
        ("article_images", [(1, 1, 10), (2, 4, 11)]),
        ("article_tags", [(1, 20), (4, 21)]),
        ("story_articles", [(30, 1), (30, 4)]),
    ]:
        marks = ",".join("?" * len(rows[0]))
        conn.executemany(f"INSERT INTO {table} VALUES ({marks})", rows)
    conn.executemany(
        "INSERT INTO publication_logs VALUES (?,?,?)",
        [(1, 1, _ts(1)),        # recent, kept
         (2, 1, _ts(10)),       # old log, pruned
         (3, 4, _ts(1))])       # recent but article doomed
    conn.executemany(
        "INSERT INTO system_logs VALUES (?,?,?)",
        [(1, "x" * 200_000, _ts(10)),   # old + bulky: pruned
         (2, "recent", _ts(1))])
    conn.executemany("INSERT INTO source_checks VALUES (?,?)",
                     [(1, _ts(10)), (2, _ts(1))])
    conn.executemany(
        "INSERT INTO processing_jobs VALUES (?,?,?,?,?)",
        [(1, "failed", None, _ts(5), _ts(5)),        # old failed: gone
         (2, "cancelled", None, _ts(4), _ts(4)),     # old cancelled: gone
         (3, "failed", None, _ts(1), _ts(1)),        # recent: kept
         (4, "completed", None, _ts(30), _ts(30)),   # completed: kept
         (5, "pending", '{"article_id": 4}', _ts(0), None),  # doomed art
         (6, "pending", '{"article_id": 1}', _ts(0), None)])  # kept art
    conn.executemany(
        "INSERT INTO processing_attempts VALUES (?,?,?)",
        [(1, 1, _ts(5)),        # attempt of pruned job
         (2, 3, _ts(10)),       # old attempt, recent job
         (3, 3, _ts(1)),        # recent attempt, kept
         (4, 5, _ts(0))])       # attempt of doomed-article job
    conn.commit()
    conn.close()


def run_guard(db: Path, max_mib: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--db", str(db),
         "--max-mib", max_mib],
        capture_output=True, text=True, timeout=60)


class TestDbGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "ane.db"
        build_db(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def query(self, sql):
        conn = sqlite3.connect(str(self.db))
        try:
            return conn.execute(sql).fetchall()
        finally:
            conn.close()

    def test_over_limit_prunes_and_keeps_what_matters(self):
        result = run_guard(self.db, "0.01")  # force oversize
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("pruned", result.stdout)

        articles = {row[0]: row for row in self.query(
            "SELECT id, body_text, rewrite_text, extraction_evidence "
            "FROM articles")}
        # Old rejected article deleted; recent failed/rejected kept.
        self.assertEqual(sorted(articles), [1, 2, 3, 5, 6, 7])
        # Mode R (B + done): commercial body nulled, rewrite kept,
        # extraction evidence nulled.
        self.assertIsNone(articles[1][1])
        self.assertEqual(articles[1][2], "our rewrite")
        self.assertIsNone(articles[1][3])
        # Mode A body is the shipped text: never nulled.
        self.assertEqual(articles[2][1], "public domain body")
        # Empty rewrite: body is the only copy, kept.
        self.assertEqual(articles[3][1], "only copy")
        # Rewrite not done: body kept, evidence still nulled (published).
        self.assertEqual(articles[7][1], "awaiting rewrite")
        self.assertIsNone(articles[7][3])

        # Only the newest version survives; doomed article's is gone.
        self.assertEqual(
            self.query("SELECT article_id, version_number "
                       "FROM article_versions"), [(1, 3)])
        # Dependents of the deleted article gone, kept article's stay.
        for table in ("article_metadata", "article_images",
                      "article_tags", "story_articles"):
            self.assertEqual(
                self.query(f"SELECT article_id FROM {table}"), [(1,)],
                table)
        self.assertEqual(
            self.query("SELECT id FROM publication_logs"), [(1,)])
        self.assertEqual(
            self.query("SELECT id FROM system_logs"), [(2,)])
        self.assertEqual(
            self.query("SELECT id FROM source_checks"), [(2,)])
        # Old failed/cancelled and doomed-article jobs gone; recent
        # failed, old completed, kept-article jobs stay.
        self.assertEqual(
            [r[0] for r in self.query(
                "SELECT id FROM processing_jobs ORDER BY id")],
            [3, 4, 6])
        self.assertEqual(
            self.query("SELECT id FROM processing_attempts"), [(3,)])
        # Integrity holds after vacuum.
        self.assertEqual(
            self.query("PRAGMA integrity_check"), [("ok",)])
        self.assertEqual(self.query("PRAGMA foreign_key_check"), [])

    def test_under_limit_is_a_noop(self):
        result = run_guard(self.db, "92")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("under limit", result.stdout)
        # Nothing pruned, not even the old rows (no churn).
        self.assertEqual(
            self.query("SELECT COUNT(*) FROM articles"), [(7,)])
        self.assertEqual(
            self.query("SELECT COUNT(*) FROM system_logs"), [(2,)])
        self.assertEqual(
            self.query("SELECT body_text FROM articles WHERE id=1"),
            [("commercial body",)])

    def test_missing_db_errors(self):
        result = run_guard(Path(self.tmp.name) / "nope.db", "92")
        self.assertEqual(result.returncode, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
