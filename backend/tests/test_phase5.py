"""Phase 5 tests — content extraction (spec 11 + 12 permission modes).

Test IDs (T5.x) match the Phase 5 report table. All tests are local:
no network calls; the ladder is monkeypatched where a fetch is needed,
every database is a tmp file (migrated with 0001 + 0002). The only
live-network check is the separate live integration script
(``live_phase5_check.py``), which runs against real public URLs and
a scratch DB — never the production ``data/ane.db``.
"""

import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from backend.app import migrate as migrate_mod
from backend.app.config import DEFAULT_WORKER_UA, load_settings
from backend.app.database import get_engine, get_session
from backend.app.models import (
    Article,
    ArticleImage,
    ArticleMetadata,
    ArticleVersion,
    Image,
    Source,
)
from backend.app.services import article_extractor as extractor_svc
from backend.app.services import block_detector, extraction
from backend.app.services import permission_manager as pm
from backend.app.services.article_discovery import make_slug
from backend.app.services.block_detector import detect_block
from backend.app.services.fingerprints import exact_fingerprint
from backend.app.services.source_manager import add_source
from backend.worker import extractor as worker_extractor

SETTINGS = load_settings(env={})


def _migrated_db(tmp_path):
    db_path = tmp_path / "test.db"
    migrate_mod.migrate(db_path)
    return db_path


def _session(db_path):
    return get_session(get_engine(SETTINGS, db_path=db_path))


def _make_source(session, slug, full_text=False, images=False,
                 basis="terms", notes=None, publication_rules=None):
    return add_source(
        session, name=f"Source {slug}", slug=slug,
        feed_url=f"https://example.com/{slug}.xml",
        permission_full_text=full_text, permission_images=images,
        permission_basis=basis, permission_notes=notes,
        publication_rules=publication_rules)


def _make_article(session, source, title, url, summary=None,
                  content_mode="B", image_url=None):
    article = Article(
        source_id=source.id, canonical_url=url, normalized_url=url,
        original_url=url, slug=make_slug(title, url), title=title,
        fingerprint=exact_fingerprint(url, title),
        public_id=uuid.uuid4().hex,
        processing_status="discovered", content_mode=content_mode,
        summary=summary, permission_full_text=bool(source.permission_full_text),
        permission_images=bool(source.permission_images))
    session.add(article)
    session.flush()
    session.add(ArticleMetadata(
        article_id=article.id, author="Test Author",
        extra={"image_url": image_url} if image_url else None))
    session.flush()
    return article


def _words(n):
    """Exactly n words of plain text."""
    return ("word " * n).strip()


def _fake_result(text="", words=None, extractor="trafilatura",
                 fetch_status=200, error=None, html="", image=None,
                 **extra):
    result = {
        "url": "https://example.com/article", "text": text,
        "words": words if words is not None else len(text.split()),
        "extractor": extractor, "trafilatura_words": len(text.split()),
        "readability_words": 0, "jina_raw_words": 0,
        "jina_cleaned_words": 0, "fetch_status": fetch_status,
        "error": error, "image": image, "image_tried": [],
        "html": html, "final_url": "https://example.com/article",
    }
    result.update(extra)
    return result


def _paywall_html():
    return ('<html><body><div class="paywall-overlay">'
            '<p>Subscribe to continue reading this article.</p>'
            '</div></body></html>')


# ---------------------------------------------------------------------------
# T5.1 / T5.2 — worker identity + runner-aware TLS
# ---------------------------------------------------------------------------

def test_t5_1_worker_identity_is_usnews7():
    assert worker_extractor.WORKER_UA == "USNews7-Extractor/1.0 (usnews7.com)"
    assert DEFAULT_WORKER_UA == "USNews7-Extractor/1.0 (usnews7.com)"
    assert load_settings(env={}).worker_user_agent == \
        "USNews7-Extractor/1.0 (usnews7.com)"
    assert "OpenWire" not in worker_extractor.WORKER_UA
    assert "OpenWire" not in load_settings(env={}).worker_user_agent
    assert "OpenWire" not in load_settings(env={}).feed_user_agent
    assert load_settings(env={}).project_name == "USNews7"


