"""Phase 26 tests (2026-12-01): re-host Mode R feed images.

The owner reports most article images on the site are broken.
Diagnosis: 67 of 76 live images were hotlinked straight from
four publisher CDNs (Guardian 30, BBC 16, CNN 12, Al Jazeera 9).
The URLs return HTTP 200 from the VM, but on the owner's phone
in Pakistan those cross-origin fetches are slow/failing, so the
browser shows most images broken. BBC images were 240 px
thumbnails, Guardian 700x560.

The fix (owner order 2026-12-01): NO hotlink ships, ever. The
feed fallback is downloaded and stored locally at the best
resolution the source URL allows (BBC 1024, CNN 1200, Guardian
700 — its signed URL cannot be enlarged — Al Jazeera 1920), and
both gates refuse a remote-only Mode R image.

* T26.1 — feed URL upgrade: BBC ``/standard/<n>/`` -> 1024,
  CNN ``q=w_<n>`` -> 1200, Guardian/Al Jazeera unchanged.
* T26.2 — ``store_feed_image``: downloads (upgraded URL first,
  original as fallback), stores at native resolution with a
  ``-thumb`` sibling, returns kind "feed" with local_path; None
  when the download fails or the image is too narrow.
* T26.3 — the image chain's feed leg stores the feed image
  (mocked download) and parks image-pending when the download
  fails — never a hotlink.
* T26.4 — the worker's feed branch stores a feed local_path and
  parks image-pending when the feed image has no local_path.
* T26.5 — the newsroom prefers a stored image over a remote
  feed URL, and ``verify_newsroom`` flags a remote-only Mode R
  image.
* T26.6 — the deploy gate (``verify_published_articles``):
  a stored feed image at 700 px passes, below 700 fails;
  Commons/Openverse still need 1000 px; a remote-only Mode R
  image is an offender.
* T26.7 — ``verify_newsroom``: a raw-host stored image at 700 px
  passes, below 700 fails, a remote image fails.
"""

from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image as PILImage

from backend.app import migrate as migrate_mod
from backend.app.config import load_settings
from backend.app.database import get_engine, get_session
from backend.app.models import Article, Source
from backend.app.services import rewrite_worker as worker_mod
from backend.app.services.rewrite_images import (
    FEED_MIN_WIDTH_PX,
    RewriteImage,
    _upgrade_feed_url,
    fetch_rewrite_image,
    store_feed_image,
)
from backend.app.services.rewrite_providers import ProviderResult
from backend.app.sitegen.build import verify_published_articles
from backend.app.sitegen.newsroom import (
    build_newsroom,
    verify_newsroom,
)

SETTINGS = load_settings(env={})
PROJECT_ROOT = Path(__file__).resolve().parents[2]

TITLE = "Spain election: Socialists win narrow victory in Madrid"
SOURCE_TEXT = (
    "Spain held a general election on Sunday and the Socialists won a "
    "narrow victory in Madrid after a tense campaign. The prime "
    "minister said the result showed voters wanted stability and "
    "promised to form a government quickly. Opposition parties "
    "disputed the count in several districts and said they would "
    "challenge the outcome in court. Turnout reached 71 percent, "
    "officials said, the highest in a decade. Markets reacted calmly "
    "on Monday morning as investors awaited the new cabinet. The "
    "election commission confirmed the final tally late on Sunday "
    "night after counting postal ballots from abroad. Analysts said "
    "the narrow margin would make governing difficult and that "
    "coalition talks could last for weeks. The new parliament meets "
    "for the first time next month to elect a speaker. Under the "
    "electoral system, seats are allocated by province, which rewards "
    "parties with broad support across the country rather than votes "
    "concentrated in a single region. The Socialists improved on "
    "their result from the previous election four years ago, when "
    "they finished second, while the main opposition party lost "
    "seats in the south and in rural areas. Small regional parties "
    "won a handful of seats and are expected to play a decisive role "
    "in the talks, since neither large bloc holds a majority on its "
    "own. The outgoing cabinet will remain in office in a caretaker "
    "role until a new government is sworn in, and the king is "
    "expected to begin consultations with party leaders this week."
)

