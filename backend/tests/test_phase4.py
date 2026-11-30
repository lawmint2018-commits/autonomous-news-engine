"""Phase 4 tests — article discovery and duplicate detection (spec 10, 14).

Test IDs (T4.x) match the Phase 4 report table. All tests are local:
no network calls; every database is a tmp file (migrated with 0001 +
0002). Times are computed relative to the real clock so the tests do
not go stale.
"""

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from backend.app import migrate as migrate_mod
from backend.app.config import load_settings
from backend.app.database import get_engine, get_session
from backend.app.models import (
    Article,
    ArticleMetadata,
    ArticleVersion,
    ProcessingJob,
    Source,
    SourcePermission,
    Story,
    StoryArticle,
)
from backend.app.services import (
    article_discovery,
    duplicate_detector,
    feed_monitor,
    fingerprints,
    story_grouper,
    url_normalizer,
)
from backend.app.services.article_discovery import discover
from backend.app.services.duplicate_detector import find_exact, find_near_duplicates
from backend.app.services.permission_manager import mode_for
from backend.app.services.source_manager import add_source
from backend.app.services.feed_parser import FeedItem, fingerprint_for, normalize_url
from backend.app.services.fingerprints import (
    exact_fingerprint,
    headline_similarity,
    headline_tokens,
    text_fingerprint,
)
from backend.app.services.url_normalizer import normalize_url as canonical_normalize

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
    # The permission rows, as add_source creates them in production:
    # mode_for needs the full_text row AND the flag to agree for
    # Mode A (a bare flag alone discovers as Mode B).
    session.add(SourcePermission(
        source_id=source.id, permission_kind="full_text",
        allowed=full_text, basis="public_domain" if full_text else "terms"))
    session.add(SourcePermission(
        source_id=source.id, permission_kind="images",
        allowed=False, basis="terms"))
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


