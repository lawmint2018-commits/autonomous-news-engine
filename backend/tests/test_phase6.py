"""Phase 6 tests — image processing (spec 13).

Test IDs (T6.x) match the Phase 6 report table. All tests are local:
no network calls — image bytes are generated with Pillow, fetches are
faked, and the picker is driven by an injected ``measure`` callable
or by a supplied ``tried`` list. Every database is a tmp file
(migrated with 0001 + 0002). The only live-network check is the
separate live integration script (``live_phase6_check.py``), which
runs against the same real public URLs Phase 5 used and a scratch DB
— never the production ``data/ane.db``.
"""

import hashlib
import io
import uuid
from pathlib import Path

import pytest
from PIL import Image as PILImage

from backend.app import migrate as migrate_mod
from backend.app.config import load_settings
from backend.app.database import get_engine, get_session
from backend.app.models import (
    Article,
    ArticleImage,
    ArticleMetadata,
    Image,
    Source,
)
from backend.app.services import article_extractor as extractor_svc
from backend.app.services import image_discovery, image_picker, image_store
from backend.app.services.article_discovery import make_slug
from backend.app.services.fingerprints import exact_fingerprint
from backend.app.services.image_processor import process_image
from backend.app.services.image_validator import MAX_IMAGE_BYTES, validate_image
from backend.app.services.source_manager import add_source


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

def _image_bytes(width, height, fmt="JPEG", color=(200, 30, 30),
                 exif_orientation=None):
    """Pillow-generated image bytes (a real image, no fixture files)."""
    img = PILImage.new("RGB", (width, height), color)
    buf = io.BytesIO()
    kwargs = {}
    if exif_orientation is not None:
        exif = PILImage.Exif()
        exif[274] = exif_orientation  # 274 = Orientation tag
        kwargs["exif"] = exif
    img.save(buf, format=fmt, **kwargs)
    return buf.getvalue()


def _fake_measure(mapping):
    """measure(url) -> (width, height, error) from a URL->(w, h) map."""
    def measure(url):
        dims = mapping.get(url)
        if dims is None:
            return None, None, "HTTP 404"
        return dims[0], dims[1], None
    return measure


def _html_declared(declared_url, declared_w_note="", body_urls=()):
    imgs = "".join(
        f'<img src="{u}">' for u in body_urls)
    return (
        '<html><head>'
        f'<meta property="og:image" content="{declared_url}">'
        '</head><body>'
        f'<h1>Story{declared_w_note}</h1>{imgs}'
        '</body></html>')


class _FakeFetchResult:
    def __init__(self, http_status=200, content=b"", error=None,
                 content_type=None):
        self.http_status = http_status
        self.content = content
        self.error = error
        self.content_type = content_type


class _FakeFetcher:
    def __init__(self, result):
        self.result = result

    def fetch(self, url):
        return self.result


def _migrated_db(tmp_path):
    db_path = tmp_path / "test.db"
    migrate_mod.migrate(db_path)
    return db_path


def _session(db_path):
    return get_session(get_engine(load_settings(env={}), db_path=db_path))


def _make_source(session, slug, full_text=False, images=False,
                 basis="terms", notes=None):
    return add_source(
        session, name=f"Source {slug}", slug=slug,
        feed_url=f"https://example.com/{slug}.xml",
        permission_full_text=full_text, permission_images=images,
        permission_basis=basis, permission_notes=notes)


def _make_article(session, source, title, url, content_mode="B"):
    article = Article(
        source_id=source.id, canonical_url=url, normalized_url=url,
        original_url=url, slug=make_slug(title, url), title=title,
        fingerprint=exact_fingerprint(url, title),
        public_id=uuid.uuid4().hex,
        processing_status="discovered", content_mode=content_mode,
        permission_full_text=bool(source.permission_full_text),
        permission_images=bool(source.permission_images))
    session.add(article)
    session.flush()
    session.add(ArticleMetadata(article_id=article.id, author="Test Author"))
    session.flush()
    return article