def test_t5_1b_configure_applies_configured_ua(monkeypatch):
    monkeypatch.delenv("SSL_CA_BUNDLE", raising=False)
    extraction.configure(load_settings(
        env={"ANE_WORKER_USER_AGENT": "Test-Agent/9.9"}))
    assert worker_extractor.WORKER_UA == "Test-Agent/9.9"
    assert extraction.worker_user_agent() == "Test-Agent/9.9"
    extraction.configure(load_settings(env={}))  # restore default
    assert worker_extractor.WORKER_UA == "USNews7-Extractor/1.0 (usnews7.com)"


def test_t5_2_ca_bundle_runner_aware(monkeypatch):
    # No SSL_CA_BUNDLE (GitHub Actions runner): normal verification.
    monkeypatch.delenv("SSL_CA_BUNDLE", raising=False)
    extraction.configure(load_settings(env={}))
    assert extraction.ca_bundle_in_use() is None
    assert worker_extractor._verify() is True
    # SSL_CA_BUNDLE set (this VM's egress proxy CA): that bundle is used.
    monkeypatch.setenv("SSL_CA_BUNDLE", "/tmp/fake-ca-bundle.pem")
    extraction.configure(load_settings(env={}))
    assert extraction.ca_bundle_in_use() == "/tmp/fake-ca-bundle.pem"
    assert worker_extractor._verify() == "/tmp/fake-ca-bundle.pem"
    # Verification is never disabled.
    assert worker_extractor._verify() is not False
    monkeypatch.delenv("SSL_CA_BUNDLE", raising=False)
    extraction.configure(load_settings(env={}))


def test_t5_2b_extraction_imports_salvaged_worker():
    # The package imports the ladder; it does not copy it.
    assert extraction.extract_url is worker_extractor.extract_url
    assert extraction.pick_best_image is worker_extractor.pick_best_image
    assert extraction.word_count is worker_extractor.word_count


# ---------------------------------------------------------------------------
# T5.3–T5.7 — block detector
# ---------------------------------------------------------------------------

def test_t5_3_captcha_word_with_400_words_not_blocked():
    html = ('<html><body><p>This piece discusses the captcha debate in '
            'web security; the word captcha appears in prose.</p></body></html>')
    result = detect_block(html, _words(400), 200)
    assert result == {"blocked": False, "evidence": [], "words": 400}


def test_t5_4_paywall_markers_with_114_words_blocked():
    result = detect_block(_paywall_html(), _words(114), 200)
    assert result["blocked"] is True
    assert result["words"] == 114
    assert "paywall_markup" in result["evidence"]
    assert "paywall_phrase" in result["evidence"]


def test_t5_5_paywall_markers_with_500_words_not_blocked():
    result = detect_block(_paywall_html(), _words(500), 200)
    assert result["blocked"] is False
    assert result["words"] == 500
    # Evidence is still reported — the word gate, not the markers,
    # is what clears the page.
    assert "paywall_markup" in result["evidence"]


def test_t5_6_403_with_block_page_blocked():
    html = ('<html><body><h1>Access Denied</h1>'
            '<p>Verify you are human to continue.</p></body></html>')
    result = detect_block(html, _words(12), 403)
    assert result["blocked"] is True
    assert "http_403" in result["evidence"]
    assert "block_page_phrase" in result["evidence"]


def test_t5_7_empty_body_not_blocked():
    result = detect_block("<html><body></body></html>", "", 200)
    assert result == {"blocked": False, "evidence": [], "words": 0}


def test_t5_7b_captcha_challenge_markup_is_evidence():
    html = ('<html><body><div class="g-recaptcha" '
            'data-sitekey="abc"></div></body></html>')
    result = detect_block(html, _words(50), 200)
    assert result["blocked"] is True
    assert "captcha_challenge" in result["evidence"]


