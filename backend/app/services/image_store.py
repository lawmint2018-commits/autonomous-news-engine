"""Local image storage (Phase 6, spec section 13).

Images are stored under ``settings.images_dir`` (default
``storage/images`` relative to the project root, configurable with
``ANE_IMAGES_DIR``) with content-hash filenames::

    <sha256[:16]>.jpg        standard derivative (max 1200 px, JPEG q80)
    <sha256[:16]>-thumb.jpg  thumbnail derivative (max 400 px, JPEG q75)

The hash is the SHA-256 of the ORIGINAL bytes, so the same image
fetched from two URLs stores once: a second store of the same bytes
finds the files already on disk and skips the write, and the
``images`` row is keyed by URL, so both URLs point at the same files.

PERMISSION RULE (the hard gate): an image file is written ONLY when
the source's permission allows image republication/hosting — Mode A
AND :func:`permission_manager.allowed_images` — or when the source
is Mode C, by owner order (2026-11-29: every article must carry its
own image on-site, stored locally with attribution). Everything else
is measure-only: the ``images`` row is still created/updated with the
remote URL and the measured dimensions (for attribution), the
``article_images`` link is still recorded, but ``local_path`` stays
NULL and no file is written. That is the Mode B behaviour (commercial
publishers: measured, never republished/hosted). A Mode A source
whose images are not allowed is treated the same way.

``prune_orphans()`` is report-only in this phase: it lists stored
files with no database row and never deletes anything.
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session, object_session

from backend.app.config import PROJECT_ROOT, Settings, load_settings
from backend.app.models import Article, ArticleImage, Image, Source, SourcePermission
from backend.app.services.permission_manager import (
    allowed_images,
    mode_for,
)
from backend.app.security.paths import safe_join

#: Permission-status values for the ``images`` table, from the
#: source's permission basis (same mapping as Phase 5's _store_image).
_BASIS_TO_STATUS = {"public_domain": "public_domain", "cc": "cc"}


def _permission_basis(source: Source | None, session: Session) -> str:
    """The source's permission basis (``public_domain`` / ``cc`` / ...),
    or ``""`` when no permission row states one."""
    if source is None:
        return ""
    session.flush()  # autoflush=False: see permission_manager.
    for row in session.query(SourcePermission).filter(
            SourcePermission.source_id == source.id).all():
        basis = (row.basis or "").lower()
        if basis:
            return basis
    return ""


def _can_store_files(source: Source | None, session: Session) -> bool:
    """True for Mode A sources whose images permission allows it, and
    for Mode C sources by owner order (2026-11-29: every article must
    carry its own image on-site, stored locally with attribution) —
    Mode C sources are commercial publishers whose ``images``
    permission row refuses republication, and the owner order
    overrides that refusal for the image alone (never for text).
    Mode B is never allowed: measure-only."""
    if source is None:
        return False
    mode = mode_for(source, session)
    if mode == "C":
        return True
    return mode == "A" and allowed_images(source, session)


def _relative_path(path: Path) -> str:
    """Repo-relative path string when under the project root, else the
    absolute path (so ``local_path`` stays portable in the common case)."""
    try:
        return str(path.resolve().relative_to(PROJECT_ROOT.resolve()))
    except ValueError:
        return str(path.resolve())


def _hash_stem(filename: str) -> str:
    """Hash part of a stored filename: ``<hash>-thumb.jpg`` -> ``<hash>``."""
    stem = Path(filename).stem
    return stem[:-len("-thumb")] if stem.endswith("-thumb") else stem


def store_image(article: Article, image_info: dict | None,
                derivatives: dict | None = None,
                session: Session | None = None,
                settings: Settings | None = None,
                role: str = "hero") -> dict:
    """Store (or measure-only record) an article's image.

    ``article`` must be attached to ``session`` (or ``session`` is
    taken from it). ``image_info`` is the picker's dict
    (``url`` / ``width`` / ``height`` / ``kind`` / ``source``, plus
    optional ``credits`` and ``content_type``). ``derivatives`` is the
    :func:`image_processor.process_image` result (``standard`` /
    ``thumbnail`` bytes + ``original_sha256``); it may be None for a
    measure-only call, in which case no file can be written.

    Returns ``{"stored", "image_id", "local_path", "standard_path",
    "thumbnail_path", "sha256", "reason"}`` — ``stored`` is True only
    when files were written (or already existed for the same hash);
    ``local_path`` is the repo-relative standard path or None.
    Flushes; the caller commits.
    """
    settings = settings or load_settings()
    session = session or object_session(article)
    if session is None:
        raise ValueError("store_image needs a session: pass one or use "
                         "an article attached to a session")
    if not image_info or not image_info.get("url"):
        return {"stored": False, "image_id": None, "local_path": None,
                "standard_path": None, "thumbnail_path": None,
                "sha256": None, "reason": "no_image"}
    session.flush()
    source = (session.get(Source, article.source_id)
              if article.source_id is not None else None)
    can_store = _can_store_files(source, session)
    sha256 = (derivatives or {}).get("original_sha256")
    stored = False
    reason = "measure_only"
    local_path = None
    standard_path = None
    thumbnail_path = None

    if can_store and derivatives is not None and sha256:
        images_dir = Path(settings.images_dir)
        images_dir.mkdir(parents=True, exist_ok=True)
        hash16 = sha256[:16]
        # Phase 11: filenames are hash-derived, but the join still
        # goes through the traversal guard — a stored path must
        # never escape the images directory.
        standard_path = safe_join(images_dir, f"{hash16}.jpg")
        thumbnail_path = safe_join(images_dir, f"{hash16}-thumb.jpg")
        # Skip the write when the hash already exists (same image from
        # another URL stores once); never overwrite an existing file.
        if not standard_path.exists():
            standard_path.write_bytes(derivatives["standard"]["bytes"])
        if not thumbnail_path.exists():
            thumbnail_path.write_bytes(derivatives["thumbnail"]["bytes"])
        local_path = _relative_path(standard_path)
        stored = True
        reason = "stored"
    elif can_store and derivatives is None:
        reason = "measure_only_no_derivatives"
    elif not can_store:
        reason = "measure_only_permission"

    permission_status = _BASIS_TO_STATUS.get(
        _permission_basis(source, session), "unknown")
    file_size = None
    if derivatives is not None:
        file_size = derivatives.get("original_size_bytes")
    if file_size is None:
        file_size = image_info.get("file_size_bytes") or image_info.get("bytes")
    content_type = image_info.get("content_type")
    if content_type is None and stored:
        content_type = "image/jpeg"  # derivatives are always JPEG
    credits = image_info.get("credits") or image_info.get("credit")

    existing = session.query(Image).filter(
        Image.url == image_info["url"]).first()
    if existing is None:
        existing = Image(
            url=image_info["url"],
            width=image_info.get("width"), height=image_info.get("height"),
            file_size_bytes=file_size, content_type=content_type,
            credits=credits, permission_status=permission_status,
            local_path=local_path,
            source_id=source.id if source is not None else article.source_id,
        )
        session.add(existing)
        session.flush()
    else:
        existing.width = image_info.get("width") or existing.width
        existing.height = image_info.get("height") or existing.height
        if file_size is not None:
            existing.file_size_bytes = file_size
        if content_type is not None:
            existing.content_type = content_type
        if credits:
            existing.credits = credits
        existing.permission_status = permission_status
        if local_path is not None:
            existing.local_path = local_path
        session.flush()

    link = session.query(ArticleImage).filter(
        ArticleImage.article_id == article.id,
        ArticleImage.image_id == existing.id,
        ArticleImage.role == role).first()
    if link is None:
        session.add(ArticleImage(
            article_id=article.id, image_id=existing.id,
            role=role, position=0))
        session.flush()

    return {"stored": stored, "image_id": existing.id,
            "local_path": existing.local_path,
            "standard_path": str(standard_path) if standard_path else None,
            "thumbnail_path": str(thumbnail_path) if thumbnail_path else None,
            "sha256": sha256, "reason": reason}


def get_image_path(image_row: Image, settings: Settings | None = None) -> Path | None:
    """The filesystem path of a stored image row's standard derivative,
    or None when the row has no local file (measure-only record).

    Phase 11: the stored ``local_path`` is resolved through the
    traversal guard — a hostile value in the database can never
    resolve outside the project root.
    """
    _settings = settings or load_settings()
    if image_row is None or not image_row.local_path:
        return None
    path = Path(image_row.local_path)
    if path.is_absolute():
        return path
    return safe_join(PROJECT_ROOT, image_row.local_path)


def prune_orphans(session: Session, settings: Settings | None = None,
                  images_dir: Path | None = None) -> list[Path]:
    """List stored files with no database row. REPORT-ONLY: this never
    deletes anything in this phase.

    A file is an orphan when neither its own path nor its content hash
    (the filename stem, ignoring a ``-thumb`` suffix) appears in any
    ``images.local_path``. Returns the orphan paths, sorted.
    """
    settings = settings or load_settings()
    directory = Path(images_dir) if images_dir is not None else Path(settings.images_dir)
    if not directory.is_dir():
        return []
    known_paths = set()
    known_hashes = set()
    session.flush()
    for (local_path,) in session.query(Image.local_path).filter(
            Image.local_path.isnot(None)).all():
        if not local_path:
            continue
        known_paths.add(str((PROJECT_ROOT / local_path).resolve())
                        if not Path(local_path).is_absolute()
                        else str(Path(local_path).resolve()))
        known_hashes.add(_hash_stem(Path(local_path).name))
    orphans: list[Path] = []
    for entry in sorted(directory.iterdir()):
        if not entry.is_file():
            continue
        if str(entry.resolve()) in known_paths:
            continue
        if _hash_stem(entry.name) in known_hashes:
            continue  # a -thumb whose standard file has a row, etc.
        orphans.append(entry)
    return orphans
