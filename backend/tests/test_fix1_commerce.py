"""Fix 1 tests — kill commerce / shopping content at ingest and
purge the live deals stories (owner order 2026-12-03).

Rules under test:

* ``is_commerce`` (``backend.app.services.major``) still catches
  every known commerce shape (Cyber Monday / Black Friday deals
  roundups, gift guides, "% off", shopping-vertical URLs) and
  still keeps genuine news (Iran-US deal, Black Friday spending,
  "best history books" review) — plus the Fix 1 precision guard:
  a business story about a retailer being sold ("Discount
  retailer Poundstretcher up for sale") is NOT commerce.
* ``discover`` (``backend.app.services.article_discovery``)
  rejects a commerce feed item at ingest — outcome
  ``skipped_commerce``, no row inserted, no job enqueued, no
  budget consumed — in both live and dry-run mode, and refuses a
  headline update that would turn a stored story's title into a
  commerce title. A genuine news item still discovers normally.
* ``scripts/purge_commerce.py`` deletes the published /
  extracted commerce rows from a DB copy, leaves rejected rows
  and the must-keep business story alone, rebuilds the site, and
  verifies the purged slugs (including the named Cyber Monday
  article) are absent from newsroom.json and BOTH sitemaps. A
  second run deletes nothing (idempotent).

All tests are local: no network calls; every database is a tmp
file; image files are Pillow-generated fixtures.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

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
    SourcePermission,
)
from backend.app.services import article_discovery
from backend.app.services.article_discovery import discover, make_slug
from backend.app.services.feed_parser import FeedItem
from backend.app.services.fingerprints import exact_fingerprint
from backend.app.services.major import is_commerce
from backend.app.services.source_manager import add_source
from scripts.purge_commerce import (
    MUST_KEEP_SLUG,
    TARGET_SLUG,
    find_commerce,
    run as purge_run,
)

SETTINGS = load_settings(env={})
SITE_URL = "https://usnews7.com"


def _now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _migrated_db(tmp_path, name="test.db"):
    db_path = tmp_path / name
    migrate_mod.migrate(db_path)
    return db_path


def _session(db_path):
    return get_session(get_engine(SETTINGS, db_path=db_path))


def _make_source(session, slug="src-a",
                 feed_url="https://example.com/a.xml", full_text=False):
    source = Source(name=f"Source {slug}", slug=slug, feed_url=feed_url,
                    country="US", language="en", category="world",
                    permission_full_text=full_text)
    session.add(source)
    session.flush()
    session.add(SourcePermission(
        source_id=source.id, permission_kind="full_text",
        allowed=full_text, basis="public_domain" if full_text else "terms"))
    session.add(SourcePermission(
        source_id=source.id, permission_kind="images",
        allowed=False, basis="terms"))
    session.flush()
    return source


def _item(link, title, guid="", published_at=None, description=""):
    return FeedItem(
        guid=guid or link, title=title, link=link, description=description,
        published_at=published_at, updated_at=published_at, author="",
        categories=[], image_url="", raw_hash_input=f"{title}\n{link}\n",
    )


def _insert_article(session, source, title, url, published_at,
                    status="discovered", guid=""):
    normalized = url
    article = Article(
        source_id=source.id, canonical_url=normalized,
        normalized_url=normalized, original_url=url,
        slug=make_slug(title, normalized), title=title,
        fingerprint=exact_fingerprint(normalized, title),
        public_id=uuid.uuid4().hex,
        discovered_at=_now_naive(), published_at=published_at,
        processing_status=status, content_mode="B",
    )
    session.add(article)
    session.flush()
    if guid:
        session.add(ArticleMetadata(
            article_id=article.id, author=None, language="en",
            extra={"guid": guid}))
        session.flush()
    return article


# ---------------------------------------------------------------------------
# F1.1 — is_commerce: commerce still caught, news still kept.
# ---------------------------------------------------------------------------

COMMERCE_CASES = [
    # (title, url)
    ("30 deals under $25 to grab before Cyber Monday ends",
     "https://www.cnn.com/cnn-underscored/deals/cyber-monday-deals-under-25"),
    ("150+ Cyber Monday deals you can still snag (for now) – vetted by the Guardian US",
     "https://www.theguardian.com/thefilter-us/2026/dec/01/best-post-black-friday-cyber-monday-remaining-deals"),
    ("Save 50% on electric toothbrushes with these Cyber Monday sales",
     "https://example.com/deals/toothbrush"),
    ("Stylish people are hard to shop for – the 21 best gifts guaranteed to please",
     "https://example.com/gifts/guide"),
    ("The best Cyber Monday jewelry deals at Mejuri, Kendra Scott and other editor-loved brands are almost over",
     "https://www.cnn.com/cnn-underscored/deals/cyber-monday-jewelry-deals"),
    ("How do I find the perfect holiday gift? We’re here to help – ask us",
     "https://www.theguardian.com/thefilter-us/2026/dec/01/holiday-shopping-callout"),
    # A shopping-vertical URL is commerce whatever the title says.
    ("Temps may be dropping, but these weatherproofing deals are still hot",
     "https://www.cnn.com/cnn-underscored/deals/weatherproofing"),
]


@pytest.mark.parametrize("title,url", COMMERCE_CASES)
def test_f1_1_commerce_still_caught(title, url):
    """F1.1: every known commerce shape is still commerce."""
    assert is_commerce(title, url=url)


NOT_COMMERCE_CASES = [
    # (title, url) — genuine news the rule must keep.
    ("An Iran-US deal is still possible",
     "https://www.aljazeera.com/opinions/2026/12/1/an-iran-us-deal-is-still-possible"),
    ("Black Friday spending climbs nearly 6%, signalling strong holiday shopping season",
     "https://example.com/economy/black-friday-spending"),
    ("Fact Sheet: President Donald J. Trump Secures Historic Economic Deals for American Workers",
     "https://example.com/whitehouse/fact-sheet"),
    ("Man injured by 'explosive device' near Northern Ireland shopping centre",
     "https://example.com/uk/explosion"),
    ("ICE agent drags man out of shop in Minneapolis",
     "https://example.com/us/ice-shop"),
    ("Struggling builder Crest Nicholson gets two more months to strike debt deal",
     "https://example.com/business/crest-nicholson-debt-deal"),
    ("What’s holiday shopping really costing you?",
     "https://www.cnn.com/2026/12/01/economy/holiday-spending-callout"),
    # Fix 1 precision guard: a business story about a retailer
    # being sold — "discount" is the retailer's type, "up for
    # sale" is the company, not a price cut.
    ("Discount retailer Poundstretcher up for sale, boss tells staff",
     "https://www.bbc.co.uk/news/articles/c5kg7drm3gv0o"),
    ("Discount chain Wilko up for sale as rescue talks stall",
     "https://example.com/business/wilko-sale"),
    ("Poundstretcher puts itself up for sale",
     "https://example.com/business/poundstretcher-sale"),
]


@pytest.mark.parametrize("title,url", NOT_COMMERCE_CASES)
def test_f1_1_news_still_kept(title, url):
    """F1.1: genuine news — including the Poundstretcher business
    story — is NOT commerce."""
    assert not is_commerce(title, url=url)


# ---------------------------------------------------------------------------
# F1.2 — discover() rejects commerce at ingest.
# ---------------------------------------------------------------------------

def test_f1_2_discover_rejects_commerce(tmp_path):
    """F1.2: a commerce feed item is rejected at ingest — no row,
    no job, no budget consumed — while a news item discovers."""
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session)
        budget: dict = {"new": 0, "per_source": {}}
        deals = _item(
            "https://www.cnn.com/cnn-underscored/deals/cyber-monday-deals-under-25",
            "30 deals under $25 to grab before Cyber Monday ends")
        result = discover(deals, source, session, now=_now_naive(),
                          budget=budget, cap=5, per_source_cap=5)
        assert result["outcome"] == "skipped_commerce"
        assert result["article"] is None
        assert result["is_new"] is False
        assert result["job"] is None
        assert budget["new"] == 0
        assert session.query(Article).count() == 0
        # The same item in dry-run is rejected too (nothing
        # would be inserted).
        dry = discover(deals, source, session, now=_now_naive(),
                       dry_run=True, budget=budget, cap=5,
                       per_source_cap=5)
        assert dry["outcome"] == "skipped_commerce"
        assert budget["new"] == 0
        # A genuine news item still discovers and consumes budget.
        news = _item("https://example.com/world/summit",
                     "Leaders agree new climate pact at summit")
        result = discover(news, source, session, now=_now_naive(),
                          budget=budget, cap=5, per_source_cap=5)
        assert result["outcome"] == "new"
        assert result["article"] is not None
        assert budget["new"] == 1
        assert session.query(Article).count() == 1


def test_f1_2_discover_rejects_shopping_vertical_title(tmp_path):
    """F1.2: a shopping-vertical URL is rejected even when the
    title carries no shopping signal on its own."""
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session)
        item = _item(
            "https://www.cnn.com/cnn-underscored/deals/weatherproofing",
            "Temps may be dropping, but these weatherproofing deals are still hot")
        result = discover(item, source, session, now=_now_naive())
        assert result["outcome"] == "skipped_commerce"
        assert session.query(Article).count() == 0


def test_f1_2_discover_refuses_commerce_headline_update(tmp_path):
    """F1.2: a headline update that would turn a stored story
    into a commerce title is refused — the stored title stays."""
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session)
        url = "https://example.com/world/summit"
        stored = _insert_article(
            session, source, "Leaders agree new climate pact at summit",
            url, _now_naive(), status="published")
        session.commit()
        update = _item(
            url, "The best Cyber Monday deals on climate gadgets")
        result = discover(update, source, session, now=_now_naive())
        assert result["outcome"] == "skipped_commerce"
        session.refresh(stored)
        assert stored.title == "Leaders agree new climate pact at summit"


# ---------------------------------------------------------------------------
# F1.3 — purge_commerce.py on a tmp DB (incl. site rebuild).
# ---------------------------------------------------------------------------

def _words(n):
    return ("word " * n).strip()


def _make_jpeg(path, width, height):
    img = PILImage.new("RGB", (width, height), color=(200, 30, 30))
    img.save(path, format="JPEG")
    return path


def _purge_db(tmp_path):
    """A tmp DB with: the named Cyber Monday article (published),
    one more published deals story, one extracted deals story, the
    must-keep Poundstretcher business story (published), one
    genuine news story (published) and one already-rejected deals
    story. All published fixtures are fresh (1h ago) with a
    250-word body and a hero image, so build_site ships them."""
    db_path = _migrated_db(tmp_path)
    images_dir = tmp_path / "images"
    images_dir.mkdir()
    fresh_at = _now_naive() - timedelta(hours=1)
    slugs = {}
    with _session(db_path) as session:
        source = add_source(
            session, name="Source gov", slug="gov",
            feed_url="https://example.com/gov.xml",
            permission_full_text=True, permission_images=True,
            permission_basis="public_domain", category="world")
        specs = [
            ("target", "150+ Cyber Monday deals you can still snag "
             "(for now) – vetted by the Guardian US",
             "https://www.theguardian.com/thefilter-us/2026/dec/01/"
             "best-post-black-friday-cyber-monday-remaining-deals",
             "published"),
            ("deals", "30 deals under $25 to grab before Cyber Monday ends",
             "https://www.cnn.com/cnn-underscored/deals/"
             "cyber-monday-deals-under-25-2026-11-30", "published"),
            ("extracted-deals", "Cyber Monday is ending. I found the 30 "
             "best Nintendo Switch deals after years of play",
             "https://www.cnn.com/cnn-underscored/deals/"
             "nintendo-switch-cyber-monday-deals-2026-11-30", "extracted"),
            ("keep", "Discount retailer Poundstretcher up for sale, "
             "boss tells staff",
             "https://www.bbc.co.uk/news/articles/c5kg7drm3gv0o",
             "published"),
            ("news", "Government announces new climate plan",
             "https://example.com/gov/climate", "published"),
            ("rejected-deals", "The best Cyber Monday shoe deals include "
             "up to 55% off Ugg, New Balance and more",
             "https://www.cnn.com/cnn-underscored/deals/"
             "cyber-monday-shoe-deals-2026-11-29", "rejected"),
        ]
        for i, (key, title, url, status) in enumerate(specs):
            hero = _make_jpeg(images_dir / f"hero-{i}.jpg", 1200, 675)
            _make_jpeg(images_dir / f"hero-{i}-thumb.jpg", 400, 225)
            body = (f"Marker {i} alpha: the story reports the latest "
                    f"developments in full. " + _words(250))
            article = Article(
                source_id=source.id, canonical_url=url,
                normalized_url=url, original_url=url,
                slug=make_slug(title, url), title=title,
                fingerprint=exact_fingerprint(url, title),
                public_id=uuid.uuid4().hex,
                processing_status=status, content_mode="A",
                summary=f"Dek for {title}.", body_text=body,
                word_count=len(body.split()), published_at=fresh_at,
                permission_full_text=True, permission_images=True)
            session.add(article)
            session.flush()
            session.add(ArticleMetadata(article_id=article.id))
            image = Image(url=f"{url}/img.jpg", width=1200, height=675,
                          permission_status="public_domain",
                          local_path=str(hero),
                          source_id=source.id)
            session.add(image)
            session.flush()
            session.add(ArticleImage(article_id=article.id,
                                     image_id=image.id, role="hero",
                                     position=0))
            session.flush()
            slugs[key] = article.slug
    assert slugs["target"] == TARGET_SLUG
    assert slugs["keep"] == MUST_KEEP_SLUG
    return db_path, slugs


def test_f1_3_purge_dry_run_changes_nothing(tmp_path):
    """F1.3: dry-run reports the purge set and writes nothing."""
    db_path, slugs = _purge_db(tmp_path)
    out_dir = tmp_path / "dist"
    live_json = tmp_path / "newsroom.json"
    report = purge_run(db_path, SETTINGS, dry_run=True,
                       out_dir=out_dir, live_json_path=live_json)
    assert report["purge_total"] == 3
    assert set(report["purge_slugs"]) == {
        slugs["target"], slugs["deals"], slugs["extracted-deals"]}
    assert report["off_site_total"] == 1
    assert report["off_site_slugs"] == [slugs["rejected-deals"]]
    assert not out_dir.exists()
    with _session(db_path) as session:
        assert session.query(Article).count() == 6


def test_f1_3_purge_deletes_and_rebuilds_clean(tmp_path):
    """F1.3: the purge deletes the 3 live commerce rows, leaves
    the rejected row and both news rows, rebuilds, and verifies
    the purged slugs are absent from newsroom.json and BOTH
    sitemaps — including the named Cyber Monday article."""
    db_path, slugs = _purge_db(tmp_path)
    out_dir = tmp_path / "dist"
    live_json = tmp_path / "newsroom.json"
    report = purge_run(db_path, SETTINGS, dry_run=False,
                       out_dir=out_dir, live_json_path=live_json)
    assert report["deleted"] == 3
    assert report["total_after"] == 3
    assert report["commerce_remaining"] == 1  # the rejected row
    assert report["purge_remaining"] == 0
    assert report["verification"]["ok"] is True
    assert report["verification"]["target_slug_gone"] is True
    assert report["verification"]["must_keep_slug_present"] is True
    # The DB itself: commerce rows gone, news + rejected kept.
    with _session(db_path) as session:
        remaining = {a.slug for a in session.query(Article).all()}
        assert remaining == {slugs["keep"], slugs["news"],
                             slugs["rejected-deals"]}
        info = find_commerce(session)
        assert [a.slug for a in info["purge"]] == []
    # The rebuilt outputs: no purged slug anywhere, news present.
    newsroom = (out_dir / "data" / "newsroom.json").read_text(
        encoding="utf-8")
    sitemap = (out_dir / "sitemap.xml").read_text(encoding="utf-8")
    news_sitemap = (out_dir / "news-sitemap.xml").read_text(
        encoding="utf-8")
    for slug in (slugs["target"], slugs["deals"],
                 slugs["extracted-deals"]):
        assert slug not in newsroom
        assert slug not in sitemap
        assert slug not in news_sitemap
    assert TARGET_SLUG not in newsroom
    assert slugs["keep"] in newsroom
    assert slugs["news"] in newsroom
    assert slugs["keep"] in sitemap
    assert slugs["news"] in sitemap
    # Idempotency: a second run deletes nothing and still verifies.
    report2 = purge_run(db_path, SETTINGS, dry_run=False,
                        out_dir=out_dir, live_json_path=live_json)
    assert report2["deleted"] == 0
    assert report2["purge_total"] == 0
    assert report2["verification"]["ok"] is True