# ---------------------------------------------------------------------------
# T5.8–T5.10 — permission modes
# ---------------------------------------------------------------------------

def test_t5_8_mode_b_refuses_full_text(tmp_path):
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "bbc-test")
        assert pm.mode_for(source, session) == "B"
        assert pm.allowed_full_text(source, session) is False
        article = _make_article(
            session, source, "BBC headline",
            "https://example.com/bbc/1",
            summary="Feed description of the BBC story, permitted excerpt.")
        body = _words(300)
        with pytest.raises(PermissionError):
            pm.store_body(article, source, body, "trafilatura",
                          session=session)
        assert article.body_text is None
        applied = pm.apply_mode(
            article, source,
            {"text": body, "words": 300, "extractor": "trafilatura",
             "image": None}, session=session)
        # The excerpt is source-name scrubbed (owner order
        # 2026-11-30): "the BBC story" becomes "the story".
        assert applied == {"mode": "B", "stored": "excerpt",
                           "excerpt": "Feed description of the story, "
                                      "permitted excerpt.",
                           "summary_status": None, "image_stored": None}
        assert article.body_text is None
        assert article.word_count == 0
        assert session.query(ArticleVersion).filter(
            ArticleVersion.article_id == article.id).count() == 0


def test_t5_8b_mode_b_excerpt_capped_at_200_chars(tmp_path):
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "bbc-test")
        article = _make_article(
            session, source, "BBC headline",
            "https://example.com/bbc/1",
            summary="x" * 500)
        pm.apply_mode(article, source,
                      {"text": _words(300), "words": 300,
                       "extractor": "trafilatura", "image": None},
                      session=session)
        assert article.summary is not None
        assert len(article.summary) <= 200
        assert article.body_text is None


def test_t5_9_mode_a_stores_full_text_and_versions(tmp_path):
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "nasa-test", full_text=True,
                              images=True, basis="public_domain",
                              notes="US federal public domain.")
        assert pm.mode_for(source, session) == "A"
        assert pm.allowed_full_text(source, session) is True
        article = _make_article(session, source, "NASA headline",
                                "https://example.com/nasa/1",
                                content_mode="A")
        body_v1 = _words(300)
        applied = pm.apply_mode(
            article, source,
            {"text": body_v1, "words": 300, "extractor": "trafilatura",
             "image": None}, session=session)
        assert applied["mode"] == "A"
        assert applied["stored"] == "full_text"
        assert applied["version_number"] == 1
        assert article.body_text == body_v1
        assert article.word_count == 300
        assert article.extractor == "trafilatura"
        assert article.content_hash is not None
        versions = session.query(ArticleVersion).filter(
            ArticleVersion.article_id == article.id).order_by(
            ArticleVersion.version_number).all()
        assert [v.version_number for v in versions] == [1]
        assert versions[0].body_text == body_v1
        # Re-extraction writes version 2; version 1 is preserved.
        body_v2 = _words(320)
        applied2 = pm.apply_mode(
            article, source,
            {"text": body_v2, "words": 320, "extractor": "readability",
             "image": None}, session=session)
        assert applied2["version_number"] == 2
        versions = session.query(ArticleVersion).filter(
            ArticleVersion.article_id == article.id).order_by(
            ArticleVersion.version_number).all()
        assert [v.version_number for v in versions] == [1, 2]
        assert versions[0].body_text == body_v1
        assert versions[1].body_text == body_v2
        assert article.body_text == body_v2


def test_t5_10_mode_c_stores_facts_only_summary_pending(tmp_path):
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "wire-test",
                              publication_rules={"content_mode": "C"})
        assert pm.mode_for(source, session) == "C"
        article = _make_article(
            session, source, "Wire headline",
            "https://example.com/wire/1",
            summary="Wire description of the event.")
        applied = pm.apply_mode(
            article, source,
            {"text": _words(400), "words": 400,
             "extractor": "trafilatura", "image": None,
             "entities": ["Springfield", "Mayor Doe"]},
            session=session)
        assert applied["mode"] == "C"
        assert applied["stored"] == "facts"
        assert applied["summary_status"] == "pending"
        assert article.body_text is None
        assert article.word_count == 0
        assert article.summary == "Wire description of the event."
        assert article.extraction_evidence["summary_status"] == "pending"
        assert article.metadata_.extra["summary_status"] == "pending"
        assert article.metadata_.extra["entities"] == [
            "Springfield", "Mayor Doe"]
        # No invented prose: the summary field holds only the feed
        # description, and no version row exists (no body was stored).
        assert session.query(ArticleVersion).filter(
            ArticleVersion.article_id == article.id).count() == 0