def _settings_with_images_dir(tmp_path):
    return load_settings(
        env={"ANE_IMAGES_DIR": str(tmp_path / "images")})


# ---------------------------------------------------------------------------
# T6.1–T6.9 — validator
# ---------------------------------------------------------------------------

def test_t6_1_validator_accepts_valid_jpeg():
    raw = _image_bytes(1200, 675, "JPEG")
    result = validate_image("https://example.com/photo.jpg", session_bytes=raw)
    assert result["ok"] is True
    assert result["width"] == 1200 and result["height"] == 675
    assert result["format"] == "jpeg"
    assert result["bytes"] == len(raw)
    assert result["sha256"] == hashlib.sha256(raw).hexdigest()
    assert result["error"] is None


def test_t6_2_validator_accepts_valid_png():
    raw = _image_bytes(800, 600, "PNG", color=(30, 120, 200))
    result = validate_image("https://example.com/photo.png", session_bytes=raw)
    assert result["ok"] is True
    assert (result["width"], result["height"]) == (800, 600)
    assert result["format"] == "png"


def test_t6_3_validator_accepts_valid_webp():
    raw = _image_bytes(640, 480, "WEBP", color=(30, 200, 90))
    result = validate_image("https://example.com/photo.webp", session_bytes=raw)
    assert result["ok"] is True
    assert (result["width"], result["height"]) == (640, 480)
    assert result["format"] == "webp"


def test_t6_4_validator_rejects_html_as_image():
    html = b"<html><body><h1>Not an image</h1></body></html>"
    result = validate_image("https://example.com/photo.jpg", session_bytes=html)
    assert result["ok"] is False
    assert "unrecognized" in result["error"]
    # Same rejection via the fetch path, where the server claims HTML.
    fetcher = _FakeFetcher(_FakeFetchResult(
        http_status=200, content=html, content_type="text/html"))
    result2 = validate_image("https://example.com/photo.jpg", fetcher=fetcher)
    assert result2["ok"] is False
    assert "text/html" in result2["error"]


def test_t6_5_validator_rejects_svg():
    svg = (b'<svg xmlns="http://www.w3.org/2000/svg" width="100" '
           b'height="100"><rect width="100" height="100"/></svg>')
    result = validate_image("https://example.com/logo.svg", session_bytes=svg)
    assert result["ok"] is False
    assert result["error"] is not None
    fetcher = _FakeFetcher(_FakeFetchResult(
        http_status=200, content=svg, content_type="image/svg+xml"))
    result2 = validate_image("https://example.com/logo.svg", fetcher=fetcher)
    assert result2["ok"] is False
    assert "image/svg+xml" in result2["error"]


def test_t6_6_validator_rejects_corrupt_bytes():
    # JPEG magic, then garbage Pillow cannot decode.
    raw = b"\xff\xd8\xff\xe0" + b"\x00" * 100
    result = validate_image("https://example.com/broken.jpg", session_bytes=raw)
    assert result["ok"] is False
    assert "corrupt" in result["error"]
    # And bytes that are not an image at all.
    result2 = validate_image("https://example.com/broken.jpg",
                             session_bytes=b"this is not an image at all")
    assert result2["ok"] is False


def test_t6_7_validator_rejects_oversize():
    raw = _image_bytes(200, 150, "JPEG")
    padded = raw + b"\x00" * (MAX_IMAGE_BYTES + 1)
    assert len(padded) > MAX_IMAGE_BYTES
    result = validate_image("https://example.com/huge.jpg", session_bytes=padded)
    assert result["ok"] is False
    assert "oversize" in result["error"]


def test_t6_8_validator_rejects_wrong_magic_bytes():
    # PNG bytes served with a JPEG Content-Type: magic must match claim.
    png = _image_bytes(100, 100, "PNG")
    fetcher = _FakeFetcher(_FakeFetchResult(
        http_status=200, content=png, content_type="image/jpeg"))
    result = validate_image("https://example.com/photo.jpg", fetcher=fetcher)
    assert result["ok"] is False
    assert "magic_mismatch" in result["error"]


