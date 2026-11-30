"""Phase 12 fix tests — headline updates (F1) and DNS-safe seeding (F2).

Test IDs (T12F1.x / T12F2.x) match the PHASE12-FIX-REPORT.md table.
All tests are local: no network calls; every database is a tmp file
(migrated with the real migrations). DNS failures are mocked by
patching ``backend.app.security.validation.check_url_safe`` — the
exact function the Phase 11 validation calls — so no test depends
on this VM's flaky DNS.
"""

from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import pytest

from backend.app import migrate as migrate_mod
from backend.app.config import load_settings
from backend.app.database import get_engine, get_session
from backend.app.models import (
    Article,
    ArticleVersion,
    ProcessingJob,
    Source,
)
from backend.app.seed_sources import SOURCES, seed
from backend.app.services.article_discovery import discover
from backend.app.services.feed_fetcher import SSRFBlockedError
from backend.app.services.feed_parser import FeedItem
from backend.app.services.fingerprints import exact_fingerprint
from backend.app.services.url_normalizer import (
    normalize_url as canonical_normalize,
)
import backend.app.security.validation as validation_mod

SETTINGS = load_settings(env={})


def _now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _migrated_db(tmp_path):
    db_path = tmp_path / "test.db"
    migrate_mod.migrate(db_path)
    return db_path


def _make_source(session, slug="src-a", feed_url="https://example.com/a.xml",
                 full_text=False):
    source = Source(name=f"Source {slug}", slug=slug, feed_url=feed_url,
                    country="US", language="en", category="world",
                    permission_full_text=full_text)
    session.add(source)
    session.flush()
    return source


def _item(link, title, guid="", published_at=None, description="",
          author="", categories=None, image_url=""):
    return FeedItem(
        guid=guid or link, title=title, link=link, description=description,
        published_at=published_at,
        updated_at=published_at, author=author,
        categories=categories or [], image_url=image_url,
        raw_hash_input=f"{title}\n{link}\n",
    )


def _versions(session, article_id):
    return (session.query(ArticleVersion)
            .filter(ArticleVersion.article_id == article_id)
            .order_by(ArticleVersion.version_number).all())


# ---------------------------------------------------------------------------
# F1 — headline updates (Phase 12 finding F1)
# ---------------------------------------------------------------------------

def test_T12F11_headline_change_updates_and_versions(tmp_path):
    """T12F1.1: re-discovering an article with a changed headline
    updates the stored headline, sets updated_at, writes one
    article_versions row (extractor headline_update, old -> new),
    returns outcome updated_headline, and enqueues no new job."""
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            src = _make_source(session)
            now1 = _now_naive()
            first = discover(
                _item("https://example.com/story", "Original Headline",
                      published_at=now1), src, session, now=now1)
            assert first["outcome"] == "new"
            article_id = first["article"].id
            assert _versions(session, article_id) == []
            now2 = now1 + timedelta(hours=2)
            second = discover(
                _item("https://example.com/story",
                      "Updated Headline Here", published_at=now1),
                src, session, now=now2)
            assert second["outcome"] == "updated_headline"
            assert second["article"].id == article_id
            assert second["is_new"] is False
            assert second["job"] is None
            stored = session.get(Article, article_id)
            assert stored.title == "Updated Headline Here"
            assert stored.updated_at == now2
            assert session.query(Article).count() == 1
            assert session.query(ProcessingJob).count() == 0  # Mode B: no extract job
            versions = _versions(session, article_id)
            assert len(versions) == 1
            assert versions[0].version_number == 1
            assert versions[0].extractor == "headline_update"
            assert versions[0].extraction_evidence == {
                "headline_update": True,
                "old_headline": "Original Headline",
                "new_headline": "Updated Headline Here",
            }
            # The fingerprint tracks the headline (it is defined as
            # the hash of normalised URL + normalised title).
            normalized, _ = canonical_normalize("https://example.com/story")
            assert stored.fingerprint == exact_fingerprint(
                normalized, "Updated Headline Here")
    finally:
        engine.dispose()


def test_T12F12_identical_headline_is_exact_duplicate(tmp_path):
    """T12F1.2: re-discovering an article with an identical headline
    (including a case/whitespace-only variant) returns
    exact_duplicate, writes no version row, and changes nothing."""
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            src = _make_source(session)
            now = _now_naive()
            first = discover(
                _item("https://example.com/same", "Same Headline",
                      published_at=now), src, session, now=now)
            assert first["outcome"] == "new"
            article_id = first["article"].id
            second = discover(
                _item("https://example.com/same", "Same Headline",
                      published_at=now), src, session, now=now)
            assert second["outcome"] == "exact_duplicate"
            assert second["article"].id == article_id
            assert _versions(session, article_id) == []
            # Case-only / whitespace-only difference is NOT a change.
            third = discover(
                _item("https://example.com/same", "  SAME   headline  ",
                      published_at=now), src, session, now=now)
            assert third["outcome"] == "exact_duplicate"
            assert _versions(session, article_id) == []
            stored = session.get(Article, article_id)
            assert stored.title == "Same Headline"
            assert session.query(Article).count() == 1
            assert session.query(ProcessingJob).count() == 0  # Mode B: no extract job
    finally:
        engine.dispose()