def test_t5_10b_mode_b_also_refuses_via_apply_mode_image(tmp_path):
    # A Mode B source never gets an image stored, even when the ladder
    # measured one.
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "bbc-test")
        article = _make_article(session, source, "BBC headline",
                                "https://example.com/bbc/1",
                                summary="Feed description.")
        pm.apply_mode(article, source,
                      {"text": _words(300), "words": 300,
                       "extractor": "trafilatura",
                       "image": {"url": "https://example.com/img.jpg",
                                 "width": 1600, "height": 900,
                                 "kind": "og:image"}},
                      session=session)
        assert session.query(Image).count() == 0
        assert session.query(ArticleImage).count() == 0


def test_t5_10d_mode_c_stores_image_record_with_attribution(tmp_path):
    # Mode C stores the extracted image as the hero image (owner
    # order 2026-11-29: every article carries its own image on-site,
    # stored locally with attribution) — even though the source's
    # images permission row refuses republication. The body is still
    # never stored for Mode C.
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "wire-test",
                              publication_rules={"content_mode": "C"})
        assert pm.mode_for(source, session) == "C"
        assert pm.allowed_images(source, session) is False
        article = _make_article(
            session, source, "Wire headline",
            "https://example.com/wire/1",
            summary="Wire description of the event.")
        applied = pm.apply_mode(
            article, source,
            {"text": _words(400), "words": 400,
             "extractor": "trafilatura",
             "image": {"url": "https://example.com/wire.jpg",
                       "width": 1600, "height": 900,
                       "kind": "og:image",
                       "credits": "Wire Photo Service"},
             "entities": ["Springfield"]},
            session=session)
        assert applied["mode"] == "C"
        assert applied["stored"] == "facts"
        assert applied["summary_status"] == "pending"
        assert article.body_text is None
        stored = applied["image_stored"]
        assert stored is not None
        assert stored["url"] == "https://example.com/wire.jpg"
        assert stored["width"] == 1600
        row = session.query(Image).filter(
            Image.url == "https://example.com/wire.jpg").one()
        assert row.width == 1600 and row.height == 900
        assert row.credits == "Wire Photo Service"
        link = session.query(ArticleImage).filter(
            ArticleImage.article_id == article.id,
            ArticleImage.image_id == row.id,
            ArticleImage.role == "hero").one()
        assert link is not None
        # Re-applying the same image does not duplicate the row/link.
        pm.apply_mode(
            article, source,
            {"text": _words(400), "words": 400,
             "extractor": "trafilatura",
             "image": {"url": "https://example.com/wire.jpg",
                       "width": 1600, "height": 900,
                       "kind": "og:image"}},
            session=session)
        assert session.query(Image).filter(
            Image.url == "https://example.com/wire.jpg").count() == 1
        assert session.query(ArticleImage).filter(
            ArticleImage.article_id == article.id).count() == 1


def test_t5_10c_attribution_required_real(tmp_path):
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        cc = _make_source(session, "cc-test", full_text=True,
                          basis="cc", notes="CC BY 3.0.")
        assert pm.attribution_required(cc, session) is True
        pd = _make_source(session, "pd-test", full_text=True,
                          basis="public_domain",
                          notes="US federal public domain.")
        assert pm.attribution_required(pd, session) is False
        eu = _make_source(session, "eu-test", full_text=True,
                          basis="public_domain",
                          notes="EU institution material, reusable with "
                                "attribution.")
        assert pm.attribution_required(eu, session) is True