def test_t6_9_validator_fetch_path_and_bad_url():
    jpeg = _image_bytes(400, 300, "JPEG")
    ok_fetcher = _FakeFetcher(_FakeFetchResult(
        http_status=200, content=jpeg, content_type="image/jpeg"))
    result = validate_image("https://example.com/photo.jpg", fetcher=ok_fetcher)
    assert result["ok"] is True
    assert (result["width"], result["height"]) == (400, 300)

    not_found = _FakeFetcher(_FakeFetchResult(
        http_status=404, content=b"", content_type="text/html"))
    result2 = validate_image("https://example.com/missing.jpg",
                             fetcher=not_found)
    assert result2["ok"] is False
    assert result2["error"] == "http_404"

    result3 = validate_image("ftp://example.com/photo.jpg", session_bytes=jpeg)
    assert result3["ok"] is False
    assert "invalid_url" in result3["error"]


# ---------------------------------------------------------------------------
# T6.10–T6.14 — processor
# ---------------------------------------------------------------------------

def test_t6_10_processor_resize_keeps_aspect():
    raw = _image_bytes(2000, 1000, "JPEG")
    out = process_image(raw)
    assert out["original_width"] == 2000 and out["original_height"] == 1000
    assert (out["standard"]["width"], out["standard"]["height"]) == (1200, 600)
    assert out["standard"]["format"] == "jpeg"
    assert out["standard"]["size_bytes"] == len(out["standard"]["bytes"])
    assert (out["thumbnail"]["width"], out["thumbnail"]["height"]) == (400, 200)


def test_t6_11_processor_never_upscales_small_image():
    raw = _image_bytes(800, 400, "JPEG")
    out = process_image(raw)
    # Standard keeps the original 800 px width (no upscale to 1200);
    # the thumbnail still scales down to 400.
    assert (out["standard"]["width"], out["standard"]["height"]) == (800, 400)
    assert (out["thumbnail"]["width"], out["thumbnail"]["height"]) == (400, 200)


def test_t6_12_processor_thumbnail_dims():
    raw = _image_bytes(1600, 900, "PNG")
    out = process_image(raw)
    assert (out["thumbnail"]["width"], out["thumbnail"]["height"]) == (400, 225)
    assert out["thumbnail"]["format"] == "jpeg"
    # The thumbnail is a real JPEG of the stated size.
    with PILImage.open(io.BytesIO(out["thumbnail"]["bytes"])) as thumb:
        assert thumb.size == (400, 225)
        assert thumb.format == "JPEG"


def test_t6_13_processor_applies_exif_transpose():
    # Orientation 6 = rotate 90 deg clockwise: a stored 100x50 image
    # displays as 50x100 once the orientation is applied.
    raw = _image_bytes(100, 50, "JPEG", exif_orientation=6)
    out = process_image(raw)
    assert (out["original_width"], out["original_height"]) == (50, 100)
    assert (out["standard"]["width"], out["standard"]["height"]) == (50, 100)
    assert (out["thumbnail"]["width"], out["thumbnail"]["height"]) == (50, 100)


def test_t6_14_processor_dedupe_same_bytes_same_hash():
    raw = _image_bytes(1200, 675, "JPEG")
    first = process_image(raw)
    second = process_image(raw)
    assert first["original_sha256"] == second["original_sha256"]
    assert first["original_sha256"] == hashlib.sha256(raw).hexdigest()
    other = process_image(_image_bytes(1200, 675, "JPEG", color=(10, 10, 200)))
    assert other["original_sha256"] != first["original_sha256"]


def test_t6_14b_processor_rejects_invalid_bytes():
    with pytest.raises(ValueError):
        process_image(b"not an image")


# ---------------------------------------------------------------------------
# T6.15–T6.19 — picker relevance + discovery
# ---------------------------------------------------------------------------