def test_T12F13_headline_change_on_published_keeps_slug_and_url(tmp_path):
    """T12F1.3: a headline change on a PUBLISHED article updates the
    headline but leaves the slug and published_url untouched, so
    the public URL never changes."""
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            src = _make_source(session)
            now1 = _now_naive()
            first = discover(
                _item("https://example.com/live", "Live Headline",
                      published_at=now1), src, session, now=now1)
            assert first["outcome"] == "new"
            article = first["article"]
            slug = article.slug
            article.processing_status = "published"
            article.published_url = (
                f"https://usnews7.com/article/{slug}/")
            session.flush()
            now2 = now1 + timedelta(hours=3)
            second = discover(
                _item("https://example.com/live",
                      "Live Headline Corrected", published_at=now1),
                src, session, now=now2)
            assert second["outcome"] == "updated_headline"
            stored = session.get(Article, article.id)
            assert stored.title == "Live Headline Corrected"
            assert stored.slug == slug
            assert stored.published_url == (
                f"https://usnews7.com/article/{slug}/")
            assert stored.processing_status == "published"
            assert len(_versions(session, article.id)) == 1
            assert session.query(ProcessingJob).count() == 0  # Mode B: no extract job
    finally:
        engine.dispose()


def test_T12F14_second_identical_rediscover_after_update(tmp_path):
    """T12F1.4: after a headline update, re-discovering with the NEW
    headline is an exact_duplicate and writes no second version row."""
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            src = _make_source(session)
            now1 = _now_naive()
            first = discover(
                _item("https://example.com/again", "First Headline",
                      published_at=now1), src, session, now=now1)
            assert first["outcome"] == "new"
            article_id = first["article"].id
            now2 = now1 + timedelta(hours=1)
            second = discover(
                _item("https://example.com/again", "Second Headline",
                      published_at=now1), src, session, now=now2)
            assert second["outcome"] == "updated_headline"
            assert len(_versions(session, article_id)) == 1
            now3 = now2 + timedelta(hours=1)
            third = discover(
                _item("https://example.com/again", "Second Headline",
                      published_at=now1), src, session, now=now3)
            assert third["outcome"] == "exact_duplicate"
            assert third["article"].id == article_id
            assert len(_versions(session, article_id)) == 1
            fourth = discover(
                _item("https://example.com/again", "second  HEADLINE",
                      published_at=now1), src, session, now=now3)
            assert fourth["outcome"] == "exact_duplicate"
            assert len(_versions(session, article_id)) == 1
            assert session.query(Article).count() == 1
            assert session.query(ProcessingJob).count() == 0  # Mode B: no extract job
    finally:
        engine.dispose()


def test_T12F15_headline_update_dry_run_writes_nothing(tmp_path):
    """T12F1.5 (extra): in dry-run mode a headline change reports
    updated_headline but writes nothing — no title change, no
    version row."""
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            src = _make_source(session)
            now1 = _now_naive()
            first = discover(
                _item("https://example.com/dry", "Dry Headline",
                      published_at=now1), src, session, now=now1)
            assert first["outcome"] == "new"
            article_id = first["article"].id
            result = discover(
                _item("https://example.com/dry", "Dry Headline Changed",
                      published_at=now1), src, session,
                now=now1 + timedelta(hours=1), dry_run=True)
            assert result["outcome"] == "updated_headline"
            stored = session.get(Article, article_id)
            assert stored.title == "Dry Headline"
            assert _versions(session, article_id) == []
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# F2 — seed aborts on DNS failure (Phase 12 finding F2)
# ---------------------------------------------------------------------------

def _mock_dns(monkeypatch, bad_hosts):
    """Patch check_url_safe so hosts in bad_hosts fail DNS exactly
    as the real resolver does, and every other host passes without
    any network access (hermetic: no dependence on this VM's DNS)."""
    def fake_check(url):
        host = (urlparse(url).hostname or "").lower()
        if host in bad_hosts:
            raise SSRFBlockedError(
                f"refused host {host!r}: DNS resolution failed "
                f"([Errno -5] No address associated with hostname)")
        return None
    monkeypatch.setattr(validation_mod, "check_url_safe", fake_check)