# ---------------------------------------------------------------------------
# T5.11 — Jina budget
# ---------------------------------------------------------------------------

def test_t5_11_jina_budget_enforced(tmp_path, monkeypatch):
    db_path = _migrated_db(tmp_path)
    calls = []

    def fake_extract(url, feed_image=None, allow_jina=True):
        calls.append(allow_jina)
        return _fake_result(text=_words(250), fetch_status=200)

    monkeypatch.setattr(extractor_svc, "extract_url", fake_extract)
    extractor_svc.reset_jina_budget()
    with _session(db_path) as session:
        source = _make_source(session, "nasa-test", full_text=True,
                              images=True, basis="public_domain")
        for i in range(4):
            article = _make_article(
                session, source, f"NASA headline {i}",
                f"https://example.com/nasa/{i}", content_mode="A")
            result = extractor_svc.extract_article(
                article, source, session, settings=SETTINGS)
            assert result["status"] == "extracted"
    assert calls == [True, True, True, False]
    assert extractor_svc.jina_budget_used() == 3
    assert extractor_svc.reset_jina_budget() == 0
    assert extractor_svc.jina_budget_used() == 0


# ---------------------------------------------------------------------------
# T5.12–T5.15 — extraction service, mocked fetch
# ---------------------------------------------------------------------------

def test_t5_12_structured_failures_timeout_and_404(tmp_path, monkeypatch):
    db_path = _migrated_db(tmp_path)

    def fake_timeout(url, feed_image=None, allow_jina=True):
        return _fake_result(text="", fetch_status=None,
                            error="ReadTimeout: HTTPSConnectionPool timed out",
                            extractor=None)

    def fake_404(url, feed_image=None, allow_jina=True):
        return _fake_result(text="", fetch_status=404,
                            error="HTTP 404", extractor=None)

    with _session(db_path) as session:
        source = _make_source(session, "nasa-test", full_text=True,
                              basis="public_domain")
        monkeypatch.setattr(extractor_svc, "extract_url", fake_timeout)
        extractor_svc.reset_jina_budget()
        a1 = _make_article(session, source, "Timeout headline",
                           "https://example.com/nasa/timeout",
                           content_mode="A")
        r1 = extractor_svc.extract_article(a1, source, session,
                                           settings=SETTINGS)
        assert r1["status"] == "extraction_failed"
        assert r1["error"] == "timeout"
        assert r1["blocked"] is False
        assert a1.processing_status == "failed"
        assert a1.body_text is None
        assert a1.extraction_evidence["error"] == "timeout"

        monkeypatch.setattr(extractor_svc, "extract_url", fake_404)
        extractor_svc.reset_jina_budget()
        a2 = _make_article(session, source, "Missing headline",
                           "https://example.com/nasa/404",
                           content_mode="A")
        r2 = extractor_svc.extract_article(a2, source, session,
                                           settings=SETTINGS)
        assert r2["status"] == "extraction_failed"
        assert r2["error"] == "http_404"
        assert a2.processing_status == "failed"


def test_t5_13_too_short_and_no_body(tmp_path, monkeypatch):
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "nasa-test", full_text=True,
                              basis="public_domain")
        monkeypatch.setattr(
            extractor_svc, "extract_url",
            lambda url, feed_image=None, allow_jina=True: _fake_result(
                text=_words(150), fetch_status=200))
        extractor_svc.reset_jina_budget()
        short = _make_article(session, source, "Short headline",
                              "https://example.com/nasa/short",
                              content_mode="A")
        r = extractor_svc.extract_article(short, source, session,
                                          settings=SETTINGS)
        assert r["status"] == "extraction_failed"
        assert r["error"] == "too_short"
        assert r["words"] == 150
        assert short.processing_status == "failed"
        assert short.body_text is None

        monkeypatch.setattr(
            extractor_svc, "extract_url",
            lambda url, feed_image=None, allow_jina=True: _fake_result(
                text="", fetch_status=200, extractor=None))
        extractor_svc.reset_jina_budget()
        empty = _make_article(session, source, "Empty headline",
                              "https://example.com/nasa/empty",
                              content_mode="A")
        r2 = extractor_svc.extract_article(empty, source, session,
                                           settings=SETTINGS)
        assert r2["status"] == "extraction_failed"
        assert r2["error"] == "no_body"
        assert r2["words"] == 0