def _insert_article(session, source, title, url, published_at,
                    discovered_at=None, guid=""):
    """Insert an article directly (bypassing discovery), as the
    detector tests need pre-existing rows."""
    normalized, _ = canonical_normalize(url)
    article = Article(
        source_id=source.id,
        canonical_url=normalized,
        normalized_url=normalized,
        original_url=url,
        slug=article_discovery.make_slug(title, normalized),
        title=title,
        fingerprint=exact_fingerprint(normalized, title),
        public_id=uuid.uuid4().hex,
        discovered_at=discovered_at or _now_naive(),
        published_at=published_at,
        processing_status="discovered",
        content_mode="B",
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
# T4.1 — normaliser strips tracking params
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("url,expected", [
    ("https://example.com/a?utm_source=rss", "https://example.com/a"),
    ("https://example.com/a?utm_source=rss&utm_medium=x&utm_campaign=y",
     "https://example.com/a"),
    ("https://example.com/a?utm_term=t&utm_content=c&utm_id=1",
     "https://example.com/a"),
    ("https://example.com/a?fbclid=ABC123", "https://example.com/a"),
    ("https://example.com/a?gclid=xyz&gclsrc=aw", "https://example.com/a"),
    ("https://example.com/a?gbraid=1&wbraid=2", "https://example.com/a"),
    ("https://example.com/a?at_medium=RSS&at_campaign=rss",
     "https://example.com/a"),
    ("https://example.com/a?at_custom1=v&at_custom2=v",
     "https://example.com/a"),
    ("https://example.com/a?ref=homepage", "https://example.com/a"),
    ("https://example.com/a?ref_source=twitter&ref_campaign=x",
     "https://example.com/a"),
    ("https://example.com/a?__twitter_impression=1",
     "https://example.com/a"),
    ("https://example.com/a?igshid=abc&twclid=def",
     "https://example.com/a"),
    ("https://example.com/a?msclkid=1&mc_cid=2&mc_eid=3",
     "https://example.com/a"),
    ("https://example.com/a?_ga=1&_gac=2&_gl=3", "https://example.com/a"),
    ("https://example.com/a?yclid=1&dclid=2&srsltid=3",
     "https://example.com/a"),
    ("https://example.com/a?fb_action_ids=1&fb_source=2&fb_ref=3&vero_id=4",
     "https://example.com/a"),
    ("https://example.com/a?UTM_SOURCE=rss&FBCLID=x",
     "https://example.com/a"),
    ("https://example.com/a?keep=1&utm_source=rss&also=2",
     "https://example.com/a?also=2&keep=1"),
])
def test_T41_normaliser_strips_tracking_params(url, expected):
    """T4.1: every documented tracking param (utm_*, fbclid, gclid,
    at_*, ref, ref_*, __twitter_impression, …) is stripped; other
    params survive, sorted."""
    normalized, fingerprint_input = canonical_normalize(url)
    assert normalized == expected
    assert fingerprint_input == normalized


# ---------------------------------------------------------------------------
# T4.2 — normaliser: case, ports, fragments, order, preserved params
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("url,expected", [
    ("HTTP://EXAMPLE.COM/News/?b=2&a=1#section",
     "http://example.com/News?a=1&b=2"),
    ("https://example.com:443/a/", "https://example.com/a"),
    ("http://example.com:80/a", "http://example.com/a"),
    ("https://example.com:8443/a", "https://example.com:8443/a"),
    ("https://example.com/a?id=123&article=456&story=7&p=3&utm_source=x",
     "https://example.com/a?article=456&id=123&p=3&story=7"),
    ("https://example.com/", "https://example.com/"),
    ("https://example.com", "https://example.com/"),
    ("https://example.com/a/b/", "https://example.com/a/b"),
    ("https://example.com/a?b=2&a=1", "https://example.com/a?a=1&b=2"),
])
def test_T42_normaliser_case_ports_fragments_preserved(url, expected):
    """T4.2: scheme/host lowercased (path case kept), default ports
    stripped, fragments dropped, params sorted, identifying params
    (id/article/story/p) preserved, root slash kept, trailing slash
    on non-root paths stripped."""
    normalized, _ = canonical_normalize(url)
    assert normalized == expected
    # Deterministic and pure: same input twice, same output.
    assert canonical_normalize(url)[0] == normalized


def test_T42b_normaliser_empty_and_noscheme():
    """T4.2b: empty input normalises to empty; a URL with no scheme
    or host is returned unchanged rather than invented."""
    assert canonical_normalize("") == ("", "")
    assert canonical_normalize("not a url") == ("not a url", "not a url")


# ---------------------------------------------------------------------------
# T4.3 — exact fingerprint: determinism + sensitivity
# ---------------------------------------------------------------------------

def test_T43_fingerprint_determinism_and_sensitivity():
    """T4.3: same inputs -> same fingerprint; a real title change or
    URL change -> a different fingerprint; a case-only, whitespace-only
    or punctuation-only title change -> the SAME fingerprint."""
    url = "https://example.com/story"
    base = exact_fingerprint(url, "Hello, World! Big News")
    assert exact_fingerprint(url, "Hello, World! Big News") == base
    assert exact_fingerprint(url, "hello world big news") == base
    assert exact_fingerprint(url, "  Hello,   World!  Big News ") == base
    assert exact_fingerprint(url, "Hello World Big News") == base
    assert exact_fingerprint(url, "Hello, World! Other News") != base
    assert exact_fingerprint("https://example.com/other",
                             "Hello, World! Big News") != base
    assert len(base) == 64  # SHA-256 hex


# ---------------------------------------------------------------------------
# T4.4 — text fingerprint
# ---------------------------------------------------------------------------

def test_T44_text_fingerprint():
    """T4.4: same body -> same fingerprint; case/whitespace-only
    change -> same; a real body change -> different; a punctuation-only
    change -> different (punctuation is kept for bodies, by design);
    no body -> None."""
    body = "The quick brown fox jumps over the lazy dog.  Twice."
    assert text_fingerprint(body) == text_fingerprint(body)
    assert text_fingerprint("the QUICK brown fox jumps over the lazy dog. twice.") \
        == text_fingerprint(body)
    assert text_fingerprint(body + " More.") != text_fingerprint(body)
    assert text_fingerprint("The quick brown fox jumps over the lazy dog Twice") \
        != text_fingerprint(body)
    assert text_fingerprint("") is None
    assert text_fingerprint(None) is None


# ---------------------------------------------------------------------------
# T4.5 — headline tokens + Jaccard
# ---------------------------------------------------------------------------

def test_T45_headline_tokens_and_jaccard():
    """T4.5: stopwords and reporting verbs drop out of the token set;
    near-identical headlines score high, different stories score low."""
    assert headline_tokens("The Prime Minister says a new plan") == \
        {"prime", "minister", "new", "plan"}
    assert headline_tokens("US election 2026") == {"us", "election", "2026"}
    assert headline_tokens("") == frozenset()
    high = headline_similarity(
        "Beach Boys co-founder Mike Love dies aged 85",
        "Beach Boys co-founder Mike Love dies at 85")
    assert high == pytest.approx(8 / 9)  # 0.889
    assert high >= 0.75
    low = headline_similarity(
        "Spain votes in general election",
        "France votes in presidential election")
    assert low == pytest.approx(2 / 6)  # 0.333
    assert low < 0.75
    assert headline_similarity("", "Something happened") == 0.0
    assert headline_similarity("", "") == 0.0


# ---------------------------------------------------------------------------
# T4.6 — exact duplicate: same URL, different tracking -> same article
# ---------------------------------------------------------------------------

def test_T46_exact_duplicate_same_url_tracking(tmp_path):
    """T4.6: discovering the same story twice — second time with
    different tracking params — returns the existing article and
    inserts nothing; a genuinely different URL inserts a new row."""
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            src = _make_source(session)
            now = _now_naive()
            first = discover(
                _item("https://example.com/story?utm_source=rss",
                      "Big Story", published_at=now), src, session, now=now)
            assert first["outcome"] == "new"
            assert first["is_new"] is True
            assert first["article"].public_id
            assert len(first["article"].public_id) == 32  # uuid hex
            second = discover(
                _item("https://example.com/story?fbclid=xyz&utm_medium=ref",
                      "Big Story", published_at=now), src, session, now=now)
            assert second["outcome"] == "exact_duplicate"
            assert second["article"].id == first["article"].id
            assert second["is_new"] is False
            third = discover(
                _item("https://example.com/other-story", "Other Story",
                      published_at=now), src, session, now=now)
            assert third["outcome"] == "new"
            assert session.query(Article).count() == 2
            # Mode B source: no extract job is ever enqueued (the
            # articles are complete from the feed at discovery).
            assert session.query(ProcessingJob).count() == 0
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T4.7 — exact duplicate via fingerprint and via publisher guid
# ---------------------------------------------------------------------------

def test_T47_exact_duplicate_fingerprint_and_guid(tmp_path):
    """T4.7: find_exact hits on (source, canonical URL), on the
    fingerprint, on the normalised URL under another source, and on
    the publisher article ID (feed guid) even when the URL differs."""
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            s1 = _make_source(session, "src-one")
            s2 = _make_source(session, "src-two")
            now = _now_naive()
            stored = _insert_article(
                session, s1, "Guid Story",
                "https://example.com/guid-story", now, guid="urn:example:123")
            # Same (source, canonical URL), different tracking on the link.
            assert find_exact({
                "source_id": s1.id,
                "canonical_url": "https://example.com/guid-story",
                "normalized_url": "https://example.com/guid-story",
                "fingerprint": "0" * 64, "guid": ""}, session).id == stored.id
            # Same fingerprint, no URL at all.
            assert find_exact({
                "source_id": 999, "canonical_url": "",
                "normalized_url": "",
                "fingerprint": stored.fingerprint, "guid": ""},
                session).id == stored.id
            # Same normalised URL under a different source.
            assert find_exact({
                "source_id": s2.id,
                "canonical_url": "https://example.com/guid-story",
                "normalized_url": "https://example.com/guid-story",
                "fingerprint": "0" * 64, "guid": ""}, session).id == stored.id
            # Same publisher guid, different URL and title.
            assert find_exact({
                "source_id": s2.id,
                "canonical_url": "https://example.com/elsewhere",
                "normalized_url": "https://example.com/elsewhere",
                "fingerprint": "1" * 64,
                "guid": "urn:example:123"}, session).id == stored.id
            # Nothing matches a genuinely new article.
            assert find_exact({
                "source_id": s1.id,
                "canonical_url": "https://example.com/brand-new",
                "normalized_url": "https://example.com/brand-new",
                "fingerprint": "2" * 64, "guid": "urn:example:999"},
                session) is None
            # Discovery honours the guid leg: same guid, new URL -> no
            # new article. Phase 12 fix F1: the retitled headline IS
            # applied (outcome updated_headline, version row), the
            # article itself is not duplicated and no job is enqueued.
            dup = discover(
                _item("https://example.com/elsewhere", "Guid Story Retitled",
                      guid="urn:example:123", published_at=now),
                s2, session, now=now)
            assert dup["outcome"] == "updated_headline"
            assert dup["article"].id == stored.id
            assert dup["job"] is None
            assert session.query(Article).count() == 1
            assert session.get(Article, stored.id).title == \
                "Guid Story Retitled"
            versions = session.query(ArticleVersion).filter(
                ArticleVersion.article_id == stored.id).all()
            assert len(versions) == 1
            assert versions[0].extractor == "headline_update"
            assert versions[0].extraction_evidence == {
                "headline_update": True,
                "old_headline": "Guid Story",
                "new_headline": "Guid Story Retitled",
            }
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T4.8 — near-duplicate scoring thresholds
# ---------------------------------------------------------------------------

def test_T48_near_duplicate_thresholds(tmp_path):
    """T4.8: a cross-source pair at 0.889 is a candidate; different
    stories score below 0.75 and are not; a same-source pair at 1.0
    is a candidate (threshold 0.90), while a same-source pair at
    0.889 is NOT (below the same-source bar)."""
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            s1 = _make_source(session, "bbc")
            s2 = _make_source(session, "guardian")
            s3 = _make_source(session, "reuters")
            base = _now_naive()
            a = _insert_article(
                session, s1, "Beach Boys co-founder Mike Love dies aged 85",
                "https://bbc.example/love", base)
            b = _insert_article(
                session, s2, "Beach Boys co-founder Mike Love dies at 85",
                "https://guardian.example/love", base + timedelta(minutes=30))
            c = _insert_article(
                session, s3, "Spain votes in general election",
                "https://reuters.example/spain", base + timedelta(minutes=10))
            # d: same source as a, identical headline -> same-source 1.0.
            d = _insert_article(
                session, s1, "Beach Boys co-founder Mike Love dies aged 85",
                "https://bbc.example/love-2", base + timedelta(minutes=45))
            # e: same source as a/d, headline matching b (0.889 vs a/d).
            e = _insert_article(
                session, s1, "Beach Boys co-founder Mike Love dies at 85",
                "https://bbc.example/love-3", base + timedelta(minutes=50))
            # b's candidates: a and d (cross, 0.889), e (cross, 1.0).
            near_b = find_near_duplicates(b, session)
            assert {r["article"].id for r in near_b} == {a.id, d.id, e.id}
            assert all(r["same_source"] is False for r in near_b)
            by_id_b = {r["article"].id: r for r in near_b}
            assert by_id_b[e.id]["score"] == 1.0
            assert by_id_b[a.id]["score"] == pytest.approx(8 / 9)
            # Different story: no candidates at all.
            assert find_near_duplicates(c, session) == []
            # d's candidates: a (same-source, 1.0) and b (cross, 0.889).
            # e is NOT one: same-source 0.889 is below the 0.90 bar.
            near_d = find_near_duplicates(d, session)
            assert {r["article"].id for r in near_d} == {a.id, b.id}
            same_d = [r for r in near_d if r["same_source"]]
            assert len(same_d) == 1
            assert same_d[0]["article"].id == a.id
            assert same_d[0]["score"] == 1.0
            assert same_d[0]["threshold"] == 0.90
            # a's candidates: b and d only — e (same-source 0.889) is out.
            near_a = find_near_duplicates(a, session)
            assert {r["article"].id for r in near_a} == {b.id, d.id}
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T4.9 — 48h window
# ---------------------------------------------------------------------------

def test_T49_near_duplicate_time_window(tmp_path):
    """T4.9: an identical headline 72h earlier is NOT a near
    duplicate (outside the 48h window); the same headline 47h earlier
    IS one."""
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            s1 = _make_source(session, "bbc")
            s2 = _make_source(session, "guardian")
            base = _now_naive()
            old = _insert_article(
                session, s1, "Beach Boys co-founder Mike Love dies aged 85",
                "https://bbc.example/love-old", base - timedelta(hours=72))
            new = _insert_article(
                session, s2, "Beach Boys co-founder Mike Love dies aged 85",
                "https://guardian.example/love-new", base)
            assert find_near_duplicates(new, session) == []
            recent = _insert_article(
                session, s2, "Beach Boys co-founder Mike Love dies aged 85",
                "https://guardian.example/love-recent",
                base - timedelta(hours=47))
            # recent is 25h after old and 47h before new: both are
            # within 48h, both score 1.0.
            found = find_near_duplicates(recent, session)
            assert {r["article"].id for r in found} == {old.id, new.id}
            assert all(r["score"] == 1.0 for r in found)
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T4.10 — a near-duplicate score never deletes or merges
# ---------------------------------------------------------------------------

def test_T410_near_duplicate_never_deletes_or_merges(tmp_path):
    """T4.10: after check_and_link on a cross-source near-duplicate
    pair, BOTH articles still exist (distinct ids, URLs, sources,
    statuses); only a story link was added."""
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            s1 = _make_source(session, "bbc")
            s2 = _make_source(session, "guardian")
            base = _now_naive()
            a = _insert_article(
                session, s1, "Beach Boys co-founder Mike Love dies aged 85",
                "https://bbc.example/love", base)
            b = _insert_article(
                session, s2, "Beach Boys co-founder Mike Love dies at 85",
                "https://guardian.example/love", base + timedelta(minutes=30))
            result = duplicate_detector.check_and_link(b, session, now=base)
            assert result["outcome"] == "near_duplicate_linked"
            assert result["story"] is not None
            assert session.query(Article).count() == 2
            assert session.get(Article, a.id) is not None
            assert session.get(Article, b.id) is not None
            assert session.get(Article, a.id).processing_status == "discovered"
            assert session.get(Article, b.id).processing_status == "discovered"
            assert session.get(Article, a.id).canonical_url != \
                session.get(Article, b.id).canonical_url
            assert session.query(StoryArticle).count() == 2
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T4.11 — story grouping: 3 publishers, 1 story, publishers preserved
# ---------------------------------------------------------------------------

def test_T411_story_grouping_three_publishers(tmp_path):
    """T4.11: three publishers reporting the same event group into ONE
    story with THREE links; each member keeps its publisher and
    original URL; the story title is the earliest headline."""
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            s1 = _make_source(session, "bbc")
            s2 = _make_source(session, "guardian")
            s3 = _make_source(session, "reuters")
            base = _now_naive()
            r1 = discover(_item("https://bbc.example/love",
                                "Beach Boys co-founder Mike Love dies aged 85",
                                published_at=base - timedelta(minutes=60)),
                          s1, session, now=base)
            assert r1["outcome"] == "new"
            assert r1["story"] is None
            r2 = discover(_item("https://guardian.example/love",
                                "Beach Boys co-founder Mike Love dies at 85",
                                published_at=base - timedelta(minutes=30)),
                          s2, session, now=base)
            assert r2["outcome"] == "near_duplicate_linked"
            assert r2["story"] is not None
            story_id = r2["story"].id
            r3 = discover(_item("https://reuters.example/love",
                                "Beach Boys co-founder Mike Love dies aged 85",
                                published_at=base - timedelta(minutes=10)),
                          s3, session, now=base)
            assert r3["outcome"] == "near_duplicate_linked"
            assert r3["story"].id == story_id
            assert session.query(Story).count() == 1
            assert session.query(StoryArticle).count() == 3
            coverage = story_grouper.get_story_coverage(story_id, session)
            assert coverage is not None
            assert coverage["article_count"] == 3
            assert coverage["title"] == \
                "Beach Boys co-founder Mike Love dies aged 85"
            assert coverage["first_seen"] == base - timedelta(minutes=60)
            assert coverage["last_seen"] == base - timedelta(minutes=10)
            publishers = {a["publisher_slug"]
                          for a in coverage["articles"]}
            assert publishers == {"bbc", "guardian", "reuters"}
            originals = {a["original_url"] for a in coverage["articles"]}
            assert originals == {"https://bbc.example/love",
                                 "https://guardian.example/love",
                                 "https://reuters.example/love"}
            primaries = [a for a in coverage["articles"] if a["is_primary"]]
            assert len(primaries) == 1
            assert primaries[0]["publisher_slug"] == "bbc"  # earliest
            assert coverage["articles"][0]["position"] == 0
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T4.12 — unrelated similar headlines do not group
# ---------------------------------------------------------------------------

def test_T412_unrelated_similar_headlines_no_group(tmp_path):
    """T4.12: similar-but-different headlines (Jaccard 0.333) do not
    group, and neither do near-identical headlines 72h apart."""
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            s1 = _make_source(session, "bbc")
            s2 = _make_source(session, "guardian")
            base = _now_naive()
            r1 = discover(_item("https://bbc.example/spain",
                                "Spain votes in general election",
                                published_at=base - timedelta(minutes=30)),
                          s1, session, now=base)
            r2 = discover(_item("https://guardian.example/france",
                                "France votes in presidential election",
                                published_at=base - timedelta(minutes=10)),
                          s2, session, now=base)
            assert r1["outcome"] == "new"
            assert r2["outcome"] == "new"
            assert r1["story"] is None and r2["story"] is None
            assert session.query(Story).count() == 0
            r3 = discover(_item("https://bbc.example/love-old",
                                "Beach Boys co-founder Mike Love dies aged 85",
                                published_at=base - timedelta(hours=72)),
                          s1, session, now=base)
            r4 = discover(_item("https://guardian.example/love-new",
                                "Beach Boys co-founder Mike Love dies aged 85",
                                published_at=base),
                          s2, session, now=base)
            assert r3["story"] is None and r4["story"] is None
            assert session.query(Story).count() == 0
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T4.13 — idempotency: discover twice -> 1 article, 1 job
# ---------------------------------------------------------------------------

def test_T413_discover_idempotent(tmp_path):
    """T4.13: discovering the same item twice (second time as a dict,
    with different tracking params) inserts ONE article and enqueues
    ONE extract job. The source is Mode A so the job assertion is
    meaningful (Mode B enqueues no job at all)."""
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            src = _make_source(session, full_text=True)
            now = _now_naive()
            item = _item("https://example.com/idem?utm_source=rss",
                         "Idempotent Story", published_at=now)
            first = discover(item, src, session, now=now)
            second = discover({
                "guid": "https://example.com/idem",
                "title": "Idempotent Story",
                "link": "https://example.com/idem?fbclid=zzz&gclid=yyy",
                "description": "", "published_at": now.isoformat(),
                "author": "", "categories": [], "image_url": "",
            }, src, session, now=now)
            assert first["outcome"] == "new"
            assert second["outcome"] == "exact_duplicate"
            assert second["article"].id == first["article"].id
            assert session.query(Article).count() == 1
            assert session.query(ProcessingJob).count() == 1
            job = session.query(ProcessingJob).first()
            assert job.job_type == "extract"
            assert job.status == "pending"
            assert job.payload["article_id"] == first["article"].id
            assert job.payload["public_id"] == first["article"].public_id
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T4.14 — monitor regression: cycle uses discovery end to end
# ---------------------------------------------------------------------------

class _StubFetcher:
    """Fetcher stub: returns canned bytes per URL, no network."""

    def __init__(self, mapping):
        self.mapping = mapping

    def fetch(self, url, etag=None, last_modified=None):
        from backend.app.services.feed_fetcher import FetchResult
        status, content, _headers = self.mapping.get(url, (404, b"", {}))
        if status == 304:
            return FetchResult(url=url, final_url=url, http_status=304,
                               not_modified=True, etag=etag,
                               last_modified=last_modified)
        return FetchResult(url=url, final_url=url, http_status=status,
                           content=content if status == 200 else b"",
                           error=None if status == 200 else f"HTTP {status}",
                           bytes_received=len(content))

    def close(self):
        pass


RSS_TWO = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Stub News</title>
<item><title>Stub Story One</title>
<link>https://stub.example/one?utm_source=rss</link><guid>stub-1</guid>
<pubDate>Sat, 29 Nov 2026 10:00:00 GMT</pubDate>
<description>First stub story</description></item>
<item><title>Stub Story Two</title>
<link>https://stub.example/two</link><guid>stub-2</guid>
<pubDate>Sat, 29 Nov 2026 11:00:00 GMT</pubDate>
<description>Second stub story</description></item>
</channel></rss>"""


def test_T414_monitor_cycle_uses_discovery(tmp_path):
    """T4.14: a monitor cycle discovers via the discovery service —
    rows carry public_id, jobs carry it in the payload, a second cycle
    discovers nothing new, and a dry run writes nothing. The source
    is Mode A so the job assertions are meaningful (Mode B enqueues
    no job at all)."""
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            _make_source(session, "stub-src", "https://stub.example/feed.xml",
                         full_text=True)
        stub = _StubFetcher({
            "https://stub.example/feed.xml": (200, RSS_TWO.encode(), {}),
        })
        summary = feed_monitor.run_cycle(engine=engine, settings=SETTINGS,
                                         fetcher=stub)
        assert summary["articles_new"] == 2
        assert summary["jobs_enqueued"] == 2
        with get_session(engine) as session:
            articles = session.query(Article).all()
            assert len(articles) == 2
            assert all(a.public_id and len(a.public_id) == 32
                       for a in articles)
            assert all(a.processing_status == "discovered"
                       for a in articles)
            jobs = session.query(ProcessingJob).all()
            assert all(j.payload.get("public_id") for j in jobs)
            assert {j.payload["public_id"] for j in jobs} == \
                {a.public_id for a in articles}
            # Canonical URLs are tracking-free.
            assert all("utm_source" not in a.canonical_url
                       for a in articles)
            for src in session.query(Source).all():
                src.last_checked_at = _now_naive() - timedelta(minutes=30)
        summary2 = feed_monitor.run_cycle(engine=engine, settings=SETTINGS,
                                          fetcher=stub)
        assert summary2["articles_new"] == 0
        assert summary2["jobs_enqueued"] == 0
        with get_session(engine) as session:
            assert session.query(Article).count() == 2
            assert session.query(ProcessingJob).count() == 2
            # Backdate again so the dry run actually fetches + parses.
            for src in session.query(Source).all():
                src.last_checked_at = _now_naive() - timedelta(minutes=30)
        dry = feed_monitor.run_cycle(engine=engine, settings=SETTINGS,
                                     fetcher=stub, dry_run=True)
        assert dry["dry_run"] is True
        assert dry["items_found"] == 2  # fetched + parsed for real
        assert dry["articles_new"] == 0  # both already stored
        with get_session(engine) as session:
            assert session.query(Article).count() == 2
            assert session.query(ProcessingJob).count() == 2
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T4.15 — parser refactor: parser delegates to the canonical normaliser
# ---------------------------------------------------------------------------

def test_T415_parser_delegates_to_canonical_normaliser():
    """T4.15: feed_parser.normalize_url and fingerprint_for produce
    exactly the canonical normaliser / exact fingerprint outputs, and
    the parser's TRACKING_PARAMS is the canonical strip set."""
    urls = [
        "https://example.com/a?utm_source=rss&x=1",
        "HTTP://EXAMPLE.COM:443/a/?b=2&a=1#frag",
        "https://www.bbc.co.uk/news/articles/x?at_medium=RSS&at_campaign=rss",
        "https://example.com/a?ref=home&id=42",
    ]
    for url in urls:
        assert normalize_url(url) == canonical_normalize(url)[0]
    item = _item("https://example.com/a?utm_source=rss", "Hello, World!")
    assert fingerprint_for(item) == fingerprints.exact_fingerprint(
        canonical_normalize(item.link)[0], item.title)
    from backend.app.services.feed_parser import TRACKING_PARAMS
    assert TRACKING_PARAMS == url_normalizer.STRIPPED_TRACKING_PARAMS
    assert "__twitter_impression" in TRACKING_PARAMS
    # Monitor wrappers delegate too.
    assert feed_monitor.normalize_url(urls[0]) == canonical_normalize(urls[0])[0]
    assert feed_monitor.fingerprint_for("Hello, World!",
                                        "https://example.com/a") == \
        exact_fingerprint("https://example.com/a", "Hello, World!")


# ---------------------------------------------------------------------------
# T4.16 — story coverage: publishers and original URLs preserved
# ---------------------------------------------------------------------------

def test_T416_story_coverage_preserves_publishers(tmp_path):
    """T4.16: get_story_coverage names each member's own publisher and
    original URL (never one publisher's report as another's), and
    returns None for an unknown story."""
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            assert story_grouper.get_story_coverage(99999, session) is None
            s1 = _make_source(session, "bbc")
            s2 = _make_source(session, "guardian")
            base = _now_naive()
            a = _insert_article(
                session, s1, "Beach Boys co-founder Mike Love dies aged 85",
                "https://bbc.example/love?utm_source=rss", base)
            b = _insert_article(
                session, s2, "Beach Boys co-founder Mike Love dies at 85",
                "https://guardian.example/love?fbclid=x",
                base + timedelta(minutes=20))
            story = story_grouper.group_article(b, session, now=base)
            assert story is not None
            coverage = story_grouper.get_story_coverage(story.id, session)
            by_publisher = {row["publisher_slug"]: row
                            for row in coverage["articles"]}
            assert by_publisher["bbc"]["original_url"] == \
                "https://bbc.example/love?utm_source=rss"
            assert by_publisher["guardian"]["original_url"] == \
                "https://guardian.example/love?fbclid=x"
            # Canonical URLs are the tracking-free forms.
            assert by_publisher["bbc"]["canonical_url"] == \
                "https://bbc.example/love"
            assert by_publisher["guardian"]["canonical_url"] == \
                "https://guardian.example/love"
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T4.17 — migration 0002 columns exist; legacy NULL public_id allowed
# ---------------------------------------------------------------------------

def test_T417_migration_0002_columns_and_legacy_nulls(tmp_path):
    """T4.17: migrated DBs carry articles.public_id (unique where
    present), stories.first_seen/last_seen; pre-Phase-4 rows with NULL
    public_id coexist (two NULLs do not violate the unique index)."""
    db_path = _migrated_db(tmp_path)
    # Source repair added 0005-0007 and the Mode C flip added 0008;
    # the version is the latest migration, the 0002 columns are what
    # this test proves (same update pattern as T2.4 in Phase 4).
    assert migrate_mod.status(db_path)["current_version"] == "0008"
    engine = get_engine(db_path=db_path)
    try:
        with get_session(engine) as session:
            src = _make_source(session)
            now = _now_naive()
            for i, url in enumerate(("https://example.com/legacy-1",
                                     "https://example.com/legacy-2")):
                session.add(Article(
                    source_id=src.id, canonical_url=url, normalized_url=url,
                    slug=f"legacy-{i}", title=f"Legacy {i}",
                    fingerprint=f"{i:064x}", public_id=None,
                    discovered_at=now, processing_status="discovered"))
            session.flush()
            assert session.query(Article).count() == 2
            story = Story(slug="legacy-story", title="Legacy story",
                          first_seen=now, last_seen=now)
            session.add(story)
            session.flush()
            assert story.first_seen == now and story.last_seen == now
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T4.18 — discovery budget cap (skipped_cap consumes nothing)
# ---------------------------------------------------------------------------

def test_T418_discover_budget_cap(tmp_path):
    """T4.18: with the per-run budget spent, a new item reports
    skipped_cap and inserts nothing; an exact duplicate past the cap
    still reports exact_duplicate (duplicates never consume budget)."""
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            src = _make_source(session)
            now = _now_naive()
            budget = {"new": 1, "skipped_cap": 0}
            skipped = discover(
                _item("https://example.com/capped", "Capped Story",
                      published_at=now), src, session, now=now,
                budget=budget, cap=1)
            assert skipped["outcome"] == "skipped_cap"
            assert session.query(Article).count() == 0
            assert budget["skipped_cap"] == 1
            # Exact duplicates ignore the cap entirely.
            first = discover(
                _item("https://example.com/free", "Free Story",
                      published_at=now), src, session, now=now,
                budget={"new": 0}, cap=1)
            assert first["outcome"] == "new"
            dup = discover(
                _item("https://example.com/free?gclid=1", "Free Story",
                      published_at=now), src, session, now=now,
                budget={"new": 1, "skipped_cap": 0}, cap=1)
            assert dup["outcome"] == "exact_duplicate"
            assert session.query(Article).count() == 1
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# T4.19 — discovery uses mode_for: a Mode C source discovers as Mode C
# ---------------------------------------------------------------------------

def test_T419_discover_uses_mode_for(tmp_path):
    """T4.19: discovery assigns the content mode through
    ``permission_manager.mode_for``, not a hard-coded A/B ternary —
    so a source whose publication_rules set content_mode "C" is
    discovered as Mode C (and the extractor then writes a full
    independent article), a full-text source as Mode A, and an
    unconfigured commercial source still as Mode B (the safe
    default — B is never publishable, see publish_gate)."""
    engine = get_engine(db_path=_migrated_db(tmp_path))
    try:
        with get_session(engine) as session:
            # add_source (not a bare model insert) so the permission
            # rows exist: mode_for needs the full_text row AND the
            # flag to agree for Mode A.
            mode_c = add_source(
                session, name="Source C", slug="src-c",
                feed_url="https://example.com/c.xml", category="world",
                permission_full_text=False, permission_images=False,
                permission_basis="terms",
                publication_rules={"content_mode": "C"})
            mode_a = add_source(
                session, name="Source A", slug="src-a2",
                feed_url="https://example.com/a2.xml", category="world",
                permission_full_text=True, permission_images=True,
                permission_basis="public_domain")
            mode_b = add_source(
                session, name="Source B", slug="src-b",
                feed_url="https://example.com/b.xml", category="world",
                permission_full_text=False, permission_images=False,
                permission_basis="terms")
            assert mode_for(mode_c, session) == "C"
            assert mode_for(mode_a, session) == "A"
            assert mode_for(mode_b, session) == "B"
            now = _now_naive()
            discovered_c = discover(
                _item("https://example.com/c-story", "C Story",
                      published_at=now), mode_c, session, now=now)
            discovered_a = discover(
                _item("https://example.com/a-story", "A Story",
                      published_at=now), mode_a, session, now=now)
            discovered_b = discover(
                _item("https://example.com/b-story", "B Story",
                      published_at=now), mode_b, session, now=now)
            assert discovered_c["outcome"] == "new"
            assert discovered_c["article"].content_mode == "C"
            assert discovered_a["article"].content_mode == "A"
            assert discovered_b["article"].content_mode == "B"
    finally:
        engine.dispose()
