-- 0009: Mode R (rewritten) article fields.
-- A published Mode B article keeps its excerpt live, then upgrades to
-- its rewritten full form once the rewrite + image are ready. The
-- source article is never overwritten: the rewrite lives in its own
-- columns, and the public site never carries the source name.
ALTER TABLE articles ADD COLUMN rewrite_status VARCHAR(20) DEFAULT 'none' NOT NULL;
ALTER TABLE articles ADD COLUMN rewrite_text TEXT;
ALTER TABLE articles ADD COLUMN rewrite_attempts INTEGER DEFAULT 0 NOT NULL;
ALTER TABLE articles ADD COLUMN rewrite_model VARCHAR(100);
ALTER TABLE articles ADD COLUMN rewrite_image_kind VARCHAR(20);
ALTER TABLE articles ADD COLUMN rewrite_image_local_path VARCHAR(512);
ALTER TABLE articles ADD COLUMN rewrite_image_url VARCHAR(2048);
ALTER TABLE articles ADD COLUMN rewrite_image_credit VARCHAR(512);
ALTER TABLE articles ADD COLUMN rewrite_error VARCHAR(512);
ALTER TABLE articles ADD COLUMN rewrite_updated_at DATETIME;
CREATE INDEX ix_articles_rewrite_status ON articles (rewrite_status);
