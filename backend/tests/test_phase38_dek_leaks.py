"""Phase 38 tests — dek leaks (feed footers, rewriter preambles).

Owner order 2026-12-02 (verified live 14:44 PKT): two article
pages carry leaked text in their deks.

* Article 2114 (Anthropic, Mode R): the dek is the rewriter's
  own preamble — "Anthropic's announcement is the focus; I'll
  keep the rewrite to the supplied facts and the requested
  format." — plus the echoed title, shown twice (dek + opening
  body paragraph). The Mode R dek is the first sentence of the
  rewrite body, so the preamble IS the dek.
* Articles 2360 / 2391 / 2362 / 2681 (White House, Mode A):
  the dek ends "... […] The post {TITLE} appeared first on
  The White House ." — a WordPress feed footer that rode in
  with the feed description. It is NOT a publisher name, so the
  source-name scrub never caught it.

Fix (this phase): :func:`scrub_dek_leaks` in ``source_scrub``
strips a feed footer tail at the end of a text, the "[…]"
excerpt marker it leaves behind, and a rewriter preamble
(meta sentences + title echo) at the start — then trims back
to the last complete sentence when a strip leaves a fragment.
It runs at ingest (feed monitor, ``apply_mode``), at rewrite
time (rewrite worker, before validation) and at publish
(belt-and-braces). A repair script
(``scripts/scrub_dek_leaks.py``, modelled on
``scripts/scrub_source_names.py``) fixes the stored rows and
re-files the misfiled Congress permitting story (article 2681)
from AI to politics via a manual section override.

* T38.1 — The feed footer tail is stripped from all four real
  summaries; the "[…]" goes with it.
* T38.2 — The rewrite preamble + title echo are stripped from
  the Anthropic rewrite (with its title); the real first
  sentence survives.
* T38.3 — Clean text comes back unchanged (a "rewrite" that is
  news, an "appeared first on" mid-text, a "The post office").
* T38.4 — ``find_dek_leaks`` reports the leak kinds.
* T38.5 — A strip that leaves a fragment trims back to the
  last complete sentence (2391 ends at "...dominance.",
  2362 at two complete nominations).
* T38.6 — A manual ``section_override`` wins over the AI beat
  override (2681 -> politics); an invalid override is ignored;
  matching is case-insensitive.
* T38.7 — The repair script, on a temp DB with the five real
  rows: dry-run reports them, the real run cleans them — the
  Trump Accounts dek is completed from its own body text
  ("...in their name."), the Anthropic rewrite loses its
  preamble, 2681 is re-filed to politics — and a second run
  scrubs nothing (idempotent).
* T38.8 — ``apply_mode`` scrubs a Mode B excerpt carrying a
  feed footer at ingest, so a new row can never ship it.
"""

from __future__ import annotations

import importlib.util
import uuid
from pathlib import Path

from backend.app import migrate as migrate_mod
from backend.app.config import load_settings
from backend.app.database import get_engine, get_session
from backend.app.models import Article, ArticleMetadata, Source
from backend.app.services import permission_manager as pm
from backend.app.services.article_discovery import discover, make_slug
from backend.app.services.classifier import classify
from backend.app.services.fingerprints import exact_fingerprint
from backend.app.services.source_manager import add_source
from backend.app.services.source_scrub import (
    find_dek_leaks, scrub_dek_leaks)

SETTINGS = load_settings(env={})

# --- Real leaked strings from the live DB (2026-12-02) ------------

TITLE_2114 = ("Anthropic delays AI development for six weeks after "
              "encryption breakthrough | First Thing")
REWRITE_2114 = (
    "Anthropic\u2019s announcement is the focus; I\u2019ll keep the "
    "rewrite to the supplied facts and the requested format."
    "Anthropic delays AI development for six weeks after "
    "encryption breakthrough | First Thing\n\n"
    "Anthropic is postponing development of its next AI model by "
    "at least six weeks, saying the delay will give it time to "
    "reduce safety risks. The decision follows an encryption "
    "breakthrough: the company says it has found a way to defeat "
    "a form of cryptography designed to withstand future quantum "
    "computers.")
SUMMARY_2360 = (
    "President Donald J. Trump\u2019s signature Trump Accounts have "
    "become one of the fastest-growing wealth-building programs "
    "in American history. Since the July 4, 2026, launch, total "
    "assets deposited have soared past $9 billion. Nearly 70 "
    "million accounts now exist \u2014 more than 60 million "
    "created through automatic enrollment \u2014 giving virtually "
    "every eligible American child under [\u2026] The post Trump "
    "Accounts Top $9 Billion as Millions of American Children "
    "Gain a Financial Head Start appeared first on The White "
    "House .")