GOOD_REWRITE = (
    "Spain election Socialists Madrid victory\n\n"
    "Voters in Spain handed the Socialists a slim win in Madrid on "
    "Sunday, closing a hard-fought election campaign with a result "
    "that leaves the country's politics finely balanced.\n\n"
    "What the result means\n\n"
    "The prime minister welcomed the outcome as a call for steady "
    "government and pledged to put a cabinet together without delay, "
    "while rival parties questioned tallies in a handful of areas "
    "and signalled they may take their complaints to the courts.\n\n"
    "Turnout and the road ahead\n\n"
    "About 71 in every 100 eligible voters cast a ballot, the "
    "strongest participation in ten years, and the count was only "
    "settled late on Sunday once postal votes from overseas had been "
    "added. Financial markets stayed calm on Monday as traders waited "
    "to see who would join the new government, and observers warned "
    "that talks between parties could drag on for weeks given how "
    "tight the margin is. The new parliament gathers next month to "
    "choose its speaker, and the shape of the coming coalition will "
    "decide how much of the winner's programme can actually pass.\n\n"
    "For Madrid, the narrow Spain election win means weeks of "
    "negotiation before a stable government takes shape, with the "
    "Socialists needing partners to turn their victory into laws. "
    "Regional parties, whose handful of seats now hold the balance, "
    "will be courted by both large blocs in the days ahead."
)


def _jpeg_bytes(width: int = 1280, height: int = 720) -> bytes:
    buf = io.BytesIO()
    PILImage.new("RGB", (width, height), (20, 40, 90)).save(buf, "JPEG")
    return buf.getvalue()


def _words(text: str) -> int:
    return len(text.split())


# --- T26.1: feed URL upgrade ---------------------------------------------


def test_upgrade_feed_url_bbc_cnn_guardian_aljazeera():
    bbc = ("https://ichef.bbci.co.uk/ace/standard/240/cpsprodpb/7586/"
           "live/0cd05a20-ed4a-11f1-a094-5fdc692f3e33.jpg")
    assert _upgrade_feed_url(bbc) == (
        "https://ichef.bbci.co.uk/ace/standard/1024/cpsprodpb/7586/"
        "live/0cd05a20-ed4a-11f1-a094-5fdc692f3e33.jpg")
    cnn = ("https://media.cnn.com/api/v1/images/stellar/prod/"
           "2026-11-30t135808z-1318199416-rc2dyoagfx5q-rtrmadp-3-mexico"
           "-quake.JPG?c=original&q=w_800")
    assert _upgrade_feed_url(cnn).endswith("q=w_1200")
    # Already at the target: unchanged (idempotent).
    assert _upgrade_feed_url(
        "https://media.cnn.com/x.jpg?c=original&q=w_1200").endswith(
            "q=w_1200")
    guardian = ("https://i.guim.co.uk/img/media/ff433c4bb333e8881edc2d0d0"
                "584e06bed513970/592_0_1808_1447/master/1808.jpg?"
                "width=700&quality=85&auto=format&fit=max&s=abc123")
    assert _upgrade_feed_url(guardian) == guardian  # signed: untouched
    aj = ("https://www.aljazeera.com/wp-content/uploads/2026/12/"
          "x.jpg?resize=1920%2C1440")
    assert _upgrade_feed_url(aj) == aj
    other = "https://example.com/feed.jpg"
    assert _upgrade_feed_url(other) == other


# --- T26.2: store_feed_image ---------------------------------------------


