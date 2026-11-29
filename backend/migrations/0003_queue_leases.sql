-- 0003_queue_leases.sql — Phase 7 (persistent job processing).
--
-- Two changes to `processing_jobs`, both additive for stored rows:
--
-- * Lease columns: `lease_expires_at` (nullable DATETIME) and
--   `worker_id` (nullable VARCHAR(100)). A `processing` job whose
--   lease is past is stuck and is recovered by
--   `recovery_manager.recover_stuck`. Existing rows get NULLs.
-- * The status CHECK is extended with the Phase 7 lifecycle values
--   `processing` (claimed by a worker, lease-held) and
--   `retry_scheduled` (waiting for `next_retry_at` after a retryable
--   failure). The Phase 2 values (`running`, `retrying`, ...) are
--   kept, so no existing row becomes invalid.
--
-- SQLite cannot ALTER a CHECK constraint, so `processing_jobs` is
-- rebuilt. The rebuild is done in an order that preserves the
-- `processing_attempts` audit trail (verified: a plain
-- DROP of the old parent table would cascade-delete its attempt
-- rows, and a plain RENAME would rewrite the child's foreign key
-- to point at the renamed-aside table):
--
--   1. Rename `processing_jobs` aside (the child's FK follows it
--      to the old name — fixed in step 5 below).
--   2. Create the new `processing_jobs` and copy every row into it.
--   3. Rebuild `processing_attempts` with its FK naming
--      `processing_jobs` again, copying every attempt row.
--   4. Only then drop the aside table — nothing references it any
--      more, so no rows are lost.
--   5. Recreate the `processing_jobs` indexes.
--
-- The CREATE TABLE / CREATE INDEX text below is byte-identical
-- (modulo whitespace, which test T2.8 collapses) to what
-- `models.py` generates via `create_all()`, so the migration/model
-- schema comparison still passes. The migration runs inside the
-- runner's transaction (all-or-nothing, ledger row included).
--
-- Apply with: python -m backend.app.migrate migrate

ALTER TABLE processing_jobs RENAME TO processing_jobs_old;

CREATE TABLE processing_jobs (
	id INTEGER NOT NULL,
	job_type VARCHAR(50) NOT NULL,
	priority VARCHAR(20) NOT NULL,
	status VARCHAR(20) NOT NULL,
	attempts INTEGER NOT NULL,
	max_attempts INTEGER NOT NULL,
	payload JSON,
	created_at DATETIME NOT NULL,
	started_at DATETIME,
	completed_at DATETIME,
	next_retry_at DATETIME,
	last_error TEXT,
	result JSON,
	lease_expires_at DATETIME,
	worker_id VARCHAR(100),
	PRIMARY KEY (id),
	CONSTRAINT ck_status CHECK (status IN ('pending', 'queued', 'running', 'processing', 'retrying', 'retry_scheduled', 'completed', 'failed', 'cancelled', 'dead')),
	CONSTRAINT ck_priority CHECK (priority IN ('low', 'normal', 'high', 'urgent'))
);

INSERT INTO processing_jobs (id, job_type, priority, status, attempts, max_attempts, payload, created_at, started_at, completed_at, next_retry_at, last_error, result)
SELECT id, job_type, priority, status, attempts, max_attempts, payload, created_at, started_at, completed_at, next_retry_at, last_error, result
FROM processing_jobs_old;

CREATE TABLE processing_attempts_new (
	id INTEGER NOT NULL,
	job_id INTEGER NOT NULL,
	attempt_number INTEGER NOT NULL,
	status VARCHAR(20) NOT NULL,
	started_at DATETIME NOT NULL,
	completed_at DATETIME,
	error TEXT,
	result JSON,
	PRIMARY KEY (id),
	CONSTRAINT ck_status CHECK (status IN ('running', 'completed', 'failed')),
	CONSTRAINT uq_processing_attempts_job_attempt UNIQUE (job_id, attempt_number),
	FOREIGN KEY(job_id) REFERENCES processing_jobs (id) ON DELETE CASCADE
);

INSERT INTO processing_attempts_new (id, job_id, attempt_number, status, started_at, completed_at, error, result)
SELECT id, job_id, attempt_number, status, started_at, completed_at, error, result
FROM processing_attempts;

DROP TABLE processing_attempts;

ALTER TABLE processing_attempts_new RENAME TO processing_attempts;

DROP TABLE processing_jobs_old;

CREATE INDEX ix_processing_jobs_status ON processing_jobs (status);

CREATE INDEX ix_processing_jobs_job_type ON processing_jobs (job_type);

CREATE INDEX ix_processing_jobs_created_at ON processing_jobs (created_at);

CREATE INDEX ix_processing_jobs_next_retry_at ON processing_jobs (next_retry_at);