#: SUMMARY_2360 after the feed footer is stripped at ingest:
#: the "[\u2026]" cut leaves the fragment "...child under", so the
#: trim falls back to the last complete sentence. (The repair
#: script completes it from the body instead — "...in their
#: name." — because the body carries the completion.)
SUMMARY_2360_CLEAN = (
    "President Donald J. Trump\u2019s signature Trump Accounts have "
    "become one of the fastest-growing wealth-building programs "
    "in American history. Since the July 4, 2026, launch, total "
    "assets deposited have soared past $9 billion.")
BODY_2360 = (
    "Trump Accounts Top $9 Billion as Millions of American "
    "Children Gain a Financial Head Start\n"
    "President Donald J. Trump\u2019s signature Trump Accounts have "
    "become one of the fastest-growing wealth-building programs "
    "in American history. Since the July 4, 2026, launch, total "
    "assets deposited have soared past $9 billion. Nearly 70 "
    "million accounts now exist \u2014 more than 60 million "
    "created through automatic enrollment \u2014 giving virtually "
    "every eligible American child under 18 a ready-made "
    "investment account in their name.\n"
    "Yet the program\u2019s undeniable success has not been matched "
    "by Democrat leaders.")
SUMMARY_2391 = (
    "President Donald J. Trump is advancing his America First "
    "Energy Agenda by fixing America\u2019s broken permitting "
    "system. The Bipartisan American Affordability and Jobs Act "
    "of 2026 (BAAJA) is a historic opportunity to eliminate "
    "bureaucratic red tape, accelerate critical infrastructure "
    "projects, lower costs for American families, and unleash "
    "American energy dominance. This landmark bipartisan "
    "legislation will: LOWERS COSTS [\u2026] The post President "
    "Trump\u2019s Historic Permitting Reform Legislation Will "
    "Lower Costs, Unleash American Energy, and Get America "
    "Building Again appeared first on The White House .")
SUMMARY_2362 = (
    "NOMINATIONS SENT TO THE SENATE: Melanie Bevan, of Florida, "
    "to be United States Marshal for the Middle District of "
    "Florida for the term of four years. Eric Coln, of "
    "Louisiana, to be United States Marshal for the Eastern "
    "District of Louisiana for the term of four years. Kirsten "
    "Davies, of Tennessee, to be National Cyber [\u2026] The post "
    "Nominations Sent to the Senate appeared first on The White "
    "House .")
BODY_2362 = (
    "NOMINATIONS SENT TO THE SENATE: Melanie Bevan, of Florida, "
    "to be United States Marshal for the Middle District of "
    "Florida for the term of four years. Eric Coln, of "
    "Louisiana, to be United States Marshal for the Eastern "
    "District of Louisiana for the term of four years. Kirsten "
    "Davies, of Tennessee, to be National Cyber Director. Louis "
    "B. Gohmert Jr., of Texas, to be United States Attorney for "
    "the Eastern District of Texas for the term of four years.")
BODY_2391 = (
    "President Trump\u2019s Historic Permitting Reform Legislation "
    "Will Lower Costs, Unleash American Energy, and Get America "
    "Building Again\n"
    "President Donald J. Trump is advancing his America First "
    "Energy Agenda by fixing America\u2019s broken permitting "
    "system. The Bipartisan American Affordability and Jobs Act "
    "of 2026 (BAAJA) is a historic opportunity to eliminate "
    "bureaucratic red tape, accelerate critical infrastructure "
    "projects, lower costs for American families, and unleash "
    "American energy dominance.\n"
    "This landmark bipartisan legislation will:\n"
    "LOWERS COSTS AND INCREASES WAGES: BAAJA puts more money in "
    "Americans\u2019 pockets.")
BODY_2681 = (
    "\u201cMost Significant Bipartisan Victory in Decades\u201d: "
    "Congress Sends Landmark Permitting Reform to President "
    "Trump\u2019s Desk\n"
    "Tonight, Congress delivered a historic bipartisan victory "
    "for American workers and families, passing the Bipartisan "
    "American Affordability and Jobs Act of 2026 and sending "
    "the landmark permitting reform bill to President Donald J. "
    "Trump\u2019s desk. The legislation ends the years of "
    "gridlock, never-ending reviews, and frivolous lawsuits "
    "that trapped critical projects and drove up costs. With "
    "the rapid advancement of artificial intelligence and other "
    "emerging technologies, we must ensure our energy "
    "infrastructure keeps pace.")