def test_store_feed_image_downloads_upgraded_first(tmp_path):
    seen: list[str] = []

    def download(url):
        seen.append(url)
        return _jpeg_bytes(1024, 576)

    stored = store_feed_image(
        "https://ichef.bbci.co.uk/ace/standard/240/cpsprodpb/x.jpg",
        tmp_path, download=download)
    assert stored is not None
    assert stored.kind == "feed"
    assert stored.local_path == (
        "storage/images/rewrite-feed-"
        + __import__("hashlib").sha256(
            b"https://ichef.bbci.co.uk/ace/standard/240/cpsprodpb/x.jpg"
            ).hexdigest()[:16] + ".jpg")
    assert stored.width == 1024 and stored.height == 576
    assert (tmp_path / Path(stored.local_path).name).is_file()
    # The -thumb sibling exists (max 400 px wide).
    thumb = tmp_path / (Path(stored.local_path).stem + "-thumb.jpg")
    assert thumb.is_file()
    with PILImage.open(thumb) as im:
        assert im.width == 400
    # The upgraded URL was tried (only it — it succeeded).
    assert seen == ["https://ichef.bbci.co.uk/ace/standard/1024/"
                    "cpsprodpb/x.jpg"]


def test_store_feed_image_falls_back_to_original(tmp_path):
    seen: list[str] = []

    def download(url):
        seen.append(url)
        # The upgraded URL fails; the original succeeds.
        return _jpeg_bytes(1200, 675) if "w_800" in url else None

    stored = store_feed_image(
        "https://media.cnn.com/api/v1/images/stellar/x.JPG?"
        "c=original&q=w_800",
        tmp_path, download=download)
    assert stored is not None and stored.width == 1200
    assert seen[0].endswith("q=w_1200")
    assert seen[1].endswith("q=w_800")


def test_store_feed_image_returns_none_when_download_fails(tmp_path):
    assert store_feed_image(
        "https://example.com/feed.jpg", tmp_path,
        download=lambda url: None) is None


def test_store_feed_image_refuses_too_narrow(tmp_path):
    # A 699 px image is below the 700 px feed floor.
    assert store_feed_image(
        "https://example.com/feed.jpg", tmp_path,
        download=lambda url: _jpeg_bytes(699, 400)) is None
    assert store_feed_image(
        "https://example.com/feed.jpg", tmp_path,
        download=lambda url: _jpeg_bytes(700, 400)) is not None


# --- T26.3: image chain feed leg ------------------------------------------


def test_image_chain_feed_leg_stores_not_hotlinks(tmp_path):
    img = fetch_rewrite_image(
        title=TITLE, published_at=datetime(2026, 11, 30),
        feed_image_url="https://example.com/feed.jpg",
        images_dir=tmp_path, min_width=1000,
        search_commons=lambda names, kws, pub: None,
        search_openverse=lambda kws, title, mw: None,
        download_feed=lambda url: _jpeg_bytes(1200, 675))
    assert img.kind == "feed"
    assert img.local_path and (tmp_path / Path(img.local_path).name).is_file()
    assert img.url is None  # no hotlink is ever returned
    assert img.width == 1200


def test_image_chain_feed_download_failure_is_image_pending(tmp_path):
    img = fetch_rewrite_image(
        title=TITLE, published_at=datetime(2026, 11, 30),
        feed_image_url="https://example.com/feed.jpg",
        images_dir=tmp_path, min_width=1000,
        search_commons=lambda names, kws, pub: None,
        search_openverse=lambda kws, title, mw: None,
        download_feed=lambda url: None)
    assert img.kind == "" and img.error == "feed image download failed"


# --- T26b: chain legs write thumbnails ------------------------------------
# Live 2026-12-01: 8 stored Commons/Openverse photos had NO -thumb
# sibling (the legs called _measure_and_store but never
# _write_thumb), so their stories shipped no srcset variant.
# The feed leg already wrote one (Phase 26); the other two legs
# must too — the lists pick the 400w thumb candidate.


def _fake_photo(url):
    from types import SimpleNamespace
    return SimpleNamespace(image_url=url, credit="Test Credit")


