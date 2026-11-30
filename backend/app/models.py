"""SQLAlchemy models for the Autonomous News Engine (spec section 17).

18 domain tables plus ``schema_migrations`` (the migration-runner ledger,
19 tables in total). Conventions:

* Surrogate integer PKs everywhere; natural uniqueness is enforced with
  explicit ``UniqueConstraint``s (e.g. ``(source_id, canonical_url)``).
* Status-like columns are plain ``String`` plus a ``CheckConstraint``
  listing the allowed values, so the rule lives in the database, not just
  in Python — an invalid status is rejected even from raw SQL (test T2.6).
* JSON columns (SQLite JSON type) hold open-ended rule/evidence payloads:
  per-source extraction/publication rules, extraction evidence.
* All timestamps are naive UTC datetimes, set in Python at insert time.
  SQLite has no timezone-aware type; every writer must use UTC.
* ``ondelete`` behaviour: child rows that are meaningless without their
  parent (versions, tags links, attempts) CASCADE; reference rows that
  must never vanish silently (a source with articles) RESTRICT.

Enum value lists (spec section 15 lifecycle for jobs; article lifecycle
and content modes A/B/C from the spec):

* ``processing_jobs.status``: pending -> queued -> running ->
  completed | failed -> retrying -> running ... ; failed with attempts
  exhausted -> dead; any non-terminal state -> cancelled. Phase 7
  adds ``processing`` (claimed by a worker, lease-held) and
  ``retry_scheduled`` (waiting for ``next_retry_at``) — see
  ``JOB_STATUSES``; ``running`` / ``retrying`` are retained synonyms.
* ``processing_jobs.priority``: low, normal, high, urgent.
* ``articles.processing_status``: discovered, queued, extracting,
  extracted, image_pending, ready, published, failed, rejected,
  duplicate.
* ``articles.content_mode``: A = full text on-site (public-domain / CC /
  government sources only), B = headline + excerpt + link-out,
  C = independent template-based factual summary, clearly labelled.
* ``images.permission_status``: unknown, public_domain, cc, licensed,
  denied.
* ``source_checks.status``: ok, error, timeout, blocked, empty.
* ``system_logs.level``: DEBUG, INFO, WARNING, ERROR, CRITICAL.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _utcnow() -> datetime:
    """Naive UTC now (SQLite stores naive datetimes)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


# ---------------------------------------------------------------------------
# Enum value lists (single source of truth; CheckConstraints cite them)
# ---------------------------------------------------------------------------

JOB_STATUSES = ("pending", "queued", "running", "processing",
                "retrying", "retry_scheduled", "completed", "failed",
                "cancelled", "dead")
"""Section-15 lifecycle values. Phase 7 adds ``processing`` (a job
currently held by a worker under a lease) and ``retry_scheduled``
(a job waiting for its ``next_retry_at`` after a retryable failure);
the Phase 2 values ``running`` / ``retrying`` are kept as synonyms
so existing rows stay valid. Queue code uses ``processing`` /
``retry_scheduled``; the older names are never written by Phase 7+
code. Changing this list needs a migration rewriting the CHECK
constraint (migration 0003 is the pattern)."""
JOB_PRIORITIES = ("low", "normal", "high", "urgent")
ARTICLE_STATUSES = ("discovered", "queued", "extracting", "extracted",
                    "image_pending", "ready", "published", "failed",
                    "rejected", "duplicate")
CONTENT_MODES = ("A", "B", "C")
IMAGE_PERMISSION_STATUSES = ("unknown", "public_domain", "cc", "licensed", "denied")
SOURCE_CHECK_STATUSES = ("ok", "error", "timeout", "blocked", "empty")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
ATTEMPT_STATUSES = ("running", "completed", "failed")


def _check(column: str, values: tuple[str, ...]) -> CheckConstraint:
    allowed = ", ".join(f"'{v}'" for v in values)
    return CheckConstraint(f"{column} IN ({allowed})", name=f"ck_{column}")


# ---------------------------------------------------------------------------
# Sources (spec section 7 registry)
# ---------------------------------------------------------------------------