SUMMARY_2681 = (
    "Tonight, Congress delivered a historic bipartisan victory "
    "for American workers and families, passing the Bipartisan "
    "American Affordability and Jobs Act of 2026 and sending "
    "the landmark permitting reform bill to President Donald J. "
    "Trump\u2019s desk. The legislation ends the years of "
    "gridlock, never-ending reviews, and frivolous lawsuits "
    "that trapped critical projects and drove up costs. "
    "[\u2026] The post \u201cMost Significant Bipartisan Victory "
    "in Decades\u201d: Congress Sends Landmark Permitting Reform "
    "to President Trump\u2019s Desk appeared first on The White "
    "House .")


def test_t38_1_feed_footer_tail_stripped_from_real_summaries():
    assert scrub_dek_leaks(SUMMARY_2360).endswith(
        "total assets deposited have soared past $9 billion.")
    assert "appeared first on" not in scrub_dek_leaks(SUMMARY_2360)
    assert "[\u2026]" not in scrub_dek_leaks(SUMMARY_2360)
    assert scrub_dek_leaks(SUMMARY_2391).endswith(
        "and unleash American energy dominance.")
    assert scrub_dek_leaks(SUMMARY_2362).endswith(
        "for the term of four years.")
    assert scrub_dek_leaks(SUMMARY_2681).endswith(
        "that trapped critical projects and drove up costs.")
    for summary in (SUMMARY_2360, SUMMARY_2391, SUMMARY_2362,
                    SUMMARY_2681):
        assert "The White House" not in scrub_dek_leaks(summary)


def test_t38_2_rewrite_preamble_and_title_echo_stripped():
    cleaned = scrub_dek_leaks(REWRITE_2114, title=TITLE_2114)
    assert cleaned.startswith(
        "Anthropic is postponing development of its next AI model "
        "by at least six weeks, saying the delay will give it "
        "time to reduce safety risks.")
    assert "I\u2019ll keep the rewrite" not in cleaned
    assert "announcement is the focus" not in cleaned
    assert "First Thing" not in cleaned


def test_t38_3_clean_text_comes_back_unchanged():
    clean = [
        "The senator called for a rewrite of the bill before "
        "the vote.",
        "The post office announced new stamp prices today.",
        "Scientists say the species appeared first on the island "
        "in 1980.",
        "Anthropic is postponing development of its next AI "
        "model by at least six weeks.",
        "The committee will rewrite the rules next session.",
    ]
    for text in clean:
        assert scrub_dek_leaks(text) == text, text
        assert scrub_dek_leaks(text, title="Some Title") == text
    assert scrub_dek_leaks(None) is None
    assert scrub_dek_leaks("") == ""


def test_t38_4_find_dek_leaks_reports_kinds():
    assert find_dek_leaks(SUMMARY_2360) == ["feed_footer"]
    # A "[…]" left trailing (after the footer is gone) is its
    # own kind — it is only "trailing" at the end of the text,
    # not mid-text before the footer.
    assert find_dek_leaks("Some news text. [\u2026]") == [
        "trailing_ellipsis"]
    assert find_dek_leaks(REWRITE_2114,
                           title=TITLE_2114) == ["rewrite_meta"]
    assert find_dek_leaks("Clean news text.") == []
    assert find_dek_leaks(None) == []
    # A bare title echo is NOT a leak: the dek is derived
    # through split_rewrite, which already drops a leading
    # line that exactly equals the title, so the echo never
    # reaches a dek. (scrub_dek_leaks still strips it for
    # new rewrites as harmless cleanup.)
    assert find_dek_leaks(
        "A Clean Story\n\nThe body starts here.",
        title="A Clean Story") == []


def test_t38_5_strip_trims_back_to_last_complete_sentence():
    # 2391: the "LOWERS COSTS" fragment goes with the footer.
    assert scrub_dek_leaks(SUMMARY_2391) == (
        "President Donald J. Trump is advancing his America "
        "First Energy Agenda by fixing America\u2019s broken "
        "permitting system. The Bipartisan American "
        "Affordability and Jobs Act of 2026 (BAAJA) is a "
        "historic opportunity to eliminate bureaucratic red "
        "tape, accelerate critical infrastructure projects, "
        "lower costs for American families, and unleash "
        "American energy dominance.")
    # 2362: two complete nominations survive the trim.
    assert scrub_dek_leaks(SUMMARY_2362).endswith(
        "Eric Coln, of Louisiana, to be United States Marshal "
        "for the Eastern District of Louisiana for the term of "
        "four years.")