def test_t6_15_picker_declared_beats_decorative():
    declared = "https://example.com/apod-figure.jpg"
    decorative = "https://example.com/moonrise.jpg"
    html = _html_declared(declared, body_urls=[decorative])
    measure = _fake_measure({declared: (1200, 675), decorative: (6016, 4016)})
    picked = image_picker.pick_article_image(
        html, "https://example.com/article", measure=measure)
    assert picked is not None
    assert picked["url"] == declared
    assert (picked["width"], picked["height"]) == (1200, 675)
    assert picked["kind"] == "og:image"
    assert picked["source"] == "declared"
    assert len(picked["tried"]) == 2


def test_t6_16_picker_no_declared_largest_fallback():
    small = "https://example.com/small.jpg"
    big = "https://example.com/big.jpg"
    html = ('<html><body>'
            f'<img src="{small}"><img src="{big}">'
            '</body></html>')
    measure = _fake_measure({small: (800, 450), big: (1920, 1080)})
    picked = image_picker.pick_article_image(
        html, "https://example.com/article", measure=measure)
    assert picked is not None
    assert picked["url"] == big
    assert picked["source"] == "fallback"
    assert picked["kind"] == "img-src"


def test_t6_17_picker_declared_below_hd_fallback_wins():
    declared = "https://example.com/declared-small.jpg"
    fallback = "https://example.com/body-big.jpg"
    html = _html_declared(declared, body_urls=[fallback])
    measure = _fake_measure({declared: (800, 450), fallback: (1920, 1080)})
    picked = image_picker.pick_article_image(
        html, "https://example.com/article", measure=measure)
    assert picked is not None
    assert picked["url"] == fallback
    assert picked["source"] == "fallback"


def test_t6_18_picker_feed_only_when_page_has_none():
    feed = "https://example.com/feed-image.jpg"
    html = "<html><body><p>No images on this page at all.</p></body></html>"
    measure = _fake_measure({feed: (1200, 800)})
    picked = image_picker.pick_article_image(
        html, "https://example.com/article", feed_image=feed, measure=measure)
    assert picked is not None
    assert picked["url"] == feed
    assert picked["source"] == "feed"
    assert picked["kind"] == "feed-media"
    # No feed image either: nothing to pick.
    assert image_picker.pick_article_image(
        html, "https://example.com/article", measure=measure) is None


def test_t6_18b_picker_uses_supplied_tried_without_measuring():
    declared = "https://example.com/apod-figure.jpg"
    decorative = "https://example.com/moonrise.jpg"
    html = _html_declared(declared, body_urls=[decorative])
    tried = [{"kind": "og:image", "url": declared, "width": 1200, "height": 675},
             {"kind": "img-src", "url": decorative, "width": 6016, "height": 4016}]

    def exploding_measure(url):  # must never be called
        raise AssertionError(f"measure called for {url}")

    picked = image_picker.pick_article_image(
        html, "https://example.com/article",
        measure=exploding_measure, tried=tried)
    assert picked is not None
    assert picked["url"] == declared
    assert picked["source"] == "declared"
    assert len(picked["tried"]) == 2


def test_t6_19_discovery_returns_ranked_measured_list():
    declared = "https://example.com/apod-figure.jpg"
    decorative = "https://example.com/moonrise.jpg"
    html = _html_declared(declared, body_urls=[decorative])
    measure = _fake_measure({declared: (1200, 675), decorative: (6016, 4016)})
    found = image_discovery.discover_images(
        html, "https://example.com/article", measure=measure)
    # Discovery ranks by size only (relevance is the picker's job):
    # the decorative 6016 px image comes first here.
    assert [f["url"] for f in found] == [decorative, declared]
    assert found[0]["width"] == 6016
    assert found[1]["kind"] == "og:image"


# ---------------------------------------------------------------------------
# T6.20–T6.22 — store
# ---------------------------------------------------------------------------

