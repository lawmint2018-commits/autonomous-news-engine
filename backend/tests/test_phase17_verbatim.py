"""Phase 17 tests — verbatim-only policy (2026-11-30).

The site now carries ONLY verbatim-allowed full articles (Mode A).
Commercial publishers contribute nothing: they are deactivated in
the seed and carry no explicit content-mode config, so mode_for()
falls through to "B", which the publish gate refuses. Mode C
(independent reporting) is retired — the owner ordered Mode C
summaries dropped.

These tests assert the SEED REGISTRY's contents and the mode_for()
outcome for fixtures WITHOUT an explicit content_mode. They do NOT
retest the mode_for() mechanism itself: a source explicitly
configured with publication_rules content_mode "C" still returns
"C" by the unchanged mechanism (covered by test_phase4 T4.19 and
test_phase5) — the seed simply never configures it any more.

All tests are local: no network calls; every database is a tmp file.
"""

import pytest

from backend.app import migrate as migrate_mod
from backend.app.config import load_settings
from backend.app.database import get_engine, get_session
from backend.app.models import Source
from backend.app.seed_sources import SOURCES, seed
from backend.app.services import permission_manager as pm
from backend.app.services.source_manager import add_source

SETTINGS = load_settings(env={})

#: Slugs added by Phase 17 (2026-11-30). Every one is verbatim-allowed
#: with its licence verified from a primary source (see docs/licences.md).
NEW_SLUGS = {
    "texas-tribune",
    "voice-of-america",
    "doj-news",
    "department-of-war-news",
    "va-news",
    "cftc-press",
    "federal-reserve-press",
    "ec-press-corner",
}

#: Bases that permit verbatim republication with attribution.
VERBATIM_BASES = {"public_domain", "cc", "ogl"}

#: Words that must appear in a full-text source's permission note,
#: showing the licence was actually cited (not just a bare flag).
_LICENCE_WORDS = (
    "public domain", "cc ", "cc by", "creative commons", "ogl", "reuse",
)


def _migrated_db(tmp_path):
    db_path = tmp_path / "test.db"
    migrate_mod.migrate(db_path)
    return db_path


def _seeded_session(tmp_path):
    """Seed the registry into a fresh tmp DB; return (engine, session)."""
    engine = get_engine(SETTINGS, db_path=_migrated_db(tmp_path))
    session = get_session(engine)
    seed(session, verify=False)
    return engine, session


# ---------------------------------------------------------------------------
# T17.1 — every full-text registry source has a verbatim-allowed basis
# and a licence note that cites the licence.
# ---------------------------------------------------------------------------

def test_T171_full_text_sources_have_verbatim_basis_and_licence_note():
    """T17.1: each SOURCES entry with permission_full_text=True records
    a verbatim-allowed basis (public_domain/cc/ogl) and a permission
    note naming the licence (public domain / CC / OGL / reuse). A bare
    True flag with no basis or no licence citation fails."""
    for spec in SOURCES:
        if not spec["permission_full_text"]:
            continue
        slug = spec["slug"]
        assert spec["permission_basis"] in VERBATIM_BASES, (
            f"{slug}: basis {spec['permission_basis']!r} does not permit "
            "verbatim republication")
        notes = (spec.get("permission_notes") or "").lower()
        assert any(w in notes for w in _LICENCE_WORDS), (
            f"{slug}: permission note cites no licence: "
            f"{spec.get('permission_notes')!r}")
        assert spec["feed_url"].startswith(("http://", "https://")), slug
        assert spec["site_url"].startswith(("http://", "https://")), slug


# ---------------------------------------------------------------------------
# T17.2 — mode_for(): 'A' for a verbatim-allowed source, 'B' (never 'C')
# for a commercial publisher, when neither carries an explicit mode.
# ---------------------------------------------------------------------------