def test_t5_14_blocked_article_is_a_failure_not_a_bypass(tmp_path, monkeypatch):
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "nasa-test", full_text=True,
                              basis="public_domain")
        monkeypatch.setattr(
            extractor_svc, "extract_url",
            lambda url, feed_image=None, allow_jina=True: _fake_result(
                text=_words(100), fetch_status=200,
                html=_paywall_html()))
        extractor_svc.reset_jina_budget()
        article = _make_article(session, source, "Walled headline",
                                "https://example.com/nasa/walled",
                                content_mode="A")
        result = extractor_svc.extract_article(article, source, session,
                                               settings=SETTINGS)
        assert result["status"] == "extraction_failed"
        assert result["error"] == "blocked"
        assert result["blocked"] is True
        assert "paywall_markup" in result["evidence"]
        assert article.processing_status == "failed"
        assert article.body_text is None


def test_t5_15_mode_b_end_to_end_body_never_stored(tmp_path, monkeypatch):
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "bbc-test")
        long_summary = ("BBC feed description of the story. " * 20).strip()
        monkeypatch.setattr(
            extractor_svc, "extract_url",
            lambda url, feed_image=None, allow_jina=True: _fake_result(
                text=_words(800), fetch_status=200,
                image={"url": "https://example.com/bbc.jpg",
                       "width": 1600, "height": 900, "kind": "og:image"}))
        extractor_svc.reset_jina_budget()
        article = _make_article(session, source, "BBC headline",
                                "https://example.com/bbc/9",
                                summary=long_summary)
        result = extractor_svc.extract_article(article, source, session,
                                               settings=SETTINGS)
        assert result["status"] == "extracted"
        assert result["words"] == 800
        assert result["extractor"] == "trafilatura"
        assert article.processing_status == "extracted"
        assert article.body_text is None
        assert article.word_count == 0
        assert article.summary is not None
        assert len(article.summary) <= 200
        assert session.query(Image).count() == 0
        assert session.query(ArticleVersion).filter(
            ArticleVersion.article_id == article.id).count() == 0


def test_t5_16_mode_a_end_to_end_with_image(tmp_path, monkeypatch):
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "nasa-test", full_text=True,
                              images=True, basis="public_domain")
        monkeypatch.setattr(
            extractor_svc, "extract_url",
            lambda url, feed_image=None, allow_jina=True: _fake_result(
                text=_words(260), fetch_status=200,
                image={"url": "https://example.com/nasa.jpg",
                       "width": 1600, "height": 900, "kind": "og:image"}))
        extractor_svc.reset_jina_budget()
        article = _make_article(session, source, "NASA headline",
                                "https://example.com/nasa/9",
                                content_mode="A")
        result = extractor_svc.extract_article(article, source, session,
                                               settings=SETTINGS)
        assert result["status"] == "extracted"
        assert result["words"] == 260
        assert result["image_stored"] is not None
        assert result["image_stored"]["url"] == "https://example.com/nasa.jpg"
        assert article.body_text == _words(260)
        assert article.word_count == 260
        assert article.processing_status == "extracted"
        assert session.query(Image).count() == 1
        assert session.query(ArticleImage).filter(
            ArticleImage.article_id == article.id).count() == 1
        assert session.query(ArticleVersion).filter(
            ArticleVersion.article_id == article.id).count() == 1


def test_t5_17_cli_help():
    proc = subprocess.run(
        [sys.executable, "-m", "backend.app.services.article_extractor",
         "--help"],
        cwd=str(Path(__file__).resolve().parents[2]),
        capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0
    assert "--article-id" in proc.stdout
    assert "--db" in proc.stdout