class Source(Base):
    """A news source in the registry: feed location, identity, limits and
    the permission/rules that decide how its items may be used."""

    __tablename__ = "sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    feed_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    feed_urls_alternate: Mapped[list | None] = mapped_column(JSON, nullable=True)
    """Alternate/backup feed URLs for the same source (tried in order)."""
    site_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    country: Mapped[str | None] = mapped_column(String(10), nullable=True)
    """ISO country code of the source's primary audience, e.g. 'US'."""
    language: Mapped[str] = mapped_column(String(10), nullable=False, default="en")
    category: Mapped[str | None] = mapped_column(String(100), nullable=True)
    """Editorial category, e.g. 'world', 'technology', 'health'."""
    feed_format: Mapped[str] = mapped_column(String(20), nullable=False, default="rss")
    """rss | atom | json (JSON Feed)."""
    collection_interval_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=15)
    timeout_s: Mapped[float] = mapped_column(Float, nullable=False, default=20.0)
    max_retries: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    rate_limit_per_minute: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_discovered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    permission_full_text: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False)
    """May full article bodies be published on-site (Mode A)? Only for
    public-domain / CC / government sources, verified by a human check."""
    permission_images: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False)
    permission_link_out: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True)
    extraction_rules: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    """Source-specific extraction overrides, e.g. {"prefer_rung": "readability",
    "paywall": true, "skip_selectors": [...]}. Empty means defaults."""
    publication_rules: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    """Source-specific publication overrides, e.g. {"content_mode": "B",
    "max_age_hours": 72}."""
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utcnow, onupdate=_utcnow)

    permissions: Mapped[list["SourcePermission"]] = relationship(
        "SourcePermission", back_populates="source", cascade="all, delete-orphan")
    checks: Mapped[list["SourceCheck"]] = relationship(
        "SourceCheck", back_populates="source", cascade="all, delete-orphan")
    articles: Mapped[list["Article"]] = relationship(
        "Article", back_populates="source")


class SourcePermission(Base):
    """One recorded permission decision for a source: what may be done
    with its content, on what legal basis, and when it was checked."""

    __tablename__ = "source_permissions"
    __table_args__ = (
        UniqueConstraint("source_id", "permission_kind",
                         name="uq_source_permissions_source_kind"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("sources.id", ondelete="CASCADE"), nullable=False)
    permission_kind: Mapped[str] = mapped_column(String(50), nullable=False)
    """full_text | images | excerpt | link_out."""
    allowed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    basis: Mapped[str | None] = mapped_column(String(50), nullable=True)
    """public_domain | cc | license | terms | unknown."""
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)

    source: Mapped["Source"] = relationship("Source", back_populates="permissions")