def test_t6_20_store_hash_filename_and_skip_if_exists(tmp_path):
    db_path = _migrated_db(tmp_path)
    settings = _settings_with_images_dir(tmp_path)
    raw = _image_bytes(1600, 900, "JPEG")
    derivatives = process_image(raw, settings=settings)
    image_info = {"url": "https://example.com/nasa.jpg", "width": 1600,
                  "height": 900, "kind": "og:image", "source": "declared"}
    with _session(db_path) as session:
        source = _make_source(session, "nasa-test", full_text=True,
                              images=True, basis="public_domain",
                              notes="US federal public domain.")
        article = _make_article(session, source, "NASA headline",
                                "https://example.com/nasa/1", content_mode="A")
        first = image_store.store_image(article, image_info, derivatives,
                                        session=session, settings=settings)
        assert first["stored"] is True
        assert first["sha256"] == hashlib.sha256(raw).hexdigest()
        assert first["local_path"] is not None
        assert first["local_path"].endswith(
            f"{hashlib.sha256(raw).hexdigest()[:16]}.jpg")
        standard = Path(first["standard_path"])
        thumb = Path(first["thumbnail_path"])
        assert standard.exists() and thumb.exists()
        assert thumb.name.endswith("-thumb.jpg")
        with PILImage.open(standard) as std_img:
            assert std_img.size == (1200, 675)
        first_bytes = standard.read_bytes()
        # Second store of the same bytes: same hash, no rewrite, one row.
        second = image_store.store_image(article, image_info, derivatives,
                                         session=session, settings=settings)
        assert second["stored"] is True
        assert second["local_path"] == first["local_path"]
        assert standard.read_bytes() == first_bytes
        assert session.query(Image).count() == 1
        assert session.query(ArticleImage).filter(
            ArticleImage.article_id == article.id).count() == 1
        row = session.query(Image).first()
        assert row.local_path == first["local_path"]
        assert row.width == 1600 and row.height == 900
        assert image_store.get_image_path(row, settings=settings) == standard


def test_t6_21_store_mode_b_measures_but_does_not_store(tmp_path):
    db_path = _migrated_db(tmp_path)
    settings = _settings_with_images_dir(tmp_path)
    raw = _image_bytes(1600, 900, "JPEG")
    derivatives = process_image(raw, settings=settings)
    image_info = {"url": "https://example.com/bbc.jpg", "width": 1600,
                  "height": 900, "kind": "og:image", "source": "declared"}
    with _session(db_path) as session:
        source = _make_source(session, "bbc-test")  # Mode B, images False
        article = _make_article(session, source, "BBC headline",
                                "https://example.com/bbc/1")
        result = image_store.store_image(article, image_info, derivatives,
                                         session=session, settings=settings)
        assert result["stored"] is False
        assert result["local_path"] is None
        assert result["reason"] == "measure_only_permission"
        images_dir = tmp_path / "images"
        assert not images_dir.exists() or not list(images_dir.iterdir())
        # The remote URL + measured dims ARE recorded, for attribution.
        row = session.query(Image).filter(
            Image.url == "https://example.com/bbc.jpg").first()
        assert row is not None
        assert row.width == 1600 and row.height == 900
        assert row.local_path is None
        assert image_store.get_image_path(row, settings=settings) is None


def test_t6_22_store_prune_orphans_lists_only_orphans(tmp_path):
    db_path = _migrated_db(tmp_path)
    settings = _settings_with_images_dir(tmp_path)
    raw = _image_bytes(1600, 900, "JPEG")
    derivatives = process_image(raw, settings=settings)
    image_info = {"url": "https://example.com/nasa.jpg", "width": 1600,
                  "height": 900, "kind": "og:image", "source": "declared"}
    with _session(db_path) as session:
        source = _make_source(session, "nasa-test", full_text=True,
                              images=True, basis="public_domain")
        article = _make_article(session, source, "NASA headline",
                                "https://example.com/nasa/1", content_mode="A")
        stored = image_store.store_image(article, image_info, derivatives,
                                         session=session, settings=settings)
        images_dir = tmp_path / "images"
        orphan = images_dir / "deadbeefdeadbeef.jpg"
        orphan.write_bytes(b"orphan")
        orphans = image_store.prune_orphans(session, settings=settings)
        assert orphans == [orphan]
        # The stored standard + thumb files are not orphans.
        assert Path(stored["standard_path"]) not in orphans
        assert Path(stored["thumbnail_path"]) not in orphans