def _slug_for_host(host):
    for spec in SOURCES:
        if urlparse(spec["feed_url"]).hostname == host:
            return spec["slug"]
    raise AssertionError(f"no registry source for host {host}")


def test_T12F21_one_unresolvable_host_does_not_abort_seed(
        tmp_path, monkeypatch):
    """T12F2.1: with www.france24.com failing DNS, seed(verify=False)
    still completes all 63 sources — the bad host's row exists and
    the rest are inserted normally."""
    _mock_dns(monkeypatch, {"www.france24.com"})
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            result = seed(session, verify=False)
        assert result["total"] == len(SOURCES) == 63
        assert result["inserted"] == 63
        assert result["updated"] == 0
        assert len(result["verification"]) == 1
        assert result["verification"][0]["slug"] == "france-24"
        with get_session(engine) as session:
            assert session.query(Source).count() == 63
            france24 = session.query(Source).filter(
                Source.slug == "france-24").first()
            assert france24 is not None
            assert france24.feed_url == "https://www.france24.com/en/rss"
            bbc = session.query(Source).filter(
                Source.slug == "bbc-news").first()
            assert bbc is not None
    finally:
        engine.dispose()


def test_T12F22_unresolvable_source_row_carries_unverified_vm(
        tmp_path, monkeypatch):
    """T12F2.2: the unresolvable source's row carries status
    unverified_vm with the exact DNS error, and the same record
    appears in the returned verification list."""
    _mock_dns(monkeypatch, {"www.france24.com"})
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            result = seed(session, verify=False)
        with get_session(engine) as session:
            france24 = session.query(Source).filter(
                Source.slug == "france-24").first()
            ver = (france24.publication_rules or {}).get("verification")
            assert ver is not None
            assert ver["status"] == "unverified_vm"
            assert ver["slug"] == "france-24"
            assert ver["feed_url"] == "https://www.france24.com/en/rss"
            assert "DNS resolution failed" in ver["error"]
            assert "[Errno -5] No address associated with hostname" in ver["error"]
            assert "www.france24.com" in ver["error"]
            assert result["verification"][0] == ver
            # A DNS failure is never recorded as verified or failed.
            assert ver["status"] not in ("verified", "failed")
    finally:
        engine.dispose()


def test_T12F23_three_bad_hosts_seed_still_completes(
        tmp_path, monkeypatch):
    """T12F2.3: with 3 hosts failing DNS, the seed still inserts /
    verifies the other 60 sources and records exactly the 3 bad
    ones as unverified_vm."""
    bad_hosts = {"www.france24.com", "www.euronews.com",
                 "www.politico.com"}
    _mock_dns(monkeypatch, bad_hosts)
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            result = seed(session, verify=False)
        assert result["total"] == 63
        assert result["inserted"] == 63
        assert result["updated"] == 0
        assert len(result["verification"]) == 3
        bad_slugs = {_slug_for_host(h) for h in bad_hosts}
        assert {v["slug"] for v in result["verification"]} == bad_slugs
        assert all(v["status"] == "unverified_vm"
                   for v in result["verification"])
        assert all("DNS resolution failed" in (v["error"] or "")
                   for v in result["verification"])
        with get_session(engine) as session:
            assert session.query(Source).count() == 63
            for slug in bad_slugs:
                row = session.query(Source).filter(
                    Source.slug == slug).first()
                assert row is not None
                ver = (row.publication_rules or {}).get("verification")
                assert ver is not None
                assert ver["status"] == "unverified_vm"
            # The other 60 rows were seeded normally (no DNS record).
            good = session.query(Source).filter(
                Source.slug.notin_(bad_slugs)).all()
            assert len(good) == 60
            assert all((s.publication_rules or {}).get("verification")
                       is None for s in good)
    finally:
        engine.dispose()


def test_T12F24_non_dns_refusal_still_aborts_seed(tmp_path, monkeypatch):
    """T12F2.4 (extra guard): the F2 fallback is DNS-only — an SSRF
    refusal for a non-DNS reason still raises and aborts the seed,
    exactly as before the fix."""
    def fake_check(url):
        host = (urlparse(url).hostname or "").lower()
        if host == "www.france24.com":
            raise SSRFBlockedError(
                "refused host 'www.france24.com': resolves to forbidden "
                "private address 10.0.0.1")
        return None
    monkeypatch.setattr(validation_mod, "check_url_safe", fake_check)
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            with pytest.raises(ValueError, match="SSRF check"):
                seed(session, verify=False)
    finally:
        engine.dispose()