def test_T172_mode_for_A_for_verbatim_B_for_commercial(tmp_path):
    """T17.2: with no explicit content_mode configured, mode_for()
    returns 'A' for a verbatim-allowed source (full_text row AND flag
    agree) and 'B' — never 'C' — for a commercial publisher fixture."""
    engine = get_engine(SETTINGS, db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            verbatim = add_source(
                session, name="Verbatim Times", slug="verbatim-times",
                feed_url="https://example.com/verbatim.xml",
                permission_full_text=True, permission_images=False,
                permission_basis="cc",
                permission_notes="CC BY 4.0: republish with attribution.")
            commercial = add_source(
                session, name="Commercial Daily", slug="commercial-daily",
                feed_url="https://example.com/commercial.xml",
                permission_full_text=False, permission_images=False,
                permission_basis="terms",
                permission_notes="Commercial publisher: no verbatim.")
            assert pm.mode_for(verbatim, session) == "A"
            assert pm.mode_for(commercial, session) == "B"
            assert pm.mode_for(commercial, session) != "C"
            assert pm.allowed_full_text(verbatim, session) is True
            assert pm.allowed_full_text(commercial, session) is False
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T17.3 — no commercial publisher is active with an explicit Mode C config.
# ---------------------------------------------------------------------------

def test_T173_no_commercial_source_active_or_mode_C(tmp_path):
    """T17.3 (updated 2026-11-30): after seeding, every non-full-text
    source carries no content_mode key at all; the seed also strips
    a stale content_mode 'C' left on a row by the old policy. The
    ONLY active non-full-text sources are the 8 Mode B feeds
    reactivated 2026-11-30 for real-time sync (BBC News/World/
    Technology, Guardian World/US/Technology, Al Jazeera, CNN via
    its news sitemap) — every other commercial / unverified-licence
    source stays inactive."""
    engine = get_engine(SETTINGS, db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            # A stale Mode C row, as the old seed / migration 0008 left
            # on the live DB: the new seed must strip it. dns_check is
            # off here on purpose — the row is a fixture for the
            # content_mode stripping, not a URL-validation case, and
            # the VM's DNS for the BBC host is intermittent.
            stale = add_source(
                session, name="BBC News", slug="bbc-news",
                feed_url="https://feeds.bbci.co.uk/news/rss.xml",
                site_url="https://www.bbc.com/news",
                permission_full_text=False, permission_images=False,
                permission_basis="terms",
                permission_notes="Commercial publisher.",
                publication_rules={"content_mode": "C",
                                   "verification": {"status": "verified"}},
                dns_check=False)
            assert stale.publication_rules["content_mode"] == "C"
        with get_session(engine) as session:
            result = seed(session, verify=False)
        assert result["total"] == len(SOURCES)
        with get_session(engine) as session:
            rows = session.query(Source).all()
            assert len(rows) == len(SOURCES)
            mode_b_slugs = {"bbc-news", "bbc-world", "bbc-technology",
                            "guardian-world", "guardian-us",
                            "guardian-technology", "al-jazeera",
                            "cnn-top-stories"}
            for row in rows:
                rules = row.publication_rules or {}
                if not row.permission_full_text:
                    assert "content_mode" not in rules, row.slug
                    assert pm.mode_for(row, session) in ("A", "B"), row.slug
                    assert pm.mode_for(row, session) != "C", row.slug
                    assert row.is_active is (row.slug in mode_b_slugs), (
                        row.slug)
            # The stale row was reactivated as Mode B, stripped of
            # Mode C, and kept a verification record. Which record
            # depends on the VM's DNS for the BBC host: when it
            # resolves, the original {"status": "verified"} survives
            # untouched; when it does not, the Phase 12 F2 fallback
            # records the DNS failure as "unverified_vm" (the seed
            # still converges — the row is active Mode B either way).
            bbc = session.query(Source).filter(
                Source.slug == "bbc-news").one()
            assert bbc.is_active is True
            assert "content_mode" not in (bbc.publication_rules or {})
            assert bbc.publication_rules["verification"]["status"] in (
                "verified", "unverified_vm")
            assert pm.mode_for(bbc, session) == "B"
            # Full-text sources carry no content_mode key either.
            for row in rows:
                if row.permission_full_text:
                    assert "content_mode" not in (
                        row.publication_rules or {}), row.slug
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T17.4 — every newly added source has a feed_url and a site_url.
# ---------------------------------------------------------------------------

def test_T174_new_sources_have_feed_and_site_urls():
    """T17.4: every Phase 17 source is in the registry with a real
    http(s) feed_url and site_url (a source without a feed can never
    publish)."""
    by_slug = {s["slug"]: s for s in SOURCES}
    assert NEW_SLUGS <= set(by_slug), (
        f"missing new sources: {NEW_SLUGS - set(by_slug)}")
    for slug in sorted(NEW_SLUGS):
        spec = by_slug[slug]
        assert spec.get("feed_url"), f"{slug}: no feed_url"
        assert spec.get("site_url"), f"{slug}: no site_url"
        assert spec["feed_url"].startswith(("http://", "https://")), slug
        assert spec["site_url"].startswith(("http://", "https://")), slug
        assert spec["permission_full_text"] is True, slug
        assert spec["permission_basis"] in VERBATIM_BASES, slug
        assert spec.get("is_active", True) is True, slug