def test_image_chain_commons_leg_writes_thumb(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "backend.app.services.rewrite_images.commons_images"
        ".download_photo",
        lambda photo: _jpeg_bytes(1200, 675))
    img = fetch_rewrite_image(
        title=TITLE, published_at=datetime(2026, 11, 30),
        feed_image_url=None, images_dir=tmp_path, min_width=1000,
        search_commons=lambda names, kws, pub: _fake_photo(
            "https://upload.wikimedia.org/wikipedia/commons/x.jpg"),
        search_openverse=lambda kws, title, mw: None)
    assert img.kind == "commons" and img.local_path
    assert (tmp_path / Path(img.local_path).name).is_file()
    thumb = tmp_path / (Path(img.local_path).stem + "-thumb.jpg")
    assert thumb.is_file(), "commons leg must write the -thumb sibling"


def test_image_chain_openverse_leg_writes_thumb(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "backend.app.services.rewrite_images.openverse_images"
        ".download_photo",
        lambda photo: _jpeg_bytes(1200, 675))
    img = fetch_rewrite_image(
        title=TITLE, published_at=datetime(2026, 11, 30),
        feed_image_url=None, images_dir=tmp_path, min_width=1000,
        search_commons=lambda names, kws, pub: None,
        search_openverse=lambda kws, title, mw: _fake_photo(
            "https://live.staticflickr.com/x.jpg"))
    assert img.kind == "openverse" and img.local_path
    assert (tmp_path / Path(img.local_path).name).is_file()
    thumb = tmp_path / (Path(img.local_path).stem + "-thumb.jpg")
    assert thumb.is_file(), "openverse leg must write the -thumb sibling"


# --- T26.4: worker feed branch -------------------------------------------


class _FakeProvider:
    name = "fake"

    def __init__(self, text):
        self.text = text

    def rewrite(self, prompt):
        return ProviderResult(ok=True, text=self.text, model="fake")


def _scratch_db(tmp_path):
    db = tmp_path / "ane.db"
    migrate_mod.migrate(db)
    return get_engine(SETTINGS, db_path=db)


def _now_minus(**kwargs):
    return datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(**kwargs)


def _add_article(session, source_id, slug, published_at):
    article = Article(
        source_id=source_id, canonical_url=f"https://example.com/{slug}",
        normalized_url=f"https://example.com/{slug}", slug=slug,
        title=TITLE, fingerprint=f"fp-{slug}",
        summary="Spain held an election and the Socialists won narrowly.",
        content_mode="B", processing_status="extracted",
        published_at=published_at, original_published_at=published_at,
        rewrite_status="pending")
    session.add(article)
    session.flush()
    return article


def test_worker_feed_branch_stores_local_path(tmp_path, monkeypatch):
    engine = _scratch_db(tmp_path)
    monkeypatch.setattr(
        "backend.app.services.rewrite_worker.extraction_mod.extract_url",
        lambda url, **k: {"text": SOURCE_TEXT, "words": _words(SOURCE_TEXT),
                          "fetch_status": 200, "error": None, "html": ""})
    monkeypatch.setattr(
        "backend.app.services.rewrite_worker.fetch_rewrite_image",
        lambda **k: RewriteImage(
            kind="feed", local_path="storage/images/rewrite-feed-abc.jpg",
            width=1200, height=675))
    with get_session(engine) as session:
        src = Source(name="BBC News", slug="bbc-news",
                     feed_url="https://example.com/rss", is_active=True)
        session.add(src)
        session.flush()
        _add_article(session, src.id, "fresh-story", _now_minus(minutes=30))
        session.commit()
    stats = worker_mod.run_rewrite_step(
        engine, SETTINGS, providers=[_FakeProvider(GOOD_REWRITE)],
        max_seconds=60)
    assert stats["done"] == 1, stats
    with get_session(engine) as session:
        row = session.query(Article).filter(
            Article.slug == "fresh-story").one()
        assert row.rewrite_status == "done"
        assert row.rewrite_image_kind == "feed"
        assert row.rewrite_image_local_path == (
            "storage/images/rewrite-feed-abc.jpg")
        assert row.rewrite_image_url is None  # never a hotlink
    engine.dispose()