# ---------------------------------------------------------------------------
# T6.23 — extractor wiring (relevance pick replaces the ladder pick)
# ---------------------------------------------------------------------------

def test_t6_23_extractor_uses_relevance_pick(tmp_path, monkeypatch):
    db_path = _migrated_db(tmp_path)
    declared = "https://example.com/apod-figure.jpg"
    decorative = "https://example.com/moonrise.jpg"
    html = _html_declared(declared, body_urls=[decorative])
    words = ("word " * 250).strip()

    def fake_extract(url, feed_image=None, allow_jina=True):
        return {
            "url": url, "text": words, "words": 250,
            "extractor": "trafilatura", "trafilatura_words": 250,
            "readability_words": 0, "jina_raw_words": 0,
            "jina_cleaned_words": 0, "fetch_status": 200, "error": None,
            # The ladder's pick: the largest measured image (decorative).
            "image": {"url": decorative, "width": 6016, "height": 4016,
                      "kind": "img-src"},
            "image_tried": [
                {"kind": "og:image", "url": declared, "width": 1200,
                 "height": 675},
                {"kind": "img-src", "url": decorative, "width": 6016,
                 "height": 4016}],
            "html": html, "final_url": url,
        }

    monkeypatch.setattr(extractor_svc, "extract_url", fake_extract)
    extractor_svc.reset_jina_budget()
    with _session(db_path) as session:
        source = _make_source(session, "nasa-test", full_text=True,
                              images=True, basis="public_domain")
        article = _make_article(session, source, "NASA headline",
                                "https://example.com/nasa/9", content_mode="A")
        result = extractor_svc.extract_article(
            article, source, session, settings=load_settings(env={}))
        assert result["status"] == "extracted"
        # Relevance, not size: the declared APOD figure wins.
        assert result["image"]["url"] == declared
        assert result["image"]["source"] == "declared"
        assert result["image_stored"]["url"] == declared
        row = session.query(Image).filter(Image.url == declared).first()
        assert row is not None
        assert session.query(Image).filter(Image.url == decorative).count() == 0


# ---------------------------------------------------------------------------
# T6.24 — Mode C store: files ARE written (owner order 2026-11-29)
# ---------------------------------------------------------------------------

def test_t6_24_store_mode_c_writes_files(tmp_path):
    """T6.24: a Mode C source stores its image locally (standard +
    thumbnail files on disk, local_path set, hero link) even though
    its images permission row refuses republication — the owner
    order overrides that refusal for the image alone. Mode B stays
    measure-only (T6.21); Mode A unchanged (T6.20)."""
    db_path = _migrated_db(tmp_path)
    settings = _settings_with_images_dir(tmp_path)
    raw = _image_bytes(1600, 900, "JPEG")
    derivatives = process_image(raw, settings=settings)
    image_info = {"url": "https://example.com/wire.jpg", "width": 1600,
                  "height": 900, "kind": "og:image", "source": "declared"}
    with _session(db_path) as session:
        source = add_source(
            session, name="Source wire-test", slug="wire-test",
            feed_url="https://example.com/wire-test.xml",
            permission_full_text=False, permission_images=False,
            permission_basis="terms",
            publication_rules={"content_mode": "C"})
        article = _make_article(session, source, "Wire headline",
                                "https://example.com/wire/1",
                                content_mode="C")
        result = image_store.store_image(article, image_info, derivatives,
                                         session=session, settings=settings)
        assert result["stored"] is True
        assert result["reason"] == "stored"
        assert result["local_path"] is not None
        assert result["local_path"].endswith(
            f"{hashlib.sha256(raw).hexdigest()[:16]}.jpg")
        assert Path(result["standard_path"]).exists()
        assert Path(result["thumbnail_path"]).exists()
        row = session.query(Image).filter(
            Image.url == "https://example.com/wire.jpg").one()
        assert row.local_path == result["local_path"]
        assert row.width == 1600 and row.height == 900
        assert session.query(ArticleImage).filter(
            ArticleImage.article_id == article.id,
            ArticleImage.image_id == row.id,
            ArticleImage.role == "hero").count() == 1
