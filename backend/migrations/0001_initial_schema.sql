-- 0001_initial_schema.sql — generated from backend/app/models.py
-- (generator: /tmp/gen_migration_0001.py; do NOT hand-edit. To change
--  the schema, edit models.py, regenerate, and only before 0001 has
--  ever been applied anywhere. After that, add a new migration.)
--
-- Creates the 18 domain tables. schema_migrations is NOT created
-- here: the migration runner (backend/app/migrate.py) owns that
-- ledger and creates it with CREATE TABLE IF NOT EXISTS.
--
-- Apply with: python -m backend.app.migrate migrate

CREATE TABLE sources (
	id INTEGER NOT NULL, 
	name VARCHAR(255) NOT NULL, 
	slug VARCHAR(255) NOT NULL, 
	feed_url VARCHAR(2048) NOT NULL, 
	feed_urls_alternate JSON, 
	site_url VARCHAR(2048), 
	country VARCHAR(10), 
	language VARCHAR(10) NOT NULL, 
	category VARCHAR(100), 
	feed_format VARCHAR(20) NOT NULL, 
	collection_interval_minutes INTEGER NOT NULL, 
	timeout_s FLOAT NOT NULL, 
	max_retries INTEGER NOT NULL, 
	rate_limit_per_minute INTEGER, 
	is_active BOOLEAN NOT NULL, 
	last_checked_at DATETIME, 
	last_success_at DATETIME, 
	last_discovered_at DATETIME, 
	last_error TEXT, 
	permission_full_text BOOLEAN NOT NULL, 
	permission_images BOOLEAN NOT NULL, 
	permission_link_out BOOLEAN NOT NULL, 
	extraction_rules JSON, 
	publication_rules JSON, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (slug)
);

CREATE TABLE categories (
	id INTEGER NOT NULL, 
	name VARCHAR(100) NOT NULL, 
	slug VARCHAR(100) NOT NULL, 
	description TEXT, 
	parent_id INTEGER, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (slug), 
	FOREIGN KEY(parent_id) REFERENCES categories (id) ON DELETE SET NULL
);

CREATE TABLE tags (
	id INTEGER NOT NULL, 
	name VARCHAR(100) NOT NULL, 
	slug VARCHAR(100) NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (slug)
);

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
	PRIMARY KEY (id), 
	CONSTRAINT ck_status CHECK (status IN ('pending', 'queued', 'running', 'retrying', 'completed', 'failed', 'cancelled', 'dead')), 
	CONSTRAINT ck_priority CHECK (priority IN ('low', 'normal', 'high', 'urgent'))
);

CREATE INDEX ix_processing_jobs_job_type ON processing_jobs (job_type);

CREATE INDEX ix_processing_jobs_next_retry_at ON processing_jobs (next_retry_at);

CREATE INDEX ix_processing_jobs_status ON processing_jobs (status);

CREATE INDEX ix_processing_jobs_created_at ON processing_jobs (created_at);