class SourceCheck(Base):
    """One health-check observation for a source (one row per fetch)."""

    __tablename__ = "source_checks"
    __table_args__ = (
        _check("status", SOURCE_CHECK_STATUSES),
        Index("ix_source_checks_source_checked", "source_id", "checked_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("sources.id", ondelete="CASCADE"), nullable=False)
    checked_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    items_found: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    new_items: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    source: Mapped["Source"] = relationship("Source", back_populates="checks")


# ---------------------------------------------------------------------------
# Articles
# ---------------------------------------------------------------------------

class Article(Base):
    """One discovered news item. The fingerprint (SHA-256 of the normalised
    title + cleaned body, or of title + URL when no body exists) is the
    dedup key; (source_id, canonical_url) is the identity key."""

    __tablename__ = "articles"
    __table_args__ = (
        _check("processing_status", ARTICLE_STATUSES),
        _check("content_mode", CONTENT_MODES),
        UniqueConstraint("source_id", "canonical_url",
                         name="uq_articles_source_canonical_url"),
        Index("ix_articles_processing_status", "processing_status"),
        Index("ix_articles_rewrite_status", "rewrite_status"),
        Index("ix_articles_published_at", "published_at"),
        Index("ix_articles_source_id", "source_id"),
        Index("ix_articles_slug", "slug"),
        Index("ix_articles_created_at", "created_at"),
        Index("ix_articles_fingerprint", "fingerprint"),
        Index("ix_articles_content_hash", "content_hash"),
        Index("ix_articles_public_id", "public_id", unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("sources.id", ondelete="RESTRICT"), nullable=False)
    canonical_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    """URL after following redirects: the stable identity of the story."""
    normalized_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    """Canonical URL normalised (lowercase scheme/host, tracking params
    stripped, fragment removed) for dedup comparisons."""
    original_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    """URL exactly as discovered in the feed, before any normalisation."""
    slug: Mapped[str] = mapped_column(String(255), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False, default="")
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    """SHA-256 of the stored body text; changes when the body is updated."""
    discovered_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utcnow)
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    """Publication date as stated by the source (feed / page metadata)."""
    modified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    """Last-modification date as stated by the source, if any."""
    processing_status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="discovered")
    content_mode: Mapped[str] = mapped_column(String(1), nullable=False, default="B")
    word_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    """Words in the stored (cleaned) body; the 200-word gate uses this."""
    raw_word_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    """Words before boilerplate cleaning (kept for diagnostics only)."""
    extraction_evidence: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    """Which rungs ran, their cleaned word counts, timings, failures —
    the audit trail for why this article passed or failed the gate."""
    extractor: Mapped[str | None] = mapped_column(String(100), nullable=True)
    """Name of the extractor that produced the stored body
    (trafilatura / readability / jina / feed)."""
    permission_full_text: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False)
    permission_images: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Excerpt / dek: feed summary or the first clean sentences."""
    body_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utcnow, onupdate=_utcnow)
    public_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    """Stable internal ID: ``uuid4().hex`` (32 hex chars), assigned at
    discovery (Phase 4). Unique where present; NULL on rows discovered
    before Phase 4 (migration 0002). Used in job payloads so an article
    can be referenced without exposing the integer PK."""
    published_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    """Canonical public URL once published, e.g.
    ``https://usnews7.com/article/<slug>/`` (Phase 8, migration 0004).
    NULL until published. The publisher's idempotency check reads this
    first: a set value means the article is already live at that URL."""
    original_published_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True)
    """Publication date as stated by the source, preserved when the
    publisher overwrites ``published_at`` with the time the article
    went live on this site (Phase 8, migration 0004). The site
    generator shows this as the original publication date."""
    # -- Mode R (rewritten) fields (migration 0009) -------------------
    # Declared last so the model column order matches the migration,
    # which appends these columns (T2.8 schema-equality check).
    # A published Mode B article keeps its excerpt live, then upgrades
    # to its rewritten full form once rewrite + image are ready.
    # rewrite_status: none | pending | image_pending | done | failed.
    # The source text is never stored here; only our own rewrite.
    rewrite_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="none", server_default="none")
    rewrite_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    rewrite_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"))
    rewrite_model: Mapped[str | None] = mapped_column(
        String(100), nullable=True)
    # rewrite_image_kind: commons | ai | feed (remote feed image).
    rewrite_image_kind: Mapped[str | None] = mapped_column(
        String(20), nullable=True)
    rewrite_image_local_path: Mapped[str | None] = mapped_column(
        String(512), nullable=True)
    rewrite_image_url: Mapped[str | None] = mapped_column(
        String(2048), nullable=True)
    # Minimal photo credit (Commons author/licence) or None for an
    # AI illustration. Never a news-source name.
    rewrite_image_credit: Mapped[str | None] = mapped_column(
        String(512), nullable=True)
    rewrite_error: Mapped[str | None] = mapped_column(
        String(512), nullable=True)
    rewrite_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True)

    source: Mapped["Source"] = relationship("Source", back_populates="articles")
    versions: Mapped[list["ArticleVersion"]] = relationship(
        "ArticleVersion", back_populates="article", cascade="all, delete-orphan")
    metadata_: Mapped["ArticleMetadata | None"] = relationship(
        "ArticleMetadata", back_populates="article", cascade="all, delete-orphan",
        uselist=False)
    images: Mapped[list["ArticleImage"]] = relationship(
        "ArticleImage", back_populates="article", cascade="all, delete-orphan")
    tags: Mapped[list["ArticleTag"]] = relationship(
        "ArticleTag", back_populates="article", cascade="all, delete-orphan")


class ArticleVersion(Base):
    """One stored version of an article body (re-extraction / correction
    history). Version 1 is the first stored body."""

    __tablename__ = "article_versions"
    __table_args__ = (
        UniqueConstraint("article_id", "version_number",
                         name="uq_article_versions_article_version"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    article_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("articles.id", ondelete="CASCADE"), nullable=False)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    body_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    word_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    extractor: Mapped[str | None] = mapped_column(String(100), nullable=True)
    extraction_evidence: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)

    article: Mapped["Article"] = relationship("Article", back_populates="versions")


class ArticleMetadata(Base):
    """One-to-one SEO / descriptive metadata for an article."""

    __tablename__ = "article_metadata"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    article_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("articles.id", ondelete="CASCADE"),
        nullable=False, unique=True)
    author: Mapped[str | None] = mapped_column(String(255), nullable=True)
    language: Mapped[str] = mapped_column(String(10), nullable=False, default="en")
    seo_title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    seo_description: Mapped[str | None] = mapped_column(String(512), nullable=True)
    keywords: Mapped[list | None] = mapped_column(JSON, nullable=True)
    reading_time_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    extra: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    """Anything else worth keeping (e.g. feed categories, geo tags)."""
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utcnow, onupdate=_utcnow)

    article: Mapped["Article"] = relationship("Article", back_populates="metadata_")


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------

class Image(Base):
    """One image, measured for real: width/height are true pixels read
    with Pillow after download; claimed dimensions are never trusted."""

    __tablename__ = "images"
    __table_args__ = (
        _check("permission_status", IMAGE_PERMISSION_STATUSES),
        Index("ix_images_permission_status", "permission_status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    url: Mapped[str] = mapped_column(String(2048), nullable=False, unique=True)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    file_size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    content_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    credits: Mapped[str | None] = mapped_column(Text, nullable=True)
    """Attribution / credit line as supplied by the source, if any."""
    permission_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="unknown")
    local_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    """Repo-relative path of the downloaded, resized copy
    (e.g. storage/images/<hash>.jpg); NULL until downloaded."""
    source_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("sources.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)

    article_links: Mapped[list["ArticleImage"]] = relationship(
        "ArticleImage", back_populates="image", cascade="all, delete-orphan")


class ArticleImage(Base):
    """Link between an article and an image, with a role and ordering."""

    __tablename__ = "article_images"
    __table_args__ = (
        UniqueConstraint("article_id", "image_id", "role",
                         name="uq_article_images_article_image_role"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    article_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("articles.id", ondelete="CASCADE"), nullable=False)
    image_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("images.id", ondelete="CASCADE"), nullable=False)
    role: Mapped[str] = mapped_column(String(50), nullable=False, default="hero")
    """hero | inline | thumbnail."""
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)

    article: Mapped["Article"] = relationship("Article", back_populates="images")
    image: Mapped["Image"] = relationship("Image", back_populates="article_links")


# ---------------------------------------------------------------------------
# Categories, tags, stories
# ---------------------------------------------------------------------------

class Category(Base):
    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    slug: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    parent_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("categories.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)

    parent: Mapped["Category | None"] = relationship(
        "Category", remote_side=[id], backref="children")


class Tag(Base):
    __tablename__ = "tags"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    slug: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)

    article_links: Mapped[list["ArticleTag"]] = relationship(
        "ArticleTag", back_populates="tag", cascade="all, delete-orphan")


class ArticleTag(Base):
    """Many-to-many link: article <-> tag."""

    __tablename__ = "article_tags"

    article_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("articles.id", ondelete="CASCADE"), primary_key=True)
    tag_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)

    article: Mapped["Article"] = relationship("Article", back_populates="tags")
    tag: Mapped["Tag"] = relationship("Tag", back_populates="article_links")


class Story(Base):
    """A story cluster: several articles about the same event, grouped
    for the 'developing story' view. The newest/best article is primary."""

    __tablename__ = "stories"
    __table_args__ = (Index("ix_stories_created_at", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    category_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("categories.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utcnow, onupdate=_utcnow)
    first_seen: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    """Earliest publication/discovery time among the grouped articles
    (Phase 4, migration 0002)."""
    last_seen: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    """Latest publication/discovery time among the grouped articles
    (Phase 4, migration 0002)."""

    category: Mapped["Category | None"] = relationship("Category")
    articles: Mapped[list["StoryArticle"]] = relationship(
        "StoryArticle", back_populates="story", cascade="all, delete-orphan")


class StoryArticle(Base):
    """Many-to-many link: story <-> article, with ordering and a primary."""

    __tablename__ = "story_articles"

    story_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("stories.id", ondelete="CASCADE"), primary_key=True)
    article_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("articles.id", ondelete="CASCADE"), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_primary: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)

    story: Mapped["Story"] = relationship("Story", back_populates="articles")
    article: Mapped["Article"] = relationship("Article")


# ---------------------------------------------------------------------------
# Processing queue (spec section 15)
# ---------------------------------------------------------------------------

class ProcessingJob(Base):
    """One unit of persistent queued work (collect / extract / image /
    publish / deploy / ...). Survives restarts: the queue lives in this
    table, not in memory. ``status`` follows the section-15 lifecycle
    and is enforced by a database CHECK constraint."""

    __tablename__ = "processing_jobs"
    __table_args__ = (
        _check("status", JOB_STATUSES),
        _check("priority", JOB_PRIORITIES),
        Index("ix_processing_jobs_status", "status"),
        Index("ix_processing_jobs_job_type", "job_type"),
        Index("ix_processing_jobs_created_at", "created_at"),
        Index("ix_processing_jobs_next_retry_at", "next_retry_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_type: Mapped[str] = mapped_column(String(50), nullable=False)
    """collect | extract | image | publish | deploy | requeue | backfill |
    cleanup — open-ended; new types need no schema change."""
    priority: Mapped[str] = mapped_column(String(20), nullable=False, default="normal")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    """Job inputs, e.g. {"source_id": 12} or {"article_id": 345}."""
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    """Job outputs, e.g. {"articles_found": 4, "articles_new": 1}."""
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True)
    """Phase 7 (migration 0003): when the claiming worker's lease on
    this job expires. A ``processing`` job whose lease is past is
    stuck (crashed worker / killed run / Actions timeout) and is
    recovered by ``recovery_manager.recover_stuck``. NULL when the job
    is not currently leased."""
    worker_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    """Phase 7 (migration 0003): id of the worker holding the lease
    (e.g. ``run_jobs-<pid>``), for attribution in logs and reports.
    NULL when the job is not currently leased."""

    attempts_log: Mapped[list["ProcessingAttempt"]] = relationship(
        "ProcessingAttempt", back_populates="job", cascade="all, delete-orphan")


class ProcessingAttempt(Base):
    """One execution attempt of a processing job (audit trail)."""

    __tablename__ = "processing_attempts"
    __table_args__ = (
        _check("status", ATTEMPT_STATUSES),
        UniqueConstraint("job_id", "attempt_number",
                         name="uq_processing_attempts_job_attempt"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("processing_jobs.id", ondelete="CASCADE"), nullable=False)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    job: Mapped["ProcessingJob"] = relationship(
        "ProcessingJob", back_populates="attempts_log")


# ---------------------------------------------------------------------------
# Logs and admin
# ---------------------------------------------------------------------------

class PublicationLog(Base):
    """One publish/unpublish/update event for an article: what went live,
    where, and when. The deploy history of the site, in the database."""

    __tablename__ = "publication_logs"
    __table_args__ = (
        Index("ix_publication_logs_article_created", "article_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    article_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("articles.id", ondelete="CASCADE"), nullable=False)
    action: Mapped[str] = mapped_column(String(50), nullable=False)
    """published | unpublished | updated | failed."""
    destination: Mapped[str | None] = mapped_column(String(255), nullable=True)
    """Where it went live, e.g. the Pages URL or the dist path."""
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)

    article: Mapped["Article"] = relationship("Article")


class SystemLog(Base):
    """Structured application log, persisted so a failed Actions run can
    be diagnosed from the database instead of from vanished stdout."""

    __tablename__ = "system_logs"
    __table_args__ = (
        _check("level", LOG_LEVELS),
        Index("ix_system_logs_level_created", "level", "created_at"),
        Index("ix_system_logs_component", "component"),
        Index("ix_system_logs_created_at", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    level: Mapped[str] = mapped_column(String(10), nullable=False)
    component: Mapped[str] = mapped_column(String(100), nullable=False)
    """Subsystem that logged, e.g. 'collector', 'extractor', 'publisher'."""
    message: Mapped[str] = mapped_column(Text, nullable=False)
    context: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)


class AdminUser(Base):
    """Admin dashboard user. Only a password *hash* is stored here
    (bcrypt/argon2 string); plaintext passwords are never stored, and
    there is no public admin endpoint — the dashboard is a generated
    static page and operations run via GitHub Actions."""

    __tablename__ = "admin_users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(50), nullable=False, default="admin")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class SchemaMigration(Base):
    """Migration ledger: one row per applied migration version. Written
    by the migration runner, never by application code."""

    __tablename__ = "schema_migrations"

    version: Mapped[str] = mapped_column(String(50), primary_key=True)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    applied_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)


# All models, for the migration generator and for tests.
ALL_MODELS = (
    Source, SourcePermission, SourceCheck, Article, ArticleVersion,
    ArticleMetadata, Image, ArticleImage, Category, Tag, ArticleTag,
    Story, StoryArticle, ProcessingJob, ProcessingAttempt,
    PublicationLog, SystemLog, AdminUser, SchemaMigration,
)