def test_worker_feed_branch_without_local_path_parks_image_pending(
        tmp_path, monkeypatch):
    engine = _scratch_db(tmp_path)
    monkeypatch.setattr(
        "backend.app.services.rewrite_worker.extraction_mod.extract_url",
        lambda url, **k: {"text": SOURCE_TEXT, "words": _words(SOURCE_TEXT),
                          "fetch_status": 200, "error": None, "html": ""})
    monkeypatch.setattr(
        "backend.app.services.rewrite_worker.fetch_rewrite_image",
        lambda **k: RewriteImage(
            kind="feed", url="https://example.com/feed.jpg"))
    with get_session(engine) as session:
        src = Source(name="BBC News", slug="bbc-news",
                     feed_url="https://example.com/rss", is_active=True)
        session.add(src)
        session.flush()
        _add_article(session, src.id, "fresh-story", _now_minus(minutes=30))
        session.commit()
    stats = worker_mod.run_rewrite_step(
        engine, SETTINGS, providers=[_FakeProvider(GOOD_REWRITE)],
        max_seconds=60)
    assert stats["done"] == 0, stats
    assert stats["image_pending"] == 1, stats
    with get_session(engine) as session:
        row = session.query(Article).filter(
            Article.slug == "fresh-story").one()
        assert row.rewrite_status == "image_pending"
        assert row.rewrite_image_url is None
        assert row.rewrite_text == GOOD_REWRITE  # text kept for retry
    engine.dispose()


# --- T26.5: newsroom prefers stored over remote --------------------------


def _article_dict(**over):
    base = {
        "slug": "spain-election-socialists-win",
        "title": TITLE,
        "summary": "Spain held an election and the Socialists won narrowly.",
        "body_text": "",
        "mode": "R",
        "published_at": _now_minus(minutes=30),
        "original_published_at": _now_minus(minutes=30),
        "discovered_at": datetime(2026, 11, 30, 9, 5, 0),
        "source_name": "BBC News",
        "original_url": "https://example.com/spain",
        "rewrite_text": GOOD_REWRITE,
        "rewrite_image_kind": "feed",
        "rewrite_image_url": None,
        "rewrite_image_credit": None,
        "image": {"local_path": "storage/images/rewrite-feed-abc.jpg",
                  "width": 1200, "height": 675},
        "feed_image_url": None,
        "category": "world",
        "feed_categories": [],
        "tags": [],
        "related": [],
    }
    base.update(over)
    return base


def test_newsroom_prefers_stored_over_remote_feed_url():
    article = _article_dict(
        rewrite_image_url="https://i.guim.co.uk/img/media/x.jpg")
    newsroom = build_newsroom([article], copied={})
    story = newsroom["stories"][0]
    assert story["image"].startswith("https://raw.githubusercontent.com/")
    assert "guim.co.uk" not in story["image"]
    assert verify_newsroom(newsroom, [article], SETTINGS, {}) == []


def test_newsroom_mode_r_thumb_is_raw_host():
    """T26b (2026-12-01): the Mode R thumbnail is served from the
    repo raw host, like the main image — NOT a relative /images/
    URL. The frontend renders the thumb as the 400w srcset
    candidate for every list (Latest rail, section lists); a
    relative URL only resolves after the next deploy, so the lists
    showed grey boxes until the deploy landed while the article
    page (which picks the raw-host main image) loaded fine."""
    thumb_lp = "storage/images/rewrite-feed-abc-thumb.jpg"
    article = _article_dict()
    newsroom = build_newsroom(
        [article],
        copied={thumb_lp: "images/rewrite-feed-abc-thumb.jpg"},
        thumb_widths={thumb_lp: 400})
    story = newsroom["stories"][0]
    assert story["imageThumb"] == (
        "https://raw.githubusercontent.com/"
        "lawmint2018-commits/autonomous-news-engine/main/"
        "storage/images/rewrite-feed-abc-thumb.jpg")
    assert story["thumbWidth"] == 400
    # No thumb on disk: no thumb listed (no srcset variant).
    newsroom = build_newsroom([article], copied={})
    assert newsroom["stories"][0]["imageThumb"] is None
    assert newsroom["stories"][0]["thumbWidth"] is None