def test_t38_6_section_override_wins_over_ai_override():
    article = {
        "title": "\u201cMost Significant Bipartisan Victory in "
                 "Decades\u201d: Congress Sends Landmark Permitting "
                 "Reform to President Trump\u2019s Desk",
        "body_text": "Tonight, Congress delivered a historic "
                     "bipartisan victory. With the rapid "
                     "advancement of artificial intelligence and "
                     "other emerging technologies, we must ensure "
                     "our energy infrastructure keeps pace.",
        "summary": "",
        "feed_categories": [],
        "category": None,
    }
    assert classify(article)["section"] == "ai"
    article["section_override"] = "politics"
    assert classify(article)["section"] == "politics"
    article["section_override"] = "Politics"
    assert classify(article)["section"] == "politics"
    article["section_override"] = "nonsense"
    assert classify(article)["section"] == "ai"
    article["section_override"] = None
    assert classify(article)["section"] == "ai"


def _migrated_db(tmp_path, name="test.db"):
    db_path = tmp_path / name
    migrate_mod.migrate(db_path)
    return db_path


def _session(db_path):
    return get_session(get_engine(SETTINGS, db_path=db_path))


def _make_source(session, slug, full_text=False):
    return add_source(
        session, name=f"Source {slug}", slug=slug,
        feed_url=f"https://example.com/{slug}.xml",
        permission_full_text=full_text, permission_images=False,
        permission_basis="public_domain")


def _make_article(session, source, title, url, *, slug=None,
                  content_mode="A", status="published", summary=None,
                  body=None, rewrite=None, rewrite_status="none"):
    article = Article(
        source_id=source.id, canonical_url=url, normalized_url=url,
        original_url=url, slug=slug or make_slug(title, url),
        title=title, fingerprint=exact_fingerprint(url, title),
        public_id=uuid.uuid4().hex,
        processing_status=status, content_mode=content_mode,
        summary=summary, body_text=body, rewrite_text=rewrite,
        rewrite_status=rewrite_status,
        word_count=len((body or "").split()),
        permission_full_text=True, permission_images=False)
    session.add(article)
    session.flush()
    return article


def _load_scrub_script():
    path = (Path(__file__).resolve().parent.parent.parent
            / "scripts" / "scrub_dek_leaks.py")
    spec = importlib.util.spec_from_file_location(
        "scrub_dek_leaks_script", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _words(n):
    return ("word " * n).strip()


def _sentences(n):
    """Padding of ``n`` proper sentences (each ends with a
    period), so a test rewrite stays above the 200-word gate
    after scrubbing — bare word-filler has no sentence end and
    the trim would cut it."""
    return " ".join(
        "The quick brown fox jumps over the lazy dog."
        for _ in range(n))


def test_t38_7_repair_script_cleans_five_rows_and_refiles(tmp_path):
    """The repair script on a temp DB with the five real rows:
    dry-run reports them, the real run cleans them, a second
    run finds nothing left (idempotent)."""
    script = _load_scrub_script()
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "white-house-test")
        a2114 = _make_article(
            session, source, TITLE_2114,
            "https://example.com/guardian/anthropic",
            content_mode="B", rewrite=REWRITE_2114 + "\n\n"
            + _sentences(30), rewrite_status="done")
        a2360 = _make_article(
            session, source,
            "Trump Accounts Top $9 Billion as Millions of "
            "American Children Gain a Financial Head Start",
            "https://example.com/whitehouse/trump-accounts",
            summary=SUMMARY_2360, body=BODY_2360)
        a2391 = _make_article(
            session, source,
            "President Trump\u2019s Historic Permitting Reform "
            "Legislation Will Lower Costs, Unleash American "
            "Energy, and Get America Building Again",
            "https://example.com/whitehouse/permitting",
            summary=SUMMARY_2391, body=BODY_2391)
        a2362 = _make_article(
            session, source, "Nominations Sent to the Senate",
            "https://example.com/whitehouse/nominations",
            summary=SUMMARY_2362, body=BODY_2362)
        a2681 = _make_article(
            session, source,
            "\u201cMost Significant Bipartisan Victory in "
            "Decades\u201d: Congress Sends Landmark Permitting "
            "Reform to President Trump\u2019s Desk",
            "https://example.com/whitehouse/bipartisan",
            slug="most-significant-bipartisan-victory-in-decades-"
                 "congress-sends-landmark",
            summary=SUMMARY_2681, body=BODY_2681)
        ids = [a2114.id, a2360.id, a2391.id, a2362.id, a2681.id]
    dry = script.scrub(db_path, dry_run=True)
    assert dry["would_scrub"] == 5, dry
    assert dry["needs_hand_fix"] == 0, dry
    result = script.scrub(db_path)
    assert result["scrubbed"] == 5, result
    assert result["needs_hand_fix"] == 0, result
    with _session(db_path) as session:
        row = session.get(Article, a2114.id)
        assert row.rewrite_text.startswith(
            "Anthropic is postponing development")
        assert "I\u2019ll keep the rewrite" not in row.rewrite_text
        row = session.get(Article, a2360.id)
        assert row.summary.endswith(
            "giving virtually every eligible American child under "
            "18 a ready-made investment account in their name.")
        assert "appeared first on" not in row.summary
        row = session.get(Article, a2391.id)
        assert row.summary.endswith(
            "and unleash American energy dominance.")
        row = session.get(Article, a2362.id)
        assert "appeared first on" not in row.summary
        assert "National Cyber Director" in row.summary
        row = session.get(Article, a2681.id)
        assert row.summary.endswith(
            "that trapped critical projects and drove up costs.")
        meta = session.query(ArticleMetadata).filter(
            ArticleMetadata.article_id == a2681.id).first()
        assert (meta.extra or {}).get("section_override") == "politics"
    again = script.scrub(db_path)
    assert again["scrubbed"] == 0, again
    assert again["skipped"] == 5, again