CREATE TABLE system_logs (
	id INTEGER NOT NULL, 
	level VARCHAR(10) NOT NULL, 
	component VARCHAR(100) NOT NULL, 
	message TEXT NOT NULL, 
	context JSON, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT ck_level CHECK (level IN ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'))
);

CREATE INDEX ix_system_logs_level_created ON system_logs (level, created_at);

CREATE INDEX ix_system_logs_component ON system_logs (component);

CREATE INDEX ix_system_logs_created_at ON system_logs (created_at);

CREATE TABLE admin_users (
	id INTEGER NOT NULL, 
	username VARCHAR(100) NOT NULL, 
	password_hash VARCHAR(255) NOT NULL, 
	role VARCHAR(50) NOT NULL, 
	is_active BOOLEAN NOT NULL, 
	created_at DATETIME NOT NULL, 
	last_login_at DATETIME, 
	PRIMARY KEY (id), 
	UNIQUE (username)
);

CREATE TABLE source_permissions (
	id INTEGER NOT NULL, 
	source_id INTEGER NOT NULL, 
	permission_kind VARCHAR(50) NOT NULL, 
	allowed BOOLEAN NOT NULL, 
	basis VARCHAR(50), 
	notes TEXT, 
	checked_at DATETIME, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_source_permissions_source_kind UNIQUE (source_id, permission_kind), 
	FOREIGN KEY(source_id) REFERENCES sources (id) ON DELETE CASCADE
);

CREATE TABLE source_checks (
	id INTEGER NOT NULL, 
	source_id INTEGER NOT NULL, 
	checked_at DATETIME NOT NULL, 
	status VARCHAR(20) NOT NULL, 
	http_status INTEGER, 
	items_found INTEGER NOT NULL, 
	new_items INTEGER NOT NULL, 
	duration_ms INTEGER, 
	error TEXT, 
	PRIMARY KEY (id), 
	CONSTRAINT ck_status CHECK (status IN ('ok', 'error', 'timeout', 'blocked', 'empty')), 
	FOREIGN KEY(source_id) REFERENCES sources (id) ON DELETE CASCADE
);

CREATE INDEX ix_source_checks_source_checked ON source_checks (source_id, checked_at);

CREATE TABLE articles (
	id INTEGER NOT NULL, 
	source_id INTEGER NOT NULL, 
	canonical_url VARCHAR(2048) NOT NULL, 
	normalized_url VARCHAR(2048) NOT NULL, 
	original_url VARCHAR(2048), 
	slug VARCHAR(255) NOT NULL, 
	title TEXT NOT NULL, 
	fingerprint VARCHAR(64) NOT NULL, 
	content_hash VARCHAR(64), 
	discovered_at DATETIME NOT NULL, 
	published_at DATETIME, 
	modified_at DATETIME, 
	processing_status VARCHAR(30) NOT NULL, 
	content_mode VARCHAR(1) NOT NULL, 
	word_count INTEGER NOT NULL, 
	raw_word_count INTEGER NOT NULL, 
	extraction_evidence JSON, 
	extractor VARCHAR(100), 
	permission_full_text BOOLEAN NOT NULL, 
	permission_images BOOLEAN NOT NULL, 
	summary TEXT, 
	body_text TEXT, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT ck_processing_status CHECK (processing_status IN ('discovered', 'queued', 'extracting', 'extracted', 'image_pending', 'ready', 'published', 'failed', 'rejected', 'duplicate')), 
	CONSTRAINT ck_content_mode CHECK (content_mode IN ('A', 'B', 'C')), 
	CONSTRAINT uq_articles_source_canonical_url UNIQUE (source_id, canonical_url), 
	FOREIGN KEY(source_id) REFERENCES sources (id) ON DELETE RESTRICT, 
	UNIQUE (fingerprint)
);

CREATE INDEX ix_articles_source_id ON articles (source_id);

CREATE INDEX ix_articles_slug ON articles (slug);

CREATE INDEX ix_articles_created_at ON articles (created_at);

CREATE INDEX ix_articles_fingerprint ON articles (fingerprint);

CREATE INDEX ix_articles_content_hash ON articles (content_hash);

CREATE INDEX ix_articles_processing_status ON articles (processing_status);

CREATE INDEX ix_articles_published_at ON articles (published_at);

CREATE TABLE images (
	id INTEGER NOT NULL, 
	url VARCHAR(2048) NOT NULL, 
	width INTEGER, 
	height INTEGER, 
	file_size_bytes INTEGER, 
	content_type VARCHAR(100), 
	credits TEXT, 
	permission_status VARCHAR(20) NOT NULL, 
	local_path VARCHAR(1024), 
	source_id INTEGER, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT ck_permission_status CHECK (permission_status IN ('unknown', 'public_domain', 'cc', 'licensed', 'denied')), 
	UNIQUE (url), 
	FOREIGN KEY(source_id) REFERENCES sources (id) ON DELETE SET NULL
);

CREATE INDEX ix_images_permission_status ON images (permission_status);

CREATE TABLE stories (
	id INTEGER NOT NULL, 
	slug VARCHAR(255) NOT NULL, 
	title TEXT NOT NULL, 
	summary TEXT, 
	category_id INTEGER, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (slug), 
	FOREIGN KEY(category_id) REFERENCES categories (id) ON DELETE SET NULL
);

CREATE INDEX ix_stories_created_at ON stories (created_at);

CREATE TABLE processing_attempts (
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

CREATE TABLE article_versions (
	id INTEGER NOT NULL, 
	article_id INTEGER NOT NULL, 
	version_number INTEGER NOT NULL, 
	body_text TEXT, 
	word_count INTEGER NOT NULL, 
	extractor VARCHAR(100), 
	extraction_evidence JSON, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_article_versions_article_version UNIQUE (article_id, version_number), 
	FOREIGN KEY(article_id) REFERENCES articles (id) ON DELETE CASCADE
);

CREATE TABLE article_metadata (
	id INTEGER NOT NULL, 
	article_id INTEGER NOT NULL, 
	author VARCHAR(255), 
	language VARCHAR(10) NOT NULL, 
	seo_title VARCHAR(255), 
	seo_description VARCHAR(512), 
	keywords JSON, 
	reading_time_minutes INTEGER, 
	extra JSON, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (article_id), 
	FOREIGN KEY(article_id) REFERENCES articles (id) ON DELETE CASCADE
);

CREATE TABLE article_images (
	id INTEGER NOT NULL, 
	article_id INTEGER NOT NULL, 
	image_id INTEGER NOT NULL, 
	role VARCHAR(50) NOT NULL, 
	position INTEGER NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_article_images_article_image_role UNIQUE (article_id, image_id, role), 
	FOREIGN KEY(article_id) REFERENCES articles (id) ON DELETE CASCADE, 
	FOREIGN KEY(image_id) REFERENCES images (id) ON DELETE CASCADE
);

CREATE TABLE article_tags (
	article_id INTEGER NOT NULL, 
	tag_id INTEGER NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (article_id, tag_id), 
	FOREIGN KEY(article_id) REFERENCES articles (id) ON DELETE CASCADE, 
	FOREIGN KEY(tag_id) REFERENCES tags (id) ON DELETE CASCADE
);

CREATE TABLE story_articles (
	story_id INTEGER NOT NULL, 
	article_id INTEGER NOT NULL, 
	position INTEGER NOT NULL, 
	is_primary BOOLEAN NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (story_id, article_id), 
	FOREIGN KEY(story_id) REFERENCES stories (id) ON DELETE CASCADE, 
	FOREIGN KEY(article_id) REFERENCES articles (id) ON DELETE CASCADE
);

CREATE TABLE publication_logs (
	id INTEGER NOT NULL, 
	article_id INTEGER NOT NULL, 
	action VARCHAR(50) NOT NULL, 
	destination VARCHAR(255), 
	detail TEXT, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(article_id) REFERENCES articles (id) ON DELETE CASCADE
);

CREATE INDEX ix_publication_logs_article_created ON publication_logs (article_id, created_at);