def test_newsroom_remote_only_mode_r_is_offender():
    article = _article_dict(
        rewrite_image_url="https://i.guim.co.uk/img/media/x.jpg",
        image={"local_path": None, "width": 0, "height": 0})
    newsroom = build_newsroom([article], copied={})
    story = newsroom["stories"][0]
    # build_newsroom never emits a hotlink: no stored file means no
    # image at all in the file.
    assert story["image"] is None
    offenders = verify_newsroom(newsroom, [article], SETTINGS, {})
    assert offenders and any("no image URL" in m
                             for o in offenders for m in o["missing"])
    # And the gate itself refuses a remote Mode R URL in the file —
    # defense in depth for a stale or hand-built newsroom.json.
    story["image"] = "https://i.guim.co.uk/img/media/x.jpg"
    offenders = verify_newsroom(newsroom, [article], SETTINGS, {})
    assert offenders and any("not stored" in m
                             for o in offenders for m in o["missing"])


# --- T26.6: deploy gate ----------------------------------------------------


def _gate_article(kind="feed", width=1200, local_path="storage/images/r.jpg",
                  remote=None):
    return {
        "slug": "rewritten", "mode": "R",
        "rewrite_text": "First paragraph of the rewrite. "
                        + ("word " * 250).strip(),
        "rewrite_image_kind": kind,
        "rewrite_image_url": remote,
        "image": ({"local_path": local_path, "width": width,
                   "height": 675} if local_path else None),
    }


def test_gate_feed_700_passes_699_fails():
    clean = verify_published_articles(
        [_gate_article(kind="feed", width=700)], SETTINGS,
        {"storage/images/r.jpg": "images/r.jpg"})
    assert clean == [], clean
    offenders = verify_published_articles(
        [_gate_article(kind="feed", width=699)], SETTINGS,
        {"storage/images/r.jpg": "images/r.jpg"})
    assert offenders and "700" in offenders[0]["missing"][0]


def test_gate_commons_openverse_still_need_1000():
    clean = verify_published_articles(
        [_gate_article(kind="openverse", width=1000)], SETTINGS,
        {"storage/images/r.jpg": "images/r.jpg"})
    assert clean == [], clean
    offenders = verify_published_articles(
        [_gate_article(kind="openverse", width=999)], SETTINGS,
        {"storage/images/r.jpg": "images/r.jpg"})
    assert offenders and "1000" in offenders[0]["missing"][0]


def test_gate_remote_only_mode_r_is_offender():
    offenders = verify_published_articles(
        [_gate_article(kind="feed", width=0, local_path=None,
                       remote="https://i.guim.co.uk/img/media/x.jpg")],
        SETTINGS, {})
    assert offenders and "not stored" in offenders[0]["missing"][0]


# --- T26.7: verify_newsroom width floor ------------------------------------


def test_verify_newsroom_feed_700_passes_699_fails():
    article = _article_dict()
    article["image"] = {"local_path": "storage/images/rewrite-feed-abc.jpg",
                        "width": 700, "height": 560}
    newsroom = build_newsroom([article], copied={})
    assert verify_newsroom(newsroom, [article], SETTINGS, {}) == []
    article["image"] = {"local_path": "storage/images/rewrite-feed-abc.jpg",
                        "width": 699, "height": 560}
    newsroom = build_newsroom([article], copied={})
    offenders = verify_newsroom(newsroom, [article], SETTINGS, {})
    assert offenders and "700" in offenders[0]["missing"][0]