def test_t38_8_apply_mode_scrubs_mode_b_footer_at_ingest(tmp_path):
    """A Mode B excerpt carrying a feed footer is stored clean.

    The Mode B excerpt is capped at 200 chars, so the footer
    strip is exercised with a short description that fits the
    cap whole — the long Trump Accounts summary is a Mode A
    article, whose summary enters at discovery (T38.9) and is
    cleaned at publish (T38.7)."""
    short = (
        "A short news description for a test article. "
        "The post Short Test Article appeared first on "
        "The White House .")
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "white-house-test")
        article = _make_article(
            session, source, "Short Test Article",
            "https://example.com/whitehouse/short-test",
            summary=short, content_mode="B",
            status="extracted")
        applied = pm.apply_mode(
            article, source,
            {"text": _words(300), "words": 300,
             "extractor": "trafilatura", "image": None},
            session=session)
        assert applied["mode"] == "B"
        assert article.summary == (
            "A short news description for a test article."), \
            article.summary
        assert "appeared first on" not in (article.summary or "")


def test_t38_9_discovery_scrubs_feed_footer(tmp_path):
    """A feed item whose description carries a feed footer is
    discovered with a clean summary — the leak never reaches
    the DB."""
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        # Mode A (full text), like the real White House source —
        # a Mode B source would cap the summary at 200 chars
        # before the scrubbed text is visible in full.
        source = _make_source(session, "white-house-feed",
                              full_text=True)
        outcome = discover(
            {"link": "https://example.com/whitehouse/discovery",
             "title": "Trump Accounts Top $9 Billion",
             "guid": "wh-discovery-1",
             "description": SUMMARY_2360,
             "published_at": None, "updated_at": None},
            source, session)
        assert outcome["outcome"] == "new", outcome
        article = outcome["article"]
        assert article.summary == SUMMARY_2360_CLEAN, \
            article.summary
        assert "appeared first on" not in (article.summary or "")


def test_t38_10_discovery_keeps_clean_description(tmp_path):
    """A clean feed description is stored unchanged at
    discovery — no scrubbing of good text."""
    db_path = _migrated_db(tmp_path)
    with _session(db_path) as session:
        source = _make_source(session, "clean-feed")
        outcome = discover(
            {"link": "https://example.com/clean/one",
             "title": "A Clean Story",
             "guid": "clean-1",
             "description": "A clean news description with no leaks.",
             "published_at": None, "updated_at": None},
            source, session)
        assert outcome["outcome"] == "new", outcome
        assert outcome["article"].summary == (
            "A clean news description with no leaks.")
